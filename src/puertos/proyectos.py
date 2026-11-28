"""Descubrimiento de puertos en escucha y del proyecto que los ocupa.

Para cada puerto TCP en LISTEN se busca el proceso propietario y, a partir de
él, el directorio del proyecto:

* Procesos normales (uvicorn, streamlit, node...): el directorio de trabajo
  (`cwd`) del proceso es el proyecto. Es lo que juanj lanza desde la raíz del
  repo, así que `cwd.name` es el nombre del proyecto.
* Contenedores Docker: los puertos publicados los sostiene `com.docker.backend`
  (en 127.0.0.1) o `wslrelay.exe` (en 0.0.0.0), así que el `cwd` no sirve. Se consulta
  `docker ps`, que da el nombre del contenedor y, si se levantó con
  `docker compose`, la etiqueta con el directorio del `docker-compose.yml`.
* Procesos de sistema (svchost, PID 4, sshd...): sin `cwd` accesible; se
  muestran aparte con su nombre de proceso.

Requiere psutil (extra `[web]`). Nunca usa `shell=True`.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

log = logging.getLogger(__name__)

# Valor interno (identificador, en inglés); la etiqueta visible la pone web.py.
Source = Literal["process", "docker", "system"]

DOCKER_BACKEND_NAMES = frozenset({"com.docker.backend.exe", "com.docker.backend"})

# Puertos que con casi total seguridad NO hablan HTTP: no tiene sentido ofrecer
# un enlace de navegador a PostgreSQL o Redis. Es una heurística; todo lo que
# no esté aquí se enlaza.
NON_HTTP_PORTS = frozenset(
    {22, 135, 139, 445, 3306, 6379, 6380, 27017} | set(range(5432, 5440))
)

# Bajo pythonw.exe (sin consola) cada proceso de consola hijo abriría una ventana
# nueva, visible durante un instante en cada escaneo. CREATE_NO_WINDOW lo evita.
# No existe fuera de Windows: 0 no cambia nada.
_NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Etiqueta opcional con el nombre que se quiere ver en el panel. El nombre de un contenedor
# no admite espacios ni tildes («eci_ofertas_web»); una etiqueta sí («Descuentos lista
# compra»). Sin etiqueta se sigue mostrando el nombre del contenedor.
NAME_LABEL = "puertos.name"

DOCKER_PS_FORMAT = (
    '{{.Names}}\t{{.Ports}}\t{{.Label "com.docker.compose.project.working_dir"}}'
    '\t{{.Label "' + NAME_LABEL + '"}}'
)


@dataclass(frozen=True)
class OccupiedPort:
    """Un puerto en escucha y lo que se sabe de quién lo ocupa."""

    port: int
    pid: int | None
    process_name: str
    project_name: str
    directory: Path | None
    source: Source
    is_http: bool


@dataclass(frozen=True)
class ProcessInfo:
    name: str
    cwd: Path | None
    cmdline: tuple[str, ...]


def listening_ports() -> list[tuple[int, int | None]]:
    """Pares (puerto, pid) de todos los sockets TCP en LISTEN, uno por puerto.

    Un mismo puerto aparece dos veces cuando se escucha en IPv4 e IPv6
    (0.0.0.0 y ::); se conserva la primera entrada con PID conocido.
    """
    import psutil

    by_port: dict[int, int | None] = {}
    try:
        connections = psutil.net_connections(kind="tcp")
    except (psutil.AccessDenied, PermissionError) as error:
        log.warning("No se pueden listar los sockets en escucha: %s", error)
        return []
    for conn in connections:
        if conn.status != psutil.CONN_LISTEN or not conn.laddr:
            continue
        port = conn.laddr.port
        if port not in by_port or (by_port[port] is None and conn.pid):
            by_port[port] = conn.pid
    return sorted(by_port.items())


def process_info(pid: int) -> ProcessInfo | None:
    """Nombre, cwd y línea de comandos del proceso; None si ya no existe.

    `cwd` y `cmdline` requieren permisos sobre el proceso: para los de sistema
    psutil lanza AccessDenied y se devuelven vacíos, pero el nombre sí suele
    estar disponible.
    """
    import psutil

    try:
        proc = psutil.Process(pid)
        name = proc.name()
    except (psutil.NoSuchProcess, psutil.ZombieProcess):
        return None
    except psutil.AccessDenied:
        log.debug("Sin permiso para leer el nombre del PID %d", pid)
        return ProcessInfo(name="?", cwd=None, cmdline=())

    cwd: Path | None = None
    cmdline: tuple[str, ...] = ()
    try:
        raw_cwd = proc.cwd()
        cwd = Path(raw_cwd) if raw_cwd else None
    except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess, OSError):
        log.debug("Sin permiso para leer el cwd del PID %d (%s)", pid, name)
    try:
        cmdline = tuple(proc.cmdline())
    except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess, OSError):
        log.debug("Sin permiso para leer la línea de comandos del PID %d", pid)
    return ProcessInfo(name=name, cwd=cwd, cmdline=cmdline)


def parse_docker_ps(output: str) -> dict[int, tuple[str, Path | None]]:
    """Convierte la salida de `docker ps` (formato DOCKER_PS_FORMAT) en
    {puerto_host: (contenedor, directorio_compose | None)}.

    Cada línea: `nombre<TAB>puertos<TAB>working_dir<TAB>etiqueta_nombre`. Si el
    contenedor trae la etiqueta NAME_LABEL, se muestra ella en vez de su nombre.
    El campo de puertos puede traer varias publicaciones separadas por coma
    (`127.0.0.1:5436->5432/tcp, [::]:5436->5432/tcp`) y puertos expuestos sin
    publicar (`5432/tcp`), que no tienen `->` y se ignoran.
    """
    result: dict[int, tuple[str, Path | None]] = {}
    for line in output.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        label = parts[3].strip() if len(parts) > 3 else ""
        name = label or parts[0].strip()
        ports_field = parts[1]
        working_dir = parts[2].strip() if len(parts) > 2 else ""
        directory = Path(working_dir) if working_dir else None
        for mapping in ports_field.split(","):
            mapping = mapping.strip()
            if "->" not in mapping:
                continue
            host_part = mapping.split("->", 1)[0]
            port_text = host_part.rsplit(":", 1)[-1]
            try:
                host_port = int(port_text)
            except ValueError:
                log.debug("Publicación de puerto no reconocida: %r", mapping)
                continue
            result.setdefault(host_port, (name, directory))
    return result


def docker_ports(timeout: float = 5.0) -> dict[int, tuple[str, Path | None]]:
    """Puertos publicados por los contenedores en marcha. {} si Docker no responde.

    Se resuelve la ruta absoluta de `docker` con shutil.which: en Windows,
    CreateProcess busca también en el cwd del proceso, y un `docker.exe`
    plantado ahí se ejecutaría en lugar del real.
    """
    docker = shutil.which("docker")
    if docker is None:
        log.debug("docker no está en el PATH; se omiten los contenedores")
        return {}
    command = [docker, "ps", "--format", DOCKER_PS_FORMAT]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
            creationflags=_NO_WINDOW,
        )
    except FileNotFoundError:
        log.debug("docker no está en el PATH; se omiten los contenedores")
        return {}
    except subprocess.TimeoutExpired:
        log.warning(
            "docker ps no respondió en %.0f s; se omiten los contenedores", timeout
        )
        return {}
    except OSError as error:
        log.warning("No se pudo ejecutar docker ps: %s", error)
        return {}
    if completed.returncode != 0:
        log.warning(
            "docker ps devolvió %d: %s", completed.returncode, completed.stderr.strip()
        )
        return {}
    return parse_docker_ps(completed.stdout)


def _describe(
    port: int,
    pid: int | None,
    info: ProcessInfo | None,
    containers: dict[int, tuple[str, Path | None]],
) -> OccupiedPort:
    is_http = port not in NON_HTTP_PORTS
    process_name = info.name if info is not None else "?"

    # Docker primero: un puerto publicado por un contenedor lo sostiene
    # com.docker.backend (en 127.0.0.1) o wslrelay.exe (en 0.0.0.0), y en ambos
    # casos el cwd del proceso es inútil; lo que identifica el proyecto es
    # `docker ps`.
    container = containers.get(port)
    if container is not None:
        name, directory = container
        return OccupiedPort(port, pid, process_name, name, directory, "docker", is_http)

    if info is None:
        return OccupiedPort(port, pid, "?", "?", None, "system", is_http)

    if info.name in DOCKER_BACKEND_NAMES:
        return OccupiedPort(
            port, pid, info.name, "Docker (sin contenedor)", None, "docker", is_http
        )

    if info.cwd is not None and not _is_program_dir(info.cwd):
        project = info.cwd.name or str(info.cwd)
        return OccupiedPort(port, pid, info.name, project, info.cwd, "process", is_http)

    return OccupiedPort(port, pid, info.name, info.name, None, "system", is_http)


# Primer componente tras la raíz/unidad que delata una carpeta de instalación.
PROGRAM_TOP_DIRS = frozenset(
    {"program files", "program files (x86)", "windows", "usr", "opt"}
)
USER_PROGRAMS_PARTS = ("appdata", "local", "programs")


def _is_program_dir(path: Path) -> bool:
    """True si el cwd es la carpeta de instalación de una aplicación, no un proyecto.

    Steam, VS Code o pgAdmin escuchan en puertos con su cwd en `Program Files`
    o `AppData\\Local\\Programs`; una raíz de unidad (`C:\\`) tampoco es un
    proyecto. Se muestran como procesos de sistema para no abrir Explorer ahí.

    Se compara por componentes (`path.parts`), no por subcadena, para que
    `C:\\Users\\x\\windows\\proyecto` o `/home/deck/opt/app` no den falsos
    positivos; y funciona igual en Windows y en Linux.
    """
    parts = [part.strip("\\/").lower() for part in path.parts]
    if len(parts) <= 1:
        return True
    if parts[1] in PROGRAM_TOP_DIRS:
        return True
    width = len(USER_PROGRAMS_PARTS)
    return any(
        tuple(parts[i : i + width]) == USER_PROGRAMS_PARTS
        for i in range(len(parts) - width + 1)
    )


def scan() -> list[OccupiedPort]:
    """Todos los puertos en escucha con su proyecto, ordenados por puerto."""
    containers = docker_ports()
    infos: dict[int, ProcessInfo | None] = {}
    result: list[OccupiedPort] = []
    for port, pid in listening_ports():
        info: ProcessInfo | None = None
        if pid:
            if pid not in infos:
                infos[pid] = process_info(pid)
            info = infos[pid]
        result.append(_describe(port, pid, info, containers))
    result.sort(key=lambda item: item.port)
    return result

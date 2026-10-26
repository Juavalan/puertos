"""Panel web en http://localhost/ con los puertos ocupados y su proyecto.

La página es HTML puro (sin CSS ni JavaScript): una tabla con un enlace al
puerto y un botón 📁 que abre el directorio del proyecto en el explorador de
archivos. Todo lo "dinámico" lo hace el servidor; en la página solo hay
`<meta http-equiv="refresh">` para recargar sola y `<details>` para plegar los
puertos de sistema.

Seguridad (el panel revela rutas de proyectos y abre ventanas en el escritorio):

* Escucha SOLO en loopback: dos listeners, 127.0.0.1 y ::1. En Windows
  `localhost` resuelve a ::1, así que hace falta el segundo; un único socket
  en `::` con dual-stack habría abierto el panel a toda la red local.
* Cualquier web abierta en el navegador puede enviar un formulario a
  http://localhost/ (es una "simple request", sin preflight CORS). Por eso toda
  petición exige una cabecera `Host` local, y si el navegador declara el origen
  (`Origin` o `Sec-Fetch-Site`) este tiene que ser el propio panel. Abrir una
  carpeta exige además POST y que la ruta esté en el escaneo actual.

Uso:
    puertos-web                # puerto 80, 127.0.0.1 + ::1
    puertos-web --port 8080 -v
"""

from __future__ import annotations

import argparse
import html
import logging
import logging.handlers
import os
import socket
import subprocess
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .proyectos import OccupiedPort, scan

log = logging.getLogger(__name__)

DEFAULT_PORT = 80
DEFAULT_REFRESH_SECONDS = 15
LOOPBACK_HOSTS = ("127.0.0.1", "::1")
LOCAL_HOSTNAMES = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})
MAX_BODY_BYTES = 4096
SCAN_CACHE_SECONDS = 2.0

SOURCE_LABELS = {"process": "proceso", "docker": "Docker", "system": "sistema"}


# --------------------------------------------------------------------------- HTML


def render_page(
    ports: list[OccupiedPort], refresh_seconds: int = DEFAULT_REFRESH_SECONDS
) -> str:
    """HTML completo de la página. Solo HTML: sin <style> ni <script>."""
    projects = [p for p in ports if p.source != "system"]
    system = [p for p in ports if p.source == "system"]

    head = ["<!DOCTYPE html>", '<html lang="es">', "<head>", '<meta charset="utf-8">']
    if refresh_seconds > 0:
        head.append(f'<meta http-equiv="refresh" content="{int(refresh_seconds)}">')
    head += ["<title>Puertos ocupados</title>", "</head>", "<body>"]

    body = [
        "<h1>Puertos ocupados</h1>",
        (
            f"<p>{len(projects)} proyectos y {len(system)} procesos de sistema escuchando. "
            "Haz clic en el puerto para abrirlo en el navegador y en 📁 para abrir la "
            "carpeta del proyecto.</p>"
        ),
        _table(projects, with_actions=True),
        "<details>",
        f"<summary>Procesos de sistema ({len(system)})</summary>",
        _table(system, with_actions=False),
        "</details>",
        "</body>",
        "</html>",
    ]
    return "\n".join(head + body) + "\n"


def _table(ports: list[OccupiedPort], with_actions: bool) -> str:
    if not ports:
        return "<p>Ninguno.</p>"
    headers = ["Puerto", "Proyecto", "Origen", "Proceso", "PID", "Directorio"]
    if with_actions:
        headers.append("Carpeta")
    rows = [
        '<table border="1">',
        "<tr>" + "".join(f"<th>{h}</th>" for h in headers) + "</tr>",
    ]
    for item in ports:
        rows.append(_row(item, with_actions))
    rows.append("</table>")
    return "\n".join(rows)


def _row(item: OccupiedPort, with_actions: bool) -> str:
    port_cell = (
        f'<a href="http://localhost:{item.port}/">{item.port}</a>'
        if item.is_http
        else str(item.port)
    )
    directory = html.escape(str(item.directory)) if item.directory else "-"
    pid = str(item.pid) if item.pid is not None else "-"
    cells = [
        port_cell,
        html.escape(item.project_name),
        SOURCE_LABELS.get(item.source, item.source),
        html.escape(item.process_name),
        pid,
        directory,
    ]
    if with_actions:
        safe = (
            item.directory
            if item.directory and is_safe_directory(item.directory)
            else None
        )
        cells.append(_folder_form(safe))
    return "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"


def _folder_form(directory: Path | None) -> str:
    if directory is None:
        return "-"
    value = html.escape(str(directory), quote=True)
    return (
        '<form method="post" action="/abrir">'
        f'<input type="hidden" name="ruta" value="{value}">'
        '<button type="submit" title="Abrir carpeta">📁</button>'
        "</form>"
    )


# ------------------------------------------------------------------ acciones


def open_in_explorer(directory: Path) -> None:
    """Abre `directory` en el explorador de archivos del sistema.

    En Windows, `os.startfile` (la misma llamada ShellExecute que un doble clic)
    evita resolver `explorer.exe` por nombre, cosa que en Windows incluye el cwd
    del proceso. En Linux/macOS se ejecuta xdg-open/open con lista de
    argumentos y `--` para que una ruta nunca se lea como opción, y se espera a
    que termine (lo hace enseguida) para no dejar zombis en un servidor de
    larga vida.
    """
    if sys.platform.startswith("win"):
        os.startfile(str(directory))
        return
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    subprocess.run([opener, "--", str(directory)], check=False, timeout=15)


def directory_exists(directory: Path) -> bool:
    return directory.is_dir()


def is_safe_directory(directory: Path) -> bool:
    """Solo rutas absolutas y locales: ni UNC (`\\\\host\\share`) ni "opciones".

    El directorio sale del cwd de un proceso o de la etiqueta working_dir de
    un contenedor; un compose hostil podría poner una ruta UNC y provocar una
    conexión SMB saliente al comprobarla o abrirla.
    """
    text = str(directory)
    if not directory.is_absolute():
        return False
    return not text.startswith(("\\\\", "//", "-"))


def allowed_directories(ports: list[OccupiedPort]) -> set[Path]:
    """Lista blanca: solo las carpetas del escaneo actual que sean rutas locales."""
    return {
        p.directory
        for p in ports
        if p.directory is not None and is_safe_directory(p.directory)
    }


class ScanCache:
    """Resultado de scan() compartido entre peticiones durante unos segundos.

    Cada escaneo lanza `docker ps` (hasta 5 s). Con el refresh automático y
    varias pestañas abiertas, sin caché se multiplicarían. `fresh()` fuerza un
    re-escaneo: lo usa el POST para que la lista blanca sea la actual.
    """

    def __init__(self, ttl_seconds: float = SCAN_CACHE_SECONDS) -> None:
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._result: list[OccupiedPort] = []
        self._stamp = 0.0

    def get(self) -> list[OccupiedPort]:
        with self._lock:
            if time.monotonic() - self._stamp > self._ttl:
                self._refresh()
            return self._result

    def fresh(self) -> list[OccupiedPort]:
        with self._lock:
            self._refresh()
            return self._result

    def _refresh(self) -> None:
        self._result = scan()
        self._stamp = time.monotonic()


# ----------------------------------------------------------------- servidor


def is_local_host_header(value: str | None) -> bool:
    """True si la cabecera Host apunta al propio equipo (con o sin puerto).

    Protege contra DNS rebinding: un dominio ajeno que resuelva a 127.0.0.1
    llegaría con `Host: evil.example` y se rechaza.
    """
    if not value:
        return False
    try:
        hostname = urlsplit(f"//{value.strip()}").hostname
    except ValueError:
        return False
    return hostname is not None and hostname.lower() in LOCAL_HOSTNAMES


def is_local_origin(origin: str | None, sec_fetch_site: str | None) -> bool:
    """True si el navegador no declara origen o declara el propio panel.

    `Sec-Fetch-Site` lo envían los navegadores modernos en toda petición;
    `Origin`, en los POST. Un formulario autoenviado desde otra web llega con
    `cross-site` / `Origin: https://otra.web` y se rechaza.
    """
    if sec_fetch_site and sec_fetch_site.lower() not in ("same-origin", "none"):
        return False
    if origin and origin.lower() != "null":
        try:
            hostname = urlsplit(origin).hostname
        except ValueError:
            return False
        return hostname is not None and hostname.lower() in LOCAL_HOSTNAMES
    return True


class Handler(BaseHTTPRequestHandler):
    server_version = "puertos-web"
    timeout = 10  # segundos sin datos en el socket: corta conexiones colgadas
    refresh_seconds = DEFAULT_REFRESH_SECONDS
    cache = ScanCache()

    def do_GET(self) -> None:
        if not self._request_is_local():
            return
        if self.path not in ("/", "/index.html"):
            self._send_text(HTTPStatus.NOT_FOUND, "No encontrado")
            return
        page = render_page(self.cache.get(), self.refresh_seconds)
        self._send_html(HTTPStatus.OK, page)

    def do_POST(self) -> None:
        if not self._request_is_local():
            return
        if self.path != "/abrir":
            self._send_text(HTTPStatus.NOT_FOUND, "No encontrado")
            return
        form = self._read_form()
        if form is None:
            return
        requested = form.get("ruta", [""])[0]
        if not requested:
            self._send_text(HTTPStatus.BAD_REQUEST, "Falta el parámetro 'ruta'")
            return
        target = Path(requested)
        if target not in allowed_directories(self.cache.fresh()):
            log.warning("Rechazada apertura fuera de la lista blanca: %s", requested)
            self._send_text(
                HTTPStatus.BAD_REQUEST,
                "Ruta no permitida: solo se abren carpetas de proyectos en escucha",
            )
            return
        if not directory_exists(target):
            self._send_text(HTTPStatus.BAD_REQUEST, "La carpeta ya no existe")
            return
        try:
            open_in_explorer(target)
        except (OSError, subprocess.SubprocessError) as error:
            log.error("No se pudo abrir %s: %s", target, error)
            self._send_text(
                HTTPStatus.INTERNAL_SERVER_ERROR, "No se pudo abrir la carpeta"
            )
            return
        log.info("Abierta carpeta %s", target)
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", "/")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _request_is_local(self) -> bool:
        if not is_local_host_header(self.headers.get("Host")):
            log.warning(
                "Rechazada petición con Host ajeno: %r", self.headers.get("Host")
            )
            self._send_text(HTTPStatus.FORBIDDEN, "Solo se atiende a localhost")
            return False
        if not is_local_origin(
            self.headers.get("Origin"), self.headers.get("Sec-Fetch-Site")
        ):
            log.warning(
                "Rechazada petición de otro origen: %r", self.headers.get("Origin")
            )
            self._send_text(HTTPStatus.FORBIDDEN, "Petición de otro origen")
            return False
        return True

    def _read_form(self) -> dict[str, list[str]] | None:
        """Cuerpo del formulario, o None si ya se respondió con un error."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._send_text(HTTPStatus.BAD_REQUEST, "Content-Length inválido")
            return None
        if length < 0:
            self._send_text(HTTPStatus.BAD_REQUEST, "Content-Length inválido")
            return None
        if length > MAX_BODY_BYTES:
            self._send_text(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Cuerpo demasiado grande"
            )
            return None
        raw = self.rfile.read(length) if length > 0 else b""
        return parse_qs(raw.decode("utf-8", errors="replace"))

    def _send_html(self, status: HTTPStatus, page: str) -> None:
        data = page.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        # La página no carga nada externo ni usa JS: la CSP más estricta no
        # rompe nada y evita que otra web la enmarque (clickjacking del botón 📁).
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; form-action 'self'; frame-ancestors 'none'",
        )
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _send_text(self, status: HTTPStatus, message: str) -> None:
        data = (message + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        log.debug("%s - %s", self.address_string(), format % args)


# http.server activa SO_REUSEADDR por defecto. En Linux solo evita esperar el
# TIME_WAIT al reiniciar, pero en Windows permite que un segundo proceso haga
# bind sobre un listener ACTIVO: arrancar el panel dos veces dejaría dos
# servidores en el 80 sin ningún error (ocurrió durante las pruebas). Por eso
# en Windows se desactiva: el segundo arranque falla con "puerto en uso".
_REUSE_ADDRESS = not sys.platform.startswith("win")


class SingleBindServer(ThreadingHTTPServer):
    """ThreadingHTTPServer que en Windows no permite bindear sobre un puerto ocupado."""

    allow_reuse_address = _REUSE_ADDRESS
    daemon_threads = True


class IPv6Server(SingleBindServer):
    """Listener IPv6 puro (IPV6_V6ONLY=1): el IPv4 lo atiende otro socket."""

    address_family = socket.AF_INET6

    def server_bind(self) -> None:
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        super().server_bind()


def make_server(host: str, port: int, refresh_seconds: int) -> ThreadingHTTPServer:
    """Un servidor en (host, port). IPv6 si el host lleva ':'."""
    handler = type(
        "ConfiguredHandler", (Handler,), {"refresh_seconds": refresh_seconds}
    )
    if ":" in host:
        return IPv6Server((host, port), handler)
    return SingleBindServer((host, port), handler)


def make_servers(
    hosts: tuple[str, ...], port: int, refresh_seconds: int
) -> list[ThreadingHTTPServer]:
    """Un servidor por host. Basta con que uno abra (p. ej. sin IPv6 solo
    escucha 127.0.0.1); si no abre ninguno se relanza el último error."""
    servers: list[ThreadingHTTPServer] = []
    last_error: OSError | None = None
    for host in hosts:
        try:
            servers.append(make_server(host, port, refresh_seconds))
        except OSError as error:
            last_error = error
            log.warning("No se puede escuchar en [%s]:%d: %s", host, port, error)
    if not servers and last_error is not None:
        raise last_error
    return servers


def serve(servers: list[ThreadingHTTPServer]) -> None:
    """Atiende todos los servidores hasta Ctrl+C; cada uno en su hilo."""
    threads = [
        threading.Thread(
            target=s.serve_forever, name=f"serve-{s.server_address[0]!s}", daemon=True
        )
        for s in servers
    ]
    for thread in threads:
        thread.start()
    try:
        for thread in threads:
            while thread.is_alive():
                thread.join(timeout=1.0)
    except KeyboardInterrupt:
        log.info("Parando el servidor")
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()


# ---------------------------------------------------------------------- CLI


def default_log_file() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_STATE_HOME")
    root = Path(base) if base else Path.home() / ".local" / "state"
    return root / "puertos" / "web.log"


def configure_logging(verbose: bool, log_file: Path | None) -> None:
    """Log a stderr si existe; bajo pythonw.exe (sin consola) a fichero.

    Con pythonw `sys.stderr` es None y `logging.basicConfig` no escribiría en
    ningún sitio: un arranque fallido al iniciar sesión sería invisible.
    """
    level = logging.DEBUG if verbose else logging.INFO
    fmt = "%(asctime)s %(levelname)s %(message)s"
    if log_file is None and sys.stderr is None:
        log_file = default_log_file()
    if log_file is None:
        logging.basicConfig(level=level, format=fmt)
        return
    log_file.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        log_file, maxBytes=512_000, backupCount=2, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter(fmt))
    logging.basicConfig(level=level, handlers=[handler])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--host",
        action="append",
        dest="hosts",
        metavar="HOST",
        help=(
            "Interfaz donde escuchar; repetible. Por defecto solo loopback "
            "(127.0.0.1 y ::1). Usa 0.0.0.0 solo si quieres exponer el panel a la red."
        ),
    )
    parser.add_argument(
        "--port", type=int, default=DEFAULT_PORT, help="Puerto (por defecto 80)."
    )
    parser.add_argument(
        "--refresh",
        type=int,
        default=DEFAULT_REFRESH_SECONDS,
        help="Segundos entre recargas automáticas de la página; 0 desactiva.",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        default=None,
        help="Fichero de log (por defecto stderr; bajo pythonw, %%LOCALAPPDATA%%/puertos/web.log).",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="Log de cada petición."
    )
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("--port debe estar entre 1 y 65535")

    configure_logging(args.verbose, args.log_file)
    hosts: tuple[str, ...] = tuple(args.hosts) if args.hosts else LOOPBACK_HOSTS
    try:
        servers = make_servers(hosts, args.port, args.refresh)
    except OSError as error:
        log.error("No se puede escuchar en el puerto %d: %s", args.port, error)
        return 1
    log.info(
        "Panel de puertos en http://localhost:%d/ (escuchando en %s)",
        args.port,
        ", ".join(hosts),
    )
    serve(servers)
    return 0


if __name__ == "__main__":
    sys.exit(main())

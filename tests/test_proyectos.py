"""Tests del descubrimiento de puertos → proyecto.

No tocan puertos reales ni Docker: psutil y subprocess se sustituyen con
monkeypatch para que el resultado no dependa de la máquina.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from puertos import proyectos
from puertos.proyectos import (
    DOCKER_PS_FORMAT,
    OccupiedPort,
    ProcessInfo,
    docker_ports,
    parse_docker_ps,
    scan,
)

DOCKER_PS_OUTPUT = (
    "tfm_postgis\t127.0.0.1:5436->5432/tcp, [::]:5436->5432/tcp"
    "\tA:/repos/tfm-geoportal/docker\n"
    "etimologia_app\t127.0.0.1:8501->8501/tcp\tA:/repos/etimologia\n"
    "suelto\t5432/tcp\t\n"
    "\n"
)


def test_parse_docker_ps_un_puerto_por_publicacion() -> None:
    result = parse_docker_ps(DOCKER_PS_OUTPUT)
    assert result[5436] == ("tfm_postgis", Path("A:/repos/tfm-geoportal/docker"))
    assert result[8501] == ("etimologia_app", Path("A:/repos/etimologia"))
    # Puerto expuesto sin publicar (sin "->"): no aparece.
    assert 5432 not in result


def test_parse_docker_ps_sin_working_dir() -> None:
    result = parse_docker_ps("manual\t0.0.0.0:9000->9000/tcp\t\n")
    assert result[9000] == ("manual", None)


def test_parse_docker_ps_etiqueta_de_nombre() -> None:
    line = "eci_ofertas_web\t0.0.0.0:8095->80/tcp\tA:/repos/lista\tDescuentos lista compra\n"
    assert parse_docker_ps(line)[8095] == (
        "Descuentos lista compra",
        Path("A:/repos/lista"),
    )


def test_parse_docker_ps_etiqueta_vacia_usa_el_contenedor() -> None:
    assert parse_docker_ps("db\t127.0.0.1:5439->5432/tcp\t\t\n")[5439][0] == "db"


def test_docker_ports_sin_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_docker(*_: object, **__: object) -> None:
        raise FileNotFoundError("docker")

    monkeypatch.setattr(proyectos.subprocess, "run", no_docker)
    assert docker_ports() == {}


def test_docker_ports_usa_formato_fijo(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []
    kwargs_seen: list[dict[str, object]] = []

    def fake_run(command: list[str], **kwargs: object) -> SimpleNamespace:
        seen.append(command)
        kwargs_seen.append(kwargs)
        return SimpleNamespace(returncode=0, stdout=DOCKER_PS_OUTPUT, stderr="")

    monkeypatch.setattr(proyectos.shutil, "which", lambda name: "docker")
    monkeypatch.setattr(proyectos.subprocess, "run", fake_run)
    assert 5436 in docker_ports()
    assert seen[0][:3] == ["docker", "ps", "--format"]
    assert seen[0][3] == DOCKER_PS_FORMAT
    # Bajo pythonw cada `docker ps` abría una consola visible: la bandera lo evita.
    assert kwargs_seen[0]["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _fake_scan_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cuatro puertos: uvicorn con cwd, dos contenedores Docker y postgres sin permiso."""
    monkeypatch.setattr(
        proyectos,
        "listening_ports",
        lambda: [(8091, 5112), (5436, 28876), (5432, 6168), (5433, 57576)],
    )
    infos = {
        5112: ProcessInfo(
            "python.exe", Path("A:/repos/tfm-geoportal"), ("python", "-m", "uvicorn")
        ),
        28876: ProcessInfo(
            "com.docker.backend.exe", Path("C:/Users/x/AppData/Roaming/Docker"), ()
        ),
        6168: ProcessInfo("postgres.exe", None, ()),
        # Puerto publicado en 0.0.0.0: lo sostiene wslrelay.exe con cwd en system32.
        57576: ProcessInfo("wslrelay.exe", Path("C:/WINDOWS/system32"), ()),
    }
    monkeypatch.setattr(proyectos, "process_info", lambda pid: infos[pid])
    monkeypatch.setattr(
        proyectos,
        "docker_ports",
        lambda: {
            5436: ("tfm_postgis", Path("A:/repos/tfm-geoportal/docker")),
            5433: ("portfolio_db", Path("A:/repos/gestion_movimientos_excel_v2")),
        },
    )


def test_scan_clasifica_proceso_docker_y_sistema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_scan_environment(monkeypatch)
    by_port = {p.port: p for p in scan()}

    uvicorn = by_port[8091]
    assert uvicorn.source == "process"
    assert uvicorn.project_name == "tfm-geoportal"
    assert uvicorn.directory == Path("A:/repos/tfm-geoportal")
    assert uvicorn.is_http is True

    container = by_port[5436]
    assert container.source == "docker"
    assert container.project_name == "tfm_postgis"
    assert container.directory == Path("A:/repos/tfm-geoportal/docker")
    assert container.is_http is False  # 5436 es PostgreSQL

    relay = by_port[5433]
    assert relay.source == "docker"
    assert relay.project_name == "portfolio_db"
    assert relay.process_name == "wslrelay.exe"
    assert relay.directory == Path("A:/repos/gestion_movimientos_excel_v2")

    postgres = by_port[5432]
    assert postgres.source == "system"
    assert postgres.project_name == "postgres.exe"
    assert postgres.directory is None


def test_scan_ordena_por_puerto(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_scan_environment(monkeypatch)
    assert [p.port for p in scan()] == [5432, 5433, 5436, 8091]


@pytest.mark.parametrize(
    "cwd",
    [
        Path("C:/Program Files (x86)/Steam"),
        Path("C:/Users/x/AppData/Local/Programs/Microsoft VS Code"),
        Path("C:/"),
        Path("C:/WINDOWS/system32"),
    ],
)
def test_scan_degrada_a_sistema_las_carpetas_de_programas(
    monkeypatch: pytest.MonkeyPatch, cwd: Path
) -> None:
    monkeypatch.setattr(proyectos, "listening_ports", lambda: [(27036, 1)])
    monkeypatch.setattr(
        proyectos, "process_info", lambda pid: ProcessInfo("steam.exe", cwd, ())
    )
    monkeypatch.setattr(proyectos, "docker_ports", dict)
    (item,) = scan()
    assert item.source == "system"
    assert item.directory is None


def test_process_info_tolera_access_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeProcess:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def name(self) -> str:
            return "postgres.exe"

        def cwd(self) -> str:
            raise psutil.AccessDenied(self.pid)

        def cmdline(self) -> list[str]:
            raise psutil.AccessDenied(self.pid)

    monkeypatch.setattr(psutil, "Process", FakeProcess)
    info = proyectos.process_info(6168)
    assert info == ProcessInfo("postgres.exe", None, ())


def test_process_info_proceso_desaparecido(monkeypatch: pytest.MonkeyPatch) -> None:
    def gone(pid: int) -> None:
        raise psutil.NoSuchProcess(pid)

    monkeypatch.setattr(psutil, "Process", gone)
    assert proyectos.process_info(99999) is None


def test_occupied_port_es_inmutable() -> None:
    item = OccupiedPort(80, 1, "x", "x", None, "process", True)
    with pytest.raises(AttributeError):
        item.port = 81  # type: ignore[misc]

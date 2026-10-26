"""Tests del panel web: HTML puro, enlaces, botón de carpeta y lista blanca.

El servidor se levanta en un puerto efímero (0) y `scan` se sustituye por una
lista fija, así que no depende de los puertos reales de la máquina ni abre
ningún explorador: `open_in_explorer` también se parchea.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

import pytest

from puertos import web
from puertos.proyectos import OccupiedPort
from puertos.web import make_server, render_page

PROJECT_DIR = Path("A:/repos/tfm-geoportal")
SAMPLE = [
    OccupiedPort(
        8091, 5112, "python.exe", "tfm-geoportal", PROJECT_DIR, "proceso", True
    ),
    OccupiedPort(
        5436,
        28876,
        "com.docker.backend.exe",
        "tfm_postgis",
        PROJECT_DIR / "docker",
        "docker",
        False,
    ),
    OccupiedPort(
        9000, 7, "node.exe", "a & b <c>", Path("A:/repos/a & b"), "proceso", True
    ),
    OccupiedPort(135, 1912, "svchost.exe", "svchost.exe", None, "sistema", True),
]


def test_render_solo_html_sin_css_ni_js() -> None:
    page = render_page(SAMPLE)
    lowered = page.lower()
    assert "<style" not in lowered
    assert "<script" not in lowered
    assert " style=" not in lowered
    assert "onclick" not in lowered


def test_render_enlace_al_puerto_http() -> None:
    page = render_page(SAMPLE)
    assert '<a href="http://localhost:8091/">8091</a>' in page
    assert "tfm-geoportal" in page


def test_render_sin_enlace_para_postgres() -> None:
    page = render_page(SAMPLE)
    assert "http://localhost:5436/" not in page
    assert "<td>5436</td>" in page


def test_render_boton_carpeta_solo_con_directorio() -> None:
    page = render_page(SAMPLE)
    # Dos proyectos con carpeta (8091 y 5436 y 9000) → tres formularios; el de
    # sistema (135) no tiene botón y además va en la sección plegada.
    assert page.count('action="/abrir"') == 3
    assert "📁" in page
    assert "<details>" in page and "svchost.exe" in page.split("<details>")[1]


def test_render_escapa_html() -> None:
    page = render_page(SAMPLE)
    assert "a &amp; b &lt;c&gt;" in page
    assert (
        'value="A:\\repos\\a &amp; b"' in page or 'value="A:/repos/a &amp; b"' in page
    )


def test_render_meta_refresh_opcional() -> None:
    assert 'http-equiv="refresh" content="15"' in render_page(SAMPLE)
    assert "refresh" not in render_page(SAMPLE, refresh_seconds=0)


@pytest.fixture
def servidor(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, int, list[Path]]]:
    """Servidor efímero con scan() fijo y apertura de carpeta registrada, no real."""
    opened: list[Path] = []
    monkeypatch.setattr(web, "scan", lambda: SAMPLE)
    monkeypatch.setattr(web, "open_in_explorer", opened.append)
    monkeypatch.setattr(Path, "is_dir", lambda self: True)
    server = make_server("127.0.0.1", 0, refresh_seconds=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield host, port, opened
    finally:
        server.shutdown()
        server.server_close()


def _post(
    host: str, port: int, path: str, data: dict[str, str]
) -> tuple[int, dict[str, str]]:
    conn = HTTPConnection(host, port, timeout=5)
    body = urlencode(data)
    conn.request(
        "POST",
        path,
        body=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    response = conn.getresponse()
    headers = {k.lower(): v for k, v in response.getheaders()}
    response.read()
    conn.close()
    return response.status, headers


def test_get_raiz_devuelve_la_tabla(servidor: tuple[str, int, list[Path]]) -> None:
    host, port, _ = servidor
    conn = HTTPConnection(host, port, timeout=5)
    conn.request("GET", "/")
    response = conn.getresponse()
    body = response.read().decode("utf-8")
    assert response.status == 200
    assert response.getheader("Content-Type") == "text/html; charset=utf-8"
    assert "tfm-geoportal" in body


def test_get_otra_ruta_404(servidor: tuple[str, int, list[Path]]) -> None:
    host, port, _ = servidor
    conn = HTTPConnection(host, port, timeout=5)
    conn.request("GET", "/otra")
    assert conn.getresponse().status == 404


def test_post_abrir_ruta_permitida(servidor: tuple[str, int, list[Path]]) -> None:
    host, port, opened = servidor
    status, headers = _post(host, port, "/abrir", {"ruta": str(PROJECT_DIR)})
    assert status == 303
    assert headers["location"] == "/"
    assert opened == [PROJECT_DIR]


def test_post_abrir_ruta_fuera_de_lista_blanca(
    servidor: tuple[str, int, list[Path]],
) -> None:
    host, port, opened = servidor
    status, _ = _post(host, port, "/abrir", {"ruta": "C:\\Windows"})
    assert status == 400
    assert opened == []


def test_post_abrir_sin_ruta(servidor: tuple[str, int, list[Path]]) -> None:
    host, port, opened = servidor
    status, _ = _post(host, port, "/abrir", {})
    assert status == 400
    assert opened == []


def test_get_abrir_no_abre_nada(servidor: tuple[str, int, list[Path]]) -> None:
    """Un <img src="http://localhost/abrir?ruta=..."> desde otra web no debe funcionar."""
    host, port, opened = servidor
    conn = HTTPConnection(host, port, timeout=5)
    conn.request("GET", "/abrir?ruta=" + str(PROJECT_DIR))
    assert conn.getresponse().status == 404
    assert opened == []


def test_no_se_puede_bindear_dos_veces_el_mismo_puerto() -> None:
    """Un segundo arranque sobre un puerto ocupado debe fallar, no convivir en silencio.

    http.server activa SO_REUSEADDR; en Windows eso permite bindear sobre un
    listener activo (pasó en las pruebas: dos paneles en el 80 a la vez).
    """
    first = make_server("127.0.0.1", 0, refresh_seconds=0)
    port = first.server_address[1]
    try:
        with pytest.raises(OSError):
            second = make_server("127.0.0.1", port, refresh_seconds=0)
            second.server_close()
    finally:
        first.server_close()

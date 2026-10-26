"""Tests del panel web: HTML puro, enlaces, botón de carpeta y defensas.

El servidor se levanta en un puerto efímero (0) y `scan` se sustituye por una
lista fija, así que no depende de los puertos reales de la máquina ni abre
ningún explorador: `open_in_explorer` y `directory_exists` también se parchean.
"""

from __future__ import annotations

import socket
import threading
from collections.abc import Iterator
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

import pytest

from puertos import web
from puertos.proyectos import OccupiedPort
from puertos.web import (
    LOOPBACK_HOSTS,
    ScanCache,
    allowed_directories,
    is_local_host_header,
    is_local_origin,
    is_safe_directory,
    make_server,
    make_servers,
    render_page,
)

PROJECT_DIR = Path("A:/repos/tfm-geoportal").absolute()
SAMPLE = [
    OccupiedPort(
        8091, 5112, "python.exe", "tfm-geoportal", PROJECT_DIR, "process", True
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
        9000,
        7,
        "node.exe",
        "a & b <c>",
        Path("A:/repos/a & b").absolute(),
        "process",
        True,
    ),
    OccupiedPort(135, 1912, "svchost.exe", "svchost.exe", None, "system", True),
]

Servidor = tuple[str, int, list[Path]]


# ----------------------------------------------------------------- render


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
    # Tres entradas con carpeta (8091, 5436 y 9000) → tres formularios; la de
    # sistema (135) no tiene botón y además va en la sección plegada.
    assert page.count('action="/abrir"') == 3
    assert "📁" in page
    assert "<details>" in page and "svchost.exe" in page.split("<details>")[1]


def test_render_sin_boton_para_rutas_unc() -> None:
    unc = OccupiedPort(9100, 1, "x", "x", Path("//servidor/share/proy"), "docker", True)
    page = render_page([unc])
    assert 'action="/abrir"' not in page


def test_render_escapa_html() -> None:
    page = render_page(SAMPLE)
    assert "a &amp; b &lt;c&gt;" in page
    assert "a &amp; b" in page.split('name="ruta"')[-1]


def test_render_meta_refresh_opcional() -> None:
    assert 'http-equiv="refresh" content="15"' in render_page(SAMPLE)
    assert "refresh" not in render_page(SAMPLE, refresh_seconds=0)


def test_render_etiqueta_origen_en_espanol() -> None:
    page = render_page(SAMPLE)
    assert "<td>proceso</td>" in page
    assert "<td>Docker</td>" in page
    assert "<td>process</td>" not in page


# ----------------------------------------------------------- lista blanca


def test_allowed_directories_descarta_unc_y_relativas() -> None:
    ports = [
        OccupiedPort(1, 1, "x", "x", Path("//host/share"), "docker", True),
        OccupiedPort(2, 1, "x", "x", Path("relativa/proy"), "process", True),
        OccupiedPort(3, 1, "x", "x", PROJECT_DIR, "process", True),
    ]
    assert allowed_directories(ports) == {PROJECT_DIR}


@pytest.mark.parametrize(
    "value, expected",
    [
        ("localhost", True),
        ("localhost:80", True),
        ("127.0.0.1:8080", True),
        ("[::1]", True),
        ("[::1]:80", True),
        ("evil.example", False),
        ("evil.example:80", False),
        ("", False),
        (None, False),
    ],
)
def test_is_local_host_header(value: str | None, expected: bool) -> None:
    assert is_local_host_header(value) is expected


@pytest.mark.parametrize(
    "origin, site, expected",
    [
        (None, None, True),  # navegador antiguo o curl
        ("http://localhost", "same-origin", True),
        ("http://127.0.0.1:80", None, True),
        ("http://[::1]", None, True),
        ("null", None, True),
        ("https://evil.example", None, False),
        (None, "cross-site", False),
        ("http://localhost", "cross-site", False),
    ],
)
def test_is_local_origin(origin: str | None, site: str | None, expected: bool) -> None:
    assert is_local_origin(origin, site) is expected


def test_is_safe_directory_rechaza_opciones() -> None:
    assert is_safe_directory(Path("-x")) is False


# --------------------------------------------------------------- caché


def test_scan_cache_reutiliza_y_fresh_reescanea(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []

    def fake_scan() -> list[OccupiedPort]:
        calls.append(1)
        return SAMPLE

    monkeypatch.setattr(web, "scan", fake_scan)
    cache = ScanCache(ttl_seconds=60)
    cache.get()
    cache.get()
    assert len(calls) == 1
    cache.fresh()
    assert len(calls) == 2


# ---------------------------------------------------------------- servidor


@pytest.fixture
def servidor(monkeypatch: pytest.MonkeyPatch) -> Iterator[Servidor]:
    """Servidor efímero con scan() fijo y apertura de carpeta registrada, no real."""
    opened: list[Path] = []
    monkeypatch.setattr(web, "scan", lambda: SAMPLE)
    monkeypatch.setattr(web, "open_in_explorer", opened.append)
    monkeypatch.setattr(web, "directory_exists", lambda directory: True)
    monkeypatch.setattr(web.Handler, "cache", ScanCache(ttl_seconds=0))
    server = make_server("127.0.0.1", 0, refresh_seconds=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield host, port, opened
    finally:
        server.shutdown()
        server.server_close()


def _request(
    host: str,
    port: int,
    method: str,
    path: str,
    data: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], str]:
    conn = HTTPConnection(host, port, timeout=5)
    body = urlencode(data) if data is not None else None
    sent = {"Host": "localhost"}
    if body is not None:
        sent["Content-Type"] = "application/x-www-form-urlencoded"
    if headers:
        sent.update(headers)
    conn.request(method, path, body=body, headers=sent)
    response = conn.getresponse()
    response_headers = {k.lower(): v for k, v in response.getheaders()}
    text = response.read().decode("utf-8", errors="replace")
    conn.close()
    return response.status, response_headers, text


def test_get_raiz_devuelve_la_tabla(servidor: Servidor) -> None:
    host, port, _ = servidor
    status, headers, body = _request(host, port, "GET", "/")
    assert status == 200
    assert headers["content-type"] == "text/html; charset=utf-8"
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
    assert headers["x-frame-options"] == "DENY"
    assert "tfm-geoportal" in body


def test_get_otra_ruta_404(servidor: Servidor) -> None:
    host, port, _ = servidor
    assert _request(host, port, "GET", "/otra")[0] == 404


def test_post_abrir_ruta_permitida(servidor: Servidor) -> None:
    host, port, opened = servidor
    status, headers, _ = _request(
        host, port, "POST", "/abrir", {"ruta": str(PROJECT_DIR)}
    )
    assert status == 303
    assert headers["location"] == "/"
    assert opened == [PROJECT_DIR]


def test_post_abrir_ruta_fuera_de_lista_blanca(servidor: Servidor) -> None:
    host, port, opened = servidor
    assert _request(host, port, "POST", "/abrir", {"ruta": "C:\\Windows"})[0] == 400
    assert opened == []


def test_post_abrir_sin_ruta(servidor: Servidor) -> None:
    host, port, opened = servidor
    assert _request(host, port, "POST", "/abrir", {})[0] == 400
    assert opened == []


def test_get_abrir_no_abre_nada(servidor: Servidor) -> None:
    """Un <img src="http://localhost/abrir?ruta=..."> desde otra web no debe funcionar."""
    host, port, opened = servidor
    assert _request(host, port, "GET", "/abrir?ruta=" + str(PROJECT_DIR))[0] == 404
    assert opened == []


def test_rechaza_host_ajeno_dns_rebinding(servidor: Servidor) -> None:
    host, port, opened = servidor
    status, _, _ = _request(host, port, "GET", "/", headers={"Host": "evil.example"})
    assert status == 403
    status, _, _ = _request(
        host,
        port,
        "POST",
        "/abrir",
        {"ruta": str(PROJECT_DIR)},
        {"Host": "evil.example"},
    )
    assert status == 403
    assert opened == []


def test_rechaza_formulario_de_otro_origen(servidor: Servidor) -> None:
    host, port, opened = servidor
    status, _, _ = _request(
        host,
        port,
        "POST",
        "/abrir",
        {"ruta": str(PROJECT_DIR)},
        {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
    )
    assert status == 403
    assert opened == []


def test_acepta_formulario_del_propio_panel(servidor: Servidor) -> None:
    host, port, opened = servidor
    status, _, _ = _request(
        host,
        port,
        "POST",
        "/abrir",
        {"ruta": str(PROJECT_DIR)},
        {"Origin": "http://localhost", "Sec-Fetch-Site": "same-origin"},
    )
    assert status == 303
    assert opened == [PROJECT_DIR]


def test_content_length_invalido_o_enorme(servidor: Servidor) -> None:
    host, port, opened = servidor
    conn = HTTPConnection(host, port, timeout=5)
    conn.putrequest("POST", "/abrir", skip_host=True)
    conn.putheader("Host", "localhost")
    conn.putheader("Content-Length", "abc")
    conn.endheaders()
    assert conn.getresponse().status == 400
    conn.close()

    conn = HTTPConnection(host, port, timeout=5)
    conn.putrequest("POST", "/abrir", skip_host=True)
    conn.putheader("Host", "localhost")
    conn.putheader("Content-Length", str(10**9))
    conn.endheaders()
    assert conn.getresponse().status == 413
    conn.close()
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


def test_por_defecto_solo_loopback() -> None:
    """Nunca 0.0.0.0 ni :: por defecto: el panel revela rutas de proyectos."""
    assert set(LOOPBACK_HOSTS) == {"127.0.0.1", "::1"}
    servers = make_servers(LOOPBACK_HOSTS, 0, refresh_seconds=0)
    try:
        bound = {s.server_address[0] for s in servers}
        assert bound <= {"127.0.0.1", "::1"}
        for server in servers:
            if server.address_family == socket.AF_INET6:
                v6only = server.socket.getsockopt(
                    socket.IPPROTO_IPV6, socket.IPV6_V6ONLY
                )
                assert v6only == 1
    finally:
        for server in servers:
            server.server_close()


def test_make_servers_sigue_si_falta_un_host() -> None:
    # 192.0.2.1 (TEST-NET) no es una interfaz local: ese bind falla y se sigue.
    servers = make_servers(("127.0.0.1", "192.0.2.1"), 0, refresh_seconds=0)
    try:
        assert [s.server_address[0] for s in servers] == ["127.0.0.1"]
    finally:
        for server in servers:
            server.server_close()


def test_make_servers_falla_si_no_abre_ninguno() -> None:
    with pytest.raises(OSError):
        make_servers(("192.0.2.1",), 0, refresh_seconds=0)

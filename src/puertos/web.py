"""Panel web en http://localhost/ con los puertos ocupados y su proyecto.

La página es HTML puro (sin CSS ni JavaScript): una tabla con un enlace al
puerto y un botón 📁 que abre el directorio del proyecto en el explorador de
archivos. Todo lo "dinámico" lo hace el servidor; en la página solo hay
`<meta http-equiv="refresh">` para recargar sola y `<details>` para plegar los
puertos de sistema.

Seguridad: el servidor escucha solo en localhost, pero cualquier web abierta en
el navegador podría lanzar peticiones a http://localhost/ (CSRF). Por eso abrir
una carpeta exige POST y la ruta debe estar en el escaneo actual (lista blanca):
nunca se abre una ruta arbitraria recibida por la red.

Uso:
    puertos-web                # puerto 80, IPv4 + IPv6 (localhost resuelve a ::1)
    puertos-web --port 8080 -v
"""

from __future__ import annotations

import argparse
import html
import logging
import socket
import subprocess
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from .proyectos import OccupiedPort, scan

log = logging.getLogger(__name__)

DEFAULT_PORT = 80
DEFAULT_REFRESH_SECONDS = 15


def render_page(
    ports: list[OccupiedPort], refresh_seconds: int = DEFAULT_REFRESH_SECONDS
) -> str:
    """HTML completo de la página. Solo HTML: sin <style> ni <script>."""
    projects = [p for p in ports if p.source != "sistema"]
    system = [p for p in ports if p.source == "sistema"]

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
    headers = ["Puerto", "Proyecto", "Proceso", "PID", "Directorio"]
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
        html.escape(item.process_name),
        pid,
        directory,
    ]
    if with_actions:
        cells.append(_folder_form(item.directory))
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


def open_in_explorer(directory: Path) -> None:
    """Abre `directory` en el explorador de archivos del sistema.

    Popen (no run): explorer.exe devuelve el control de inmediato y no hay
    nada que esperar. Lista de argumentos, nunca shell=True.
    """
    if sys.platform.startswith("win"):
        subprocess.Popen(["explorer.exe", str(directory)])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(directory)])
    else:
        subprocess.Popen(["xdg-open", str(directory)])


def allowed_directories(ports: list[OccupiedPort]) -> set[Path]:
    """Lista blanca: solo las carpetas que aparecen en el escaneo actual."""
    return {p.directory for p in ports if p.directory is not None}


class Handler(BaseHTTPRequestHandler):
    server_version = "puertos-web"
    refresh_seconds = DEFAULT_REFRESH_SECONDS

    def do_GET(self) -> None:
        if self.path not in ("/", "/index.html"):
            self._send_text(HTTPStatus.NOT_FOUND, "No encontrado")
            return
        page = render_page(scan(), self.refresh_seconds)
        self._send_html(HTTPStatus.OK, page)

    def do_POST(self) -> None:
        if self.path != "/abrir":
            self._send_text(HTTPStatus.NOT_FOUND, "No encontrado")
            return
        requested = self._read_form().get("ruta", [""])[0]
        if not requested:
            self._send_text(HTTPStatus.BAD_REQUEST, "Falta el parámetro 'ruta'")
            return
        target = Path(requested)
        if target not in allowed_directories(scan()):
            log.warning(
                "Rechazada apertura de carpeta fuera de la lista blanca: %s", requested
            )
            self._send_text(
                HTTPStatus.BAD_REQUEST,
                "Ruta no permitida: solo se abren carpetas de proyectos en escucha",
            )
            return
        if not target.is_dir():
            self._send_text(HTTPStatus.BAD_REQUEST, "La carpeta ya no existe")
            return
        try:
            open_in_explorer(target)
        except OSError as error:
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

    def _read_form(self) -> dict[str, list[str]]:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length > 0 else b""
        return parse_qs(raw.decode("utf-8", errors="replace"))

    def _send_html(self, status: HTTPStatus, page: str) -> None:
        data = page.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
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


class DualStackServer(SingleBindServer):
    """Servidor que atiende a la vez en IPv6 e IPv4 sobre el mismo puerto.

    En Windows `localhost` resuelve primero a `::1`; un servidor que solo
    escuche en 127.0.0.1 no respondería al escribir `localhost` en el
    navegador. Escuchar en `::` con IPV6_V6ONLY=0 cubre ambos.
    """

    address_family = socket.AF_INET6

    def server_bind(self) -> None:
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


def make_server(host: str, port: int, refresh_seconds: int) -> ThreadingHTTPServer:
    handler = type(
        "ConfiguredHandler", (Handler,), {"refresh_seconds": refresh_seconds}
    )
    if ":" in host:
        return DualStackServer((host, port), handler)
    return SingleBindServer((host, port), handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--host", default="::", help="Interfaz (por defecto '::' = IPv6+IPv4 local)."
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
        "-v", "--verbose", action="store_true", help="Log de cada petición."
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    try:
        server = make_server(args.host, args.port, args.refresh)
    except OSError as error:
        log.error("No se puede escuchar en [%s]:%d: %s", args.host, args.port, error)
        return 1
    log.info(
        "Panel de puertos en http://localhost:%d/ (escuchando en [%s])",
        args.port,
        args.host,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("Parando el servidor")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

# puertos

Utilidad de puertos TCP locales: comprueba si están **libres u ocupados**, busca
el **primer puerto libre** de un rango (el patrón `800X`) e identifica **qué
proceso** ocupa cada puerto. Nació de un problema real: un servidor local que
chocaba una y otra vez con el `8000`, ocupado por Docker.

## Por qué el método es fiable

Para saber si un puerto está libre se intenta hacer `bind()`, **no** conectar y
ver si algo responde. Es la pregunta que de verdad importa —"¿puedo abrir aquí un
servidor?"— y además detecta los listeners en `0.0.0.0` (como Docker), porque
`0.0.0.0:P` reclama todas las interfaces y el `bind` a `127.0.0.1:P` falla igual.
No se activa `SO_REUSEADDR` en el sondeo: en Windows daría falsos "libre".

## Instalación

```bash
uv pip install -e .            # editable, desde la carpeta del proyecto
uv pip install -e .[proceso]   # + psutil (identificación de proceso más robusta)
```

`psutil` es **opcional**: sin él, el nombre del proceso se obtiene de
`netstat`/`tasklist` (Windows) o `ss` (Linux/Steam Deck). Cero dependencias
obligatorias.

## Uso — línea de comandos

```bash
puertos check 8000 8005 8501     # tabla libre/ocupado + PID y nombre del proceso
puertos find 8000                # primer puerto libre desde 8000 (stdout limpio)
puertos scan 8000-8010           # estado de un rango
puertos --host 0.0.0.0 check 80  # otra interfaz
```

`find` imprime **solo el número** a stdout (los avisos van a stderr), pensado para
scripts:

```bash
PORT=$(puertos find 8000)
python -m http.server "$PORT" --bind 127.0.0.1
```

Ejemplo de salida de `check`:

```
8000   LIBRE
8005   OCUPADO  PID 36580  python.exe
8501   LIBRE
```

## Uso — como librería

```python
from puertos import puerto_libre, buscar_puerto_libre, estado_puertos

if not puerto_libre(8000):
    puerto = buscar_puerto_libre(8000)   # 8001, 8002, ... el primero libre
    print(f"Usaré el {puerto}")

for e in estado_puertos([8000, 8005, 8501]):
    print(e.puerto, "libre" if e.libre else f"ocupado por {e.proceso}")
```

## Desarrollo

```bash
uv pip install -e .[dev]
pytest -q          # tests deterministas: listener en puerto efímero; scan y docker parcheados
ruff check . && black --check . && mypy src/puertos
```

## Panel web en http://localhost/

`puertos-web` levanta un servidor local que muestra **todos los puertos en
escucha y el proyecto que los ocupa**, con un enlace para abrir cada puerto en
el navegador y un botón 📁 que abre la carpeta del proyecto en el explorador de
archivos. La página es **HTML puro** (sin CSS ni JavaScript): se recarga sola
cada 15 s con `<meta http-equiv="refresh">` y los procesos de sistema van
plegados en un `<details>`.

```bash
uv pip install -e .[web]       # psutil, necesario para leer el cwd de cada proceso
puertos-web                    # http://localhost/  (puerto 80)
puertos-web --port 8080 -v     # otro puerto, con log de peticiones
puertos-web --refresh 0        # sin recarga automática
```

Cómo deduce el proyecto:

- **Procesos normales** (uvicorn, streamlit, node...): el directorio de trabajo
  del proceso. Si lanzas el servidor desde la raíz del repo, ese es el proyecto.
- **Contenedores Docker**: todos los puertos publicados cuelgan del mismo
  proceso (`com.docker.backend` o `wslrelay`), así que se consulta `docker ps`,
  que da el nombre del contenedor y la carpeta del `docker-compose.yml`.
- **Procesos de sistema** (svchost, sshd, aplicaciones instaladas en
  `Program Files`...): sin carpeta; se listan aparte y sin botón.

Detalles que conviene saber:

- Escucha en `::` (IPv6 e IPv4 a la vez) porque en Windows `localhost` resuelve
  a `::1`: un servidor solo en `127.0.0.1` no respondería al escribir
  `localhost` en el navegador.
- Abrir una carpeta exige `POST` y la ruta debe estar en el escaneo actual.
  Aunque solo se escuche en localhost, cualquier web abierta en el navegador
  podría disparar peticiones a `http://localhost/` (CSRF); con esa lista blanca
  nunca se abre una ruta que venga de fuera.
- Los puertos de bases de datos (5432-5439, 6379, 6380, 3306, 27017) no llevan
  enlace: no hablan HTTP.

### Arrancar al iniciar sesión (Windows)

```powershell
.\scripts\instalar_inicio.ps1               # crea .venv.win si falta + acceso directo en Inicio
.\scripts\instalar_inicio.ps1 -Desinstalar
```

Deja `puertos-web.lnk` en la carpeta *Inicio* del usuario, que lanza
`pythonw.exe -m puertos.web` sin ventana de consola. Se usa un acceso directo y
no una tarea programada porque `explorer.exe` tiene que abrirse en el escritorio
del usuario, y eso exige que el proceso corra en su sesión interactiva.

## Licencia

MIT.

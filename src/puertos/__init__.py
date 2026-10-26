"""puertos — utilidad de puertos TCP locales.

API pública:
    puerto_libre(puerto, host="127.0.0.1") -> bool
    buscar_puerto_libre(preferido, host="127.0.0.1", intentos=20) -> int | None
    proceso_en_puerto(puerto) -> (pid, nombre) | None
    estado_puertos(puertos, host="127.0.0.1") -> list[EstadoPuerto]
    scan() -> list[OccupiedPort]   # puertos en escucha con su proyecto (requiere psutil)

CLI equivalente: `puertos check|find|scan` (ver puertos.cli) y `puertos-web`
(panel HTML en http://localhost/, ver puertos.web).
"""

from __future__ import annotations

from .core import (
    EstadoPuerto,
    buscar_puerto_libre,
    estado_puertos,
    proceso_en_puerto,
    puerto_libre,
)
from .proyectos import OccupiedPort, scan

__all__ = [
    "EstadoPuerto",
    "OccupiedPort",
    "buscar_puerto_libre",
    "estado_puertos",
    "proceso_en_puerto",
    "puerto_libre",
    "scan",
]

__version__ = "0.2.0"

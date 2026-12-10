"""A-78 — el `.env.example` de la raíz no puede declarar claves sin lector.

Es el fichero que el CI copia a `.env` y el que se copia a mano para levantar
el entorno, y ninguna prueba lo cubría: el 2026-12-10 llevaba cinco claves que
nada leía (`POSTGRES_HOST/PORT`, `REDIS_HOST/PORT` y `ROUTING_CACHE_TTL_SECONDS`,
de la tabla de routing retirada). Una clave sin lector engaña: quien la cambia
cree estar configurando algo.

Los campos se leen con una regex y no importando `Settings`: el job del CI que
corre `scripts/` no instala las dependencias del BFF ni del núcleo. Verificado
el 2026-12-10 que la regex da los 65 campos de `backend/config.py` exactos.
"""

import pathlib
import re

RAIZ = pathlib.Path(__file__).resolve().parents[1]
_CAMPO = re.compile(r"^    ([A-Z][A-Z0-9_]*)\s*:", re.M)
_CLAVE = re.compile(r"^([A-Z][A-Z0-9_]*)=", re.M)
_VARIABLE_COMPOSE = re.compile(r"\$\{([A-Z][A-Z0-9_]*)")


def _lectores() -> set[str]:
    campos = set()
    for config in ("backend/config.py", "jobhunt_core/config.py"):
        campos |= set(_CAMPO.findall((RAIZ / config).read_text(encoding="utf-8")))
    for compose in RAIZ.glob("docker-compose*.yml"):
        campos |= set(_VARIABLE_COMPOSE.findall(compose.read_text(encoding="utf-8")))
    return campos


def test_toda_clave_del_ejemplo_tiene_lector():
    claves = set(_CLAVE.findall((RAIZ / ".env.example").read_text(encoding="utf-8")))
    sin_lector = claves - _lectores()
    assert not sin_lector, f"claves de .env.example que nada lee: {sorted(sin_lector)}"

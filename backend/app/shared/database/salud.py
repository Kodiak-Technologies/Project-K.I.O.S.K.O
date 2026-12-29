"""Chequeo de que ESTA instancia puede llegar a la base de datos.

Lo consume la liveness probe de Cloud Run (`GET /health/db`): si falla varias
veces seguidas, Cloud Run reinicia la instancia. Existe porque el 29/12/2026 la
instancia se quedó sin poder abrir conexiones al pooler y, como `/health` no
mira la BD, siguió figurando sana hasta que alguien la reinició a mano.

Dos decisiones a propósito:

- Usa una conexión PROPIA, no el pool de `session.py`: con las 5 conexiones
  ocupadas (reportes, respaldo) el chequeo esperaría su turno, vencería y se
  reiniciaría un servidor sano.
- Solo cuenta como caída NO PODER LLEGAR a la base. Si Postgres o el pooler
  contestan con un error (clave inválida, demasiados clientes), hay red y
  reiniciar no arregla nada: se registra y se da por alcanzable.
"""

import asyncio
import logging
import time

import asyncpg
from sqlalchemy.engine import make_url

from app.shared.config.settings import settings
from app.shared.database.asyncpg_directo import TIMEOUT_CONEXION_SEGUNDOS, conectar

logger = logging.getLogger(__name__)

# El endpoint es público: el resultado se reutiliza unos segundos para que
# llamarlo en ráfaga no abra una conexión a la base por petición.
VIGENCIA_SEGUNDOS = 10


async def _consultar_base() -> None:
    url = make_url(settings.database_url)
    conn = await conectar(
        host=url.host,
        port=url.port or 5432,
        user=url.username,
        password=url.password,
        database=url.database,
    )
    try:
        await conn.fetchval("SELECT 1")
    finally:
        await conn.close(timeout=2)


class ChequeoBaseDatos:
    def __init__(self, consultar=_consultar_base, limite=TIMEOUT_CONEXION_SEGUNDOS, reloj=time.monotonic):
        self._consultar = consultar
        self._limite = limite
        self._reloj = reloj
        self._lock = asyncio.Lock()
        self._resultado = False
        self._vence: float | None = None

    async def alcanzable(self) -> bool:
        async with self._lock:
            if self._vence is None or self._reloj() >= self._vence:
                self._resultado = await self._probar()
                self._vence = self._reloj() + VIGENCIA_SEGUNDOS
            return self._resultado

    async def _probar(self) -> bool:
        try:
            await asyncio.wait_for(self._consultar(), timeout=self._limite)
        except asyncpg.PostgresConnectionError as exc:
            # Es PostgresError, pero significa que la conexión se cortó.
            logger.error("La base de datos no es alcanzable: %s: %s", type(exc).__name__, exc)
            return False
        except asyncpg.PostgresError as exc:
            logger.warning("La base responde, pero con error: %s: %s", type(exc).__name__, exc)
        except Exception as exc:  # noqa: BLE001 - timeout, red, DNS, TLS
            logger.error("La base de datos no es alcanzable: %s: %s", type(exc).__name__, exc)
            return False
        return True


chequeo_base_datos = ChequeoBaseDatos()

"""Tareas programadas, disparadas desde fuera (Cloud Scheduler).

Cloud Run apaga el servidor cuando no hay tráfico y le quita la CPU fuera de
las peticiones, así que un temporizador dentro del proceso no es confiable.
En su lugar, un cron externo llama a este endpoint una vez al día (3:00 AM
hora Lima) con el header `X-Cron-Token`. Ver backend/DEPLOY.md §7.

Es seguro llamarlo varias veces (reintentos): si hoy ya hay un respaldo
COMPLETADO no se genera otro, y la limpieza solo borra lo vencido.
"""

import logging
import secrets

from fastapi import APIRouter, Depends, Header, HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.modulo_d_documentos import module_container
from app.shared.config.settings import settings
from app.shared.database.session import get_db

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/tareas", tags=["Tareas programadas"])

DIAS_RETENCION_NOTIFICACIONES = 30


def verificar_token_cron(x_cron_token: str | None = Header(default=None)) -> None:
    """Solo deja pasar al disparador que conoce `CRON_TOKEN`."""
    esperado = settings.cron_token
    if not esperado:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Tareas programadas desactivadas: falta configurar CRON_TOKEN.",
        )
    if not x_cron_token or not secrets.compare_digest(x_cron_token, esperado):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Token de cron inválido.")


@router.post("/diaria", dependencies=[Depends(verificar_token_cron)])
async def tarea_diaria(db: AsyncSession = Depends(get_db)):
    """Respaldo de la BD + limpieza de respaldos vencidos + purga de notificaciones.

    Cada paso confirma su propia transacción: si uno falla, los demás igual
    corren. Responde 500 si algo falló, para que Cloud Scheduler reintente.
    """
    resumen: dict = {}
    hubo_error = False

    try:
        resultado = await module_container.ejecutar_respaldo_usecase(db).ejecutar()
        await db.commit()
        r = resultado.respaldo
        resumen["respaldo"] = {
            "estado": "OMITIDO (ya había uno de hoy)" if resultado.omitido else r.estado,
            "archivo": r.archivo_nombre if r else None,
            "tamano_bytes": r.tamano_bytes if r else 0,
            "error": resultado.error,
        }
        hubo_error |= resultado.fallido
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        logger.exception("Error en el respaldo diario")
        resumen["respaldo"] = {"estado": "ERROR", "error": f"{type(exc).__name__}: {exc}"}
        hubo_error = True

    try:
        limpieza = await module_container.limpiar_respaldos_usecase(db).ejecutar()
        await db.commit()
        resumen["limpieza_respaldos"] = {
            "eliminados": limpieza.eliminados,
            "pendientes": limpieza.pendientes,
        }
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        logger.exception("Error limpiando respaldos vencidos")
        resumen["limpieza_respaldos"] = {"error": f"{type(exc).__name__}: {exc}"}
        hubo_error = True

    try:
        eliminadas = await module_container.eliminar_notificaciones_expiradas_usecase(db).ejecutar(
            DIAS_RETENCION_NOTIFICACIONES
        )
        await db.commit()
        resumen["notificaciones_purgadas"] = eliminadas
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        logger.exception("Error purgando notificaciones antiguas")
        resumen["notificaciones_purgadas"] = {"error": f"{type(exc).__name__}: {exc}"}
        hubo_error = True

    logger.info("Tarea diaria terminada: %s", resumen)
    return JSONResponse(status_code=500 if hubo_error else 200, content=resumen)

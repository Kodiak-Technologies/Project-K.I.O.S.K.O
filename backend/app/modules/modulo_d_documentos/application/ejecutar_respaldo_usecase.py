"""Genera un respaldo de la BD, lo sube a Drive y lo registra.

Lo usan dos disparadores:
- El cron diario (`POST /tareas/diaria`), con `forzar=False`: si hoy ya hay un
  respaldo COMPLETADO no hace nada, así los reintentos del cron no duplican.
- El botón "Generar respaldo ahora" (`POST /respaldos`), con `forzar=True`.

Primero se vuelca y se sube, y recién después se escribe la fila (COMPLETADO o
FALLIDO): así no quedan filas PENDIENTE colgadas si el proceso muere a la mitad.

No lanza excepciones por fallos del respaldo: devuelve el resultado con estado
FALLIDO para que el llamador confirme la transacción (la fila FALLIDA y la
notificación quedan guardadas) y decida el código HTTP.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
from typing import Callable, Protocol

from app.modules.modulo_d_documentos.domain.entities import Respaldo
from app.modules.modulo_d_documentos.domain.ports.drive_storage_port import DriveStoragePort
from app.modules.modulo_d_documentos.domain.ports.generador_respaldo_port import GeneradorRespaldoPort
from app.modules.modulo_d_documentos.domain.ports.respaldo_repository_port import RespaldoRepositoryPort
from app.modules.modulo_d_documentos.domain.retencion_respaldos import (
    calcular_expiracion,
    inicio_del_dia,
)
from app.modules.modulo_d_documentos.domain.value_objects import (
    EstadoRespaldo,
    TipoNotificacion,
)

logger = logging.getLogger(__name__)

CARPETA_DRIVE = "respaldos"


class AvisoFalloPort(Protocol):
    """Lo cumple `EnviarNotificacionUseCase` (Telegram + correo + aviso en la app)."""

    async def ejecutar(self, tipo: str, titulo: str, mensaje: str, **kwargs) -> object: ...


@dataclass
class ResultadoRespaldo:
    respaldo: Respaldo | None
    omitido: bool = False
    error: str | None = None

    @property
    def fallido(self) -> bool:
        return self.error is not None


def _ahora_utc() -> datetime:
    return datetime.now(timezone.utc)


class EjecutarRespaldoUseCase:
    def __init__(
        self,
        respaldo_repository: RespaldoRepositoryPort,
        generador: GeneradorRespaldoPort,
        drive_storage: DriveStoragePort,
        aviso_fallo: AvisoFalloPort,
        tz: tzinfo,
        reloj: Callable[[], datetime] = _ahora_utc,
    ) -> None:
        self._repo = respaldo_repository
        self._generador = generador
        self._drive = drive_storage
        self._aviso = aviso_fallo
        self._tz = tz
        self._reloj = reloj

    async def ejecutar(self, forzar: bool = False, usuario_id: int | None = None) -> ResultadoRespaldo:
        ahora = self._reloj()

        if not forzar:
            existente = await self._repo.buscar_completado_desde(inicio_del_dia(ahora, self._tz))
            if existente is not None:
                logger.info("Ya hay un respaldo de hoy (#%s); no se genera otro.", existente.id)
                return ResultadoRespaldo(respaldo=existente, omitido=True)

        nombre = f"tienda_sistema_{ahora.astimezone(self._tz).strftime('%Y%m%d_%H%M%S')}.sql"
        local = ahora.astimezone(self._tz)
        carpeta = f"{CARPETA_DRIVE}/{local:%Y}/{local:%m}"

        try:
            contenido = await self._generador.generar()
            drive_file_id = await self._drive.subir(
                archivo_bytes=contenido, nombre=nombre, carpeta=carpeta
            )
        except Exception as exc:  # noqa: BLE001 — cualquier fallo se registra y se avisa
            error = f"{type(exc).__name__}: {exc}"
            logger.error("Falló el respaldo %s: %s", nombre, error)
            fallido = await self._repo.crear(
                Respaldo(
                    id=None,
                    archivo_nombre=nombre,
                    tamano_bytes=0,
                    estado=EstadoRespaldo.FALLIDO.value,
                    generado_en=ahora,
                    expira_en=calcular_expiracion(ahora, self._tz, completado=False),
                    usuario_id=usuario_id,
                )
            )
            await self._avisar_fallo(nombre, error)
            return ResultadoRespaldo(respaldo=fallido, error=error)

        respaldo = await self._repo.crear(
            Respaldo(
                id=None,
                archivo_nombre=nombre,
                tamano_bytes=len(contenido),
                estado=EstadoRespaldo.COMPLETADO.value,
                generado_en=ahora,
                expira_en=calcular_expiracion(ahora, self._tz),
                usuario_id=usuario_id,
                drive_file_id=drive_file_id,
            )
        )
        logger.info("Respaldo completado: %s (%d bytes).", nombre, len(contenido))
        return ResultadoRespaldo(respaldo=respaldo)

    async def _avisar_fallo(self, nombre: str, error: str) -> None:
        try:
            await self._aviso.ejecutar(
                tipo=TipoNotificacion.SISTEMA.value,
                titulo="⚠️ Falló el respaldo de la base de datos",
                mensaje=f"No se pudo generar o subir {nombre}.\nDetalle: {error}",
            )
        except Exception as exc:  # noqa: BLE001 — el aviso nunca debe tumbar el respaldo
            logger.error("No se pudo enviar el aviso de respaldo fallido: %s", exc)

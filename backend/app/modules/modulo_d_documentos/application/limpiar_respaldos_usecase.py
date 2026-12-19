"""Borra los respaldos vencidos: primero el archivo en Drive, después la fila.

En ese orden a propósito: si Drive falla, la fila se queda y mañana se vuelve a
intentar. Al revés (como era antes) el archivo quedaba huérfano en Drive para
siempre, sin registro que lo apunte.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from app.modules.modulo_d_documentos.domain.ports.drive_storage_port import DriveStoragePort
from app.modules.modulo_d_documentos.domain.ports.respaldo_repository_port import RespaldoRepositoryPort

logger = logging.getLogger(__name__)


@dataclass
class ResultadoLimpieza:
    eliminados: int = 0
    pendientes: int = 0  # no se pudieron borrar de Drive; se reintenta mañana


def _ahora_utc() -> datetime:
    return datetime.now(timezone.utc)


class LimpiarRespaldosUseCase:
    def __init__(
        self,
        respaldo_repository: RespaldoRepositoryPort,
        drive_storage: DriveStoragePort,
        reloj: Callable[[], datetime] = _ahora_utc,
    ) -> None:
        self._repo = respaldo_repository
        self._drive = drive_storage
        self._reloj = reloj

    async def ejecutar(self) -> ResultadoLimpieza:
        resultado = ResultadoLimpieza()
        for respaldo in await self._repo.listar_expirados(self._reloj()):
            if respaldo.drive_file_id:
                try:
                    await self._drive.eliminar(respaldo.drive_file_id)
                except Exception as exc:  # noqa: BLE001
                    logger.error(
                        "No se pudo borrar %s de Drive (se reintenta mañana): %s",
                        respaldo.archivo_nombre,
                        exc,
                    )
                    resultado.pendientes += 1
                    continue
            await self._repo.eliminar(respaldo.id)
            resultado.eliminados += 1
        logger.info(
            "Limpieza de respaldos: %d eliminados, %d pendientes.",
            resultado.eliminados,
            resultado.pendientes,
        )
        return resultado

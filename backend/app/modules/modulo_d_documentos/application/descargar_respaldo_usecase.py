from app.modules.modulo_d_documentos.domain.ports.drive_storage_port import DriveStoragePort
from app.modules.modulo_d_documentos.domain.ports.respaldo_repository_port import RespaldoRepositoryPort
from app.shared.kernel.exceptions import NoEncontradoError


class DescargarRespaldoUseCase:
    """Descarga un respaldo desde Drive y retorna (bytes, nombre de archivo)."""

    def __init__(
        self,
        respaldo_repository: RespaldoRepositoryPort,
        drive_storage: DriveStoragePort,
    ) -> None:
        self._repo = respaldo_repository
        self._drive = drive_storage

    async def ejecutar(self, respaldo_id: int) -> tuple[bytes, str]:
        respaldo = await self._repo.buscar_por_id(respaldo_id)
        if respaldo is None:
            raise NoEncontradoError("Respaldo no encontrado.")
        if not respaldo.drive_file_id:
            raise NoEncontradoError("El respaldo no tiene archivo asociado en Drive.")

        contenido = await self._drive.descargar(respaldo.drive_file_id)
        return contenido, respaldo.archivo_nombre

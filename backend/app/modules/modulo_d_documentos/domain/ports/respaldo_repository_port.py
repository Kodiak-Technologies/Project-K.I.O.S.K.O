from datetime import datetime
from typing import Protocol

from app.modules.modulo_d_documentos.domain.entities import Respaldo


class RespaldoRepositoryPort(Protocol):
    async def crear(self, respaldo: Respaldo) -> Respaldo: ...

    async def listar(
        self, page: int | None = None, page_size: int | None = None
    ) -> tuple[list[Respaldo], int]:
        """(respaldos, total), del más reciente al más antiguo."""
        ...

    async def buscar_por_id(self, respaldo_id: int) -> Respaldo | None:
        """Busca un respaldo por su ID."""
        ...

    async def actualizar(self, respaldo: Respaldo) -> Respaldo:
        """Actualiza un respaldo existente (estado, tamaño, expiración)."""
        ...

    async def buscar_completado_desde(self, desde: datetime) -> Respaldo | None:
        """Algún respaldo COMPLETADO generado en `desde` o después (o None)."""
        ...

    async def listar_expirados(self, ahora: datetime) -> list[Respaldo]:
        """Respaldos con `expira_en` anterior a `ahora`."""
        ...

    async def eliminar(self, respaldo_id: int) -> None:
        """Borra el registro (el archivo de Drive se borra aparte, antes)."""
        ...

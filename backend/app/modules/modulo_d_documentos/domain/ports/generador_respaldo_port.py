from typing import Protocol


class GeneradorRespaldoPort(Protocol):
    async def generar(self) -> bytes:
        """Vuelca la base de datos y devuelve el contenido del archivo .sql."""
        ...

# Adaptador: las ventas de un período para los REPORTES, leídas por SQL directo.
#
# Los reportes agregan sobre todo el período (un año son miles de ventas). Por
# HTTP interno había que recorrer /ventas de 100 en 100: un reporte anual eran
# unas 70 consultas internas con cuatro o cinco viajes a la base cada una, y
# tardaba decenas de segundos. Aquí son tres consultas (ventas, líneas y pagos)
# y devuelve exactamente la misma forma de diccionario que HttpVentaDataProvider,
# así los casos de uso del reporte no cambian.
#
# La venta se fecha por cuándo ocurrió de verdad (`vendida_en` si se vendió sin
# conexión, si no `created_at`), en la zona del negocio: igual que el desglose
# por método de pago, para que los dos cuadren.
#
# Lectura de tablas del Módulo C con la misma justificación que los egresos
# (ver sql_egresos_data_provider.py): es solo lectura para reportes.
from collections import defaultdict
from datetime import date

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.config.settings import settings
from app.shared.kernel.exceptions import ValidacionError


def _a_fecha(valor: str | None, campo: str) -> date | None:
    if valor is None or str(valor).strip() == "":
        return None
    try:
        return date.fromisoformat(str(valor)[:10])
    except ValueError:
        raise ValidacionError(f"{campo} debe tener formato YYYY-MM-DD.")


_FILTRO_FECHA = """
    (COALESCE(v.vendida_en, v.created_at) AT TIME ZONE :tz)::date >= COALESCE(:desde, '-infinity'::date)
    AND (COALESCE(v.vendida_en, v.created_at) AT TIME ZONE :tz)::date <= COALESCE(:hasta, 'infinity'::date)
"""


class SqlVentaReporteProvider:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    def _parametros(self, desde: str | None, hasta: str | None) -> dict:
        return {
            "desde": _a_fecha(desde, "desde"),
            "hasta": _a_fecha(hasta, "hasta"),
            "tz": settings.zona_horaria_negocio,
        }

    async def listar_ventas(self, desde: str | None = None, hasta: str | None = None) -> list[dict]:
        parametros = self._parametros(desde, hasta)
        ventas = (
            await self._db.execute(
                text(
                    f"""
                    SELECT v.id, v.total, v.metodo_pago, v.estado, v.motivo_anulacion,
                           v.vendedor, COALESCE(v.vendida_en, v.created_at) AS fecha
                    FROM ventas v
                    WHERE {_FILTRO_FECHA}
                    ORDER BY v.id DESC
                    """
                ),
                parametros,
            )
        ).all()
        if not ventas:
            return []

        lineas: dict[int, list[dict]] = defaultdict(list)
        for d in (
            await self._db.execute(
                text(
                    f"""
                    SELECT d.venta_id, d.producto_id, d.nombre, d.precio_unitario,
                           d.cantidad, d.cantidad_devuelta
                    FROM detalles_venta d JOIN ventas v ON v.id = d.venta_id
                    WHERE {_FILTRO_FECHA}
                    ORDER BY d.id
                    """
                ),
                parametros,
            )
        ).all():
            lineas[d.venta_id].append(
                {
                    "producto_id": d.producto_id,
                    "nombre": d.nombre,
                    "precio_unitario": float(d.precio_unitario),
                    "cantidad": d.cantidad,
                    "cantidad_devuelta": d.cantidad_devuelta or 0,
                }
            )

        pagos: dict[int, list[dict]] = defaultdict(list)
        for p in (
            await self._db.execute(
                text(
                    f"""
                    SELECT p.venta_id, p.codigo_metodo, p.monto, p.es_efectivo, p.monto_recibido
                    FROM pagos_venta p JOIN ventas v ON v.id = p.venta_id
                    WHERE {_FILTRO_FECHA}
                    ORDER BY p.id
                    """
                ),
                parametros,
            )
        ).all():
            monto = float(p.monto)
            recibido = float(p.monto_recibido) if p.monto_recibido is not None else None
            pagos[p.venta_id].append(
                {
                    "metodo": p.codigo_metodo,
                    "monto": monto,
                    "es_efectivo": p.es_efectivo,
                    "monto_recibido": recibido,
                    "vuelto": max(0.0, recibido - monto) if recibido is not None else 0.0,
                }
            )

        return [
            {
                "id": v.id,
                "total": float(v.total),
                "metodo_pago": v.metodo_pago,
                "estado": v.estado,
                "motivo_anulacion": v.motivo_anulacion,
                "vendedor": v.vendedor,
                "fecha": v.fecha,
                "vuelto": sum(p["vuelto"] for p in pagos.get(v.id, [])),
                "pagos": pagos.get(v.id, []),
                "items": lineas.get(v.id, []),
            }
            for v in ventas
        ]

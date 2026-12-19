"""Política de retención de respaldos: 7 diarios + 4 semanales.

Cada respaldo nace con su fecha de expiración ya calculada, así la limpieza
solo borra los que tienen `expira_en < ahora` y la pantalla de Respaldos
muestra la fecha real en la columna "Expira".

- Respaldo de lunes a sábado → vive 7 días (los "diarios").
- Respaldo de domingo (hora del negocio) → vive 28 días (los "semanales").
- Respaldo fallido → vive 7 días: sirve de historial, no ocupa Drive.

Resultado en régimen: los 7 últimos días + los domingos de las 4 últimas
semanas (~10-11 archivos en Drive).
"""

from datetime import datetime, time, timedelta, tzinfo

DIAS_RETENCION_DIARIO = 7
DIAS_RETENCION_SEMANAL = 28
_DOMINGO = 6  # datetime.weekday(): lunes=0 … domingo=6


def es_respaldo_semanal(generado_en: datetime, tz: tzinfo) -> bool:
    """True si el respaldo se generó un domingo en la zona horaria del negocio."""
    return generado_en.astimezone(tz).weekday() == _DOMINGO


def calcular_expiracion(generado_en: datetime, tz: tzinfo, completado: bool = True) -> datetime:
    """Fecha en que el respaldo deja de conservarse."""
    if completado and es_respaldo_semanal(generado_en, tz):
        return generado_en + timedelta(days=DIAS_RETENCION_SEMANAL)
    return generado_en + timedelta(days=DIAS_RETENCION_DIARIO)


def inicio_del_dia(ahora: datetime, tz: tzinfo) -> datetime:
    """Medianoche de "hoy" según la zona del negocio (con tz, comparable con UTC)."""
    local = ahora.astimezone(tz)
    return datetime.combine(local.date(), time.min, tzinfo=tz)

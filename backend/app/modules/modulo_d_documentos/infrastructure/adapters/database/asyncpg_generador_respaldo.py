"""Volcado de la BD a un .sql (solo datos) con asyncpg directo, sin `pg_dump`.

Por qué no `pg_dump`: el `postgresql-client` de la imagen (Debian) puede ser
más viejo que el Postgres de Supabase, y `pg_dump` se niega a volcar un
servidor de versión mayor. Este volcado solo necesita SELECTs.

El archivo resultante tiene, en orden:
  1. DELETE de cada tabla (hijos antes que padres).
  2. INSERT fila por fila (padres antes que hijos).
  3. setval de cada secuencia.
No incluye la estructura (CREATE TABLE): al restaurar, el esquema ya tiene que
existir (`alembic upgrade head`). Lo restaura `scripts/restaurar_respaldo.py`.
"""

import io
from datetime import date, datetime, time, timezone
from decimal import Decimal

from app.modules.modulo_d_documentos.domain.ports.generador_respaldo_port import GeneradorRespaldoPort
from app.shared.database.asyncpg_directo import conectar

# Orden de tablas respetando foreign keys.
#
# OJO al tocar esta lista: las tablas de la BD que no estén aquí se vuelcan al
# final en orden alfabético, lo que puede romper el orden de las FK al
# restaurar. Debe coincidir con `db/schema.sql`.
TABLAS_ORDEN = [
    # Módulo A — seguridad
    "roles",
    "permisos",
    "rol_permisos",
    "usuarios",
    "sesiones",
    "bitacora_auditoria",
    "configuracion_negocio",
    # Módulo B — inventario
    "categorias",
    "proveedores",
    "productos",
    "solicitudes_ingreso",
    "detalle_solicitud",
    "pagos_proveedor",
    "movimientos_inventario",
    "historial_precios",
    # Módulo C — ventas y caja
    "metodos_pago",
    "turnos_caja",
    "arqueos",
    "ventas",
    "detalles_venta",
    "pagos_venta",
    "anulaciones",
    # Módulo D — documentos
    "notificaciones",
    "config_notificaciones",
    "respaldos",
    "oauth_tokens",
]

# Tablas que NO se respaldan:
# - oauth_tokens: el refresh token de Google Drive quedaría en texto plano en el
#   propio Drive, y restaurar uno viejo desconectaría Drive.
# - sesiones: refresh tokens de los usuarios; tras restaurar todos vuelven a
#   iniciar sesión, que es lo correcto.
# - respaldos: el historial de respaldos es de la BD viva, no del respaldo.
# - alembic_version: la versión del esquema la maneja Alembic, no el respaldo.
TABLAS_EXCLUIDAS = frozenset({"oauth_tokens", "sesiones", "respaldos", "alembic_version"})


def parsear_database_url(url: str) -> dict:
    """Extrae host, port, user, password, dbname de DATABASE_URL."""
    raw = url.replace("postgresql+asyncpg://", "").replace("postgresql://", "")
    auth, _, host_db = raw.rpartition("@")
    user, _, password = auth.partition(":")
    host_port, _, dbname = host_db.partition("/")
    dbname = dbname.split("?", 1)[0]
    host, _, port = host_port.partition(":")
    return {
        "host": host,
        "port": int(port) if port else 5432,
        "user": user,
        "password": password,
        "dbname": dbname,
    }


def escapar_valor(valor) -> str:
    """Convierte un valor Python a literal SQL."""
    if valor is None:
        return "NULL"
    if isinstance(valor, bool):
        return "TRUE" if valor else "FALSE"
    if isinstance(valor, (int, float, Decimal)):
        return str(valor)
    if isinstance(valor, (datetime, date, time)):
        return f"'{valor.isoformat()}'"
    s = str(valor).replace("'", "''")
    return f"'{s}'"


async def volcar(conn) -> str:
    """Genera el .sql leyendo con `conn` (debe estar dentro de una transacción)."""
    buffer = io.StringIO()
    buffer.write("-- Respaldo generado automáticamente (solo datos)\n")
    buffer.write(f"-- Fecha: {datetime.now(timezone.utc).isoformat()}\n")
    buffer.write(f"-- Tablas excluidas: {', '.join(sorted(TABLAS_EXCLUIDAS))}\n\n")

    tablas_bd = await conn.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    nombres_bd = {t["tablename"] for t in tablas_bd} - TABLAS_EXCLUIDAS

    tablas_a_volcar = [t for t in TABLAS_ORDEN if t in nombres_bd]
    tablas_a_volcar.extend(sorted(nombres_bd - set(tablas_a_volcar)))

    datos_tablas: dict[str, tuple[list[str], list]] = {}
    for tabla in tablas_a_volcar:
        columnas = await conn.fetch(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = $1
            ORDER BY ordinal_position
            """,
            tabla,
        )
        if not columnas:
            continue
        nombres_col = [c["column_name"] for c in columnas]
        filas = await conn.fetch(f'SELECT * FROM "{tabla}"')
        datos_tablas[tabla] = (nombres_col, filas)

    buffer.write("-- DELETEs (orden inverso para respetar FKs)\n")
    for tabla in reversed(list(datos_tablas.keys())):
        buffer.write(f'DELETE FROM "{tabla}";\n')
    buffer.write("\n")

    for tabla, (nombres_col, filas) in datos_tablas.items():
        buffer.write(f"-- Tabla: {tabla} ({len(filas)} registros)\n")

        # usuarios.deleted_by es FK a la misma tabla: se inserta sin esa columna
        # y luego se restaura con UPDATE.
        if tabla == "usuarios" and "deleted_by" in nombres_col:
            cols_sin_deleted = [c for c in nombres_col if c != "deleted_by"]
            cols = ", ".join(f'"{c}"' for c in cols_sin_deleted)
            ids_con_deleted: list[tuple[int, int]] = []
            for fila in filas:
                if fila["deleted_by"] is not None:
                    ids_con_deleted.append((fila["id"], fila["deleted_by"]))
                vals = ", ".join(escapar_valor(fila[c]) for c in cols_sin_deleted)
                buffer.write(f'INSERT INTO "{tabla}" ({cols}) VALUES ({vals});\n')
            if ids_con_deleted:
                buffer.write("-- Restaurar deleted_by (FK autorreferencial)\n")
                for uid, deleted_by in ids_con_deleted:
                    buffer.write(f"UPDATE usuarios SET deleted_by = {deleted_by} WHERE id = {uid};\n")
        else:
            cols = ", ".join(f'"{n}"' for n in nombres_col)
            for fila in filas:
                vals = ", ".join(escapar_valor(fila[n]) for n in nombres_col)
                buffer.write(f'INSERT INTO "{tabla}" ({cols}) VALUES ({vals});\n')
        buffer.write("\n")

    buffer.write("-- Resetear secuencias\n")
    for tabla, (nombres_col, _filas) in datos_tablas.items():
        if "id" not in nombres_col:
            continue
        seq = await conn.fetchval("SELECT pg_get_serial_sequence($1, 'id')", f'public."{tabla}"')
        if not seq:
            continue
        max_id = await conn.fetchval(f'SELECT COALESCE(MAX(id), 0) FROM "{tabla}"')
        if max_id:  # setval(seq, 0) es inválido: tabla vacía => la secuencia queda como está
            buffer.write(f"SELECT setval('{seq}', {max_id});\n")

    return buffer.getvalue()


class AsyncpgGeneradorRespaldo(GeneradorRespaldoPort):
    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    async def generar(self) -> bytes:
        if not self._database_url:
            raise RuntimeError("DATABASE_URL no está configurada.")
        p = parsear_database_url(self._database_url)
        conn = await conectar(
            host=p["host"],
            port=p["port"],
            user=p["user"],
            password=p["password"],
            database=p["dbname"],
        )
        try:
            # REPEATABLE READ: todas las tablas se leen en la misma "foto", aunque
            # entren ventas mientras corre el volcado. Detrás del pooler en
            # transaction mode, además, la transacción fija una sola conexión física.
            async with conn.transaction(isolation="repeatable_read", readonly=True):
                sql = await volcar(conn)
        finally:
            await conn.close()
        return sql.encode("utf-8")

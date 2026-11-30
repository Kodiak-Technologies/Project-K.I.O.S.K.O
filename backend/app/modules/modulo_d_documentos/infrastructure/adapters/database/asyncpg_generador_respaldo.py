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

Formato: cada sentencia ocupa UNA sola línea. Los textos con saltos de línea o
barras invertidas se escriben como `E'...'` con `\\n`, `\\r` y `\\\\`; así el
archivo también se puede leer y filtrar línea por línea sin partir un INSERT.
"""

import io
import math
from datetime import date, datetime, time, timezone
from decimal import Decimal
from urllib.parse import unquote, urlsplit

from app.modules.modulo_d_documentos.domain.ports.generador_respaldo_port import GeneradorRespaldoPort
from app.shared.database.asyncpg_directo import conectar

# Tablas que NO se respaldan:
# - oauth_tokens: el refresh token de Google Drive quedaría en texto plano en el
#   propio Drive, y restaurar uno viejo desconectaría Drive.
# - sesiones: refresh tokens de los usuarios; tras restaurar todos vuelven a
#   iniciar sesión, que es lo correcto.
# - respaldos: el historial de respaldos es de la BD viva, no del respaldo.
# - alembic_version: la versión del esquema la maneja Alembic, no el respaldo.
TABLAS_EXCLUIDAS = frozenset({"oauth_tokens", "sesiones", "respaldos", "alembic_version"})

_SQL_FKS = """
    SELECT h.relname AS hijo, p.relname AS padre, a.attname AS columna
    FROM pg_constraint k
    JOIN pg_class h ON h.oid = k.conrelid
    JOIN pg_class p ON p.oid = k.confrelid
    JOIN pg_namespace n ON n.oid = h.relnamespace
    JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = ANY (k.conkey)
    WHERE k.contype = 'f' AND n.nspname = 'public'
"""


def parsear_database_url(url: str) -> dict:
    """Extrae host, port, user, password, dbname de DATABASE_URL.

    Decodifica el usuario y la contraseña (`%40` -> `@`), igual que SQLAlchemy:
    sin esto, una contraseña con caracteres especiales funciona en la app pero
    falla en el respaldo.
    """
    partes = urlsplit(url.replace("postgresql+asyncpg://", "postgresql://", 1))
    return {
        "host": partes.hostname or "",
        "port": partes.port or 5432,
        "user": unquote(partes.username or ""),
        "password": unquote(partes.password or ""),
        "dbname": unquote(partes.path.lstrip("/")),
    }


def _literal_texto(s: str) -> str:
    if "\\" in s or "\n" in s or "\r" in s:
        s = s.replace("\\", "\\\\").replace("'", "''").replace("\n", "\\n").replace("\r", "\\r")
        return f"E'{s}'"
    return "'" + s.replace("'", "''") + "'"


def escapar_valor(valor) -> str:
    """Convierte un valor Python a literal SQL de una sola línea."""
    if valor is None:
        return "NULL"
    if isinstance(valor, bool):
        return "TRUE" if valor else "FALSE"
    if isinstance(valor, int):
        return str(valor)
    if isinstance(valor, float):
        return repr(valor) if math.isfinite(valor) else f"'{valor}'"
    if isinstance(valor, Decimal):
        return str(valor) if valor.is_finite() else f"'{valor}'"
    if isinstance(valor, (datetime, date, time)):
        return f"'{valor.isoformat()}'"
    if isinstance(valor, (bytes, bytearray, memoryview)):
        return f"'\\x{bytes(valor).hex()}'"
    return _literal_texto(str(valor))


def dividir_sentencias(sql: str) -> list[str]:
    """Parte un .sql en sentencias (sin el `;` final), respetando las comillas.

    Entiende '...' (con '' escapado), E'...' (con barras invertidas), "..." y
    comentarios `--`. Sirve también para respaldos viejos, que escribían los
    saltos de línea tal cual dentro de los textos.
    """
    sentencias: list[str] = []
    trozos: list[str] = []
    n = len(sql)
    inicio = 0
    i = 0

    def cerrar(fin: int) -> None:
        trozos.append(sql[inicio:fin])
        sentencia = "".join(trozos).strip()
        trozos.clear()
        if sentencia:
            sentencias.append(sentencia)

    while i < n:
        c = sql[i]
        if c == "'":
            es_e = i > 0 and sql[i - 1] in "Ee" and (i < 2 or not (sql[i - 2].isalnum() or sql[i - 2] == "_"))
            i += 1
            while i < n:
                if es_e and sql[i] == "\\":
                    i += 2
                    continue
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    break
                i += 1
            i += 1
        elif c == '"':
            i += 1
            while i < n:
                if sql[i] == '"':
                    if i + 1 < n and sql[i + 1] == '"':
                        i += 2
                        continue
                    break
                i += 1
            i += 1
        elif c == "-" and sql.startswith("--", i):
            fin = sql.find("\n", i)
            fin = n if fin == -1 else fin
            trozos.append(sql[inicio:i])
            inicio = i = fin
        elif c == ";":
            cerrar(i)
            inicio = i = i + 1
        else:
            i += 1

    cerrar(n)
    return sentencias


def ordenar_por_dependencias(tablas: set[str], fks: list[tuple[str, str]]) -> list[str]:
    """Padres antes que hijos según las FK reales de la BD (orden estable).

    Ignora las autorreferencias. Si hubiera un ciclo, lo rompe por orden
    alfabético (al restaurar las FK están desactivadas, así que no falla).
    """
    padres: dict[str, set[str]] = {t: set() for t in tablas}
    for hijo, padre in fks:
        if hijo in tablas and padre in tablas and hijo != padre:
            padres[hijo].add(padre)

    orden: list[str] = []
    colocadas: set[str] = set()
    pendientes = set(tablas)
    while pendientes:
        listas = sorted(t for t in pendientes if padres[t] <= colocadas) or [min(pendientes)]
        for t in listas:
            orden.append(t)
            colocadas.add(t)
            pendientes.discard(t)
    return orden


async def volcar(conn) -> str:
    """Genera el .sql leyendo con `conn` (debe estar dentro de una transacción)."""
    buffer = io.StringIO()
    buffer.write("-- Respaldo generado automáticamente (solo datos)\n")
    buffer.write(f"-- Fecha: {datetime.now(timezone.utc).isoformat()}\n")
    buffer.write(f"-- Tablas excluidas: {', '.join(sorted(TABLAS_EXCLUIDAS))}\n\n")

    tablas_bd = await conn.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    nombres_bd = {t["tablename"] for t in tablas_bd} - TABLAS_EXCLUIDAS

    fks = await conn.fetch(_SQL_FKS)
    tablas_a_volcar = ordenar_por_dependencias(nombres_bd, [(f["hijo"], f["padre"]) for f in fks])
    # Columnas que apuntan a su propia tabla (p. ej. usuarios.deleted_by): se
    # insertan en NULL y se completan con UPDATE al final de la tabla.
    autorreferencias: dict[str, set[str]] = {}
    for f in fks:
        if f["hijo"] == f["padre"]:
            autorreferencias.setdefault(f["hijo"], set()).add(f["columna"])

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
        diferidas = sorted(autorreferencias.get(tabla, set()) & set(nombres_col))
        if "id" not in nombres_col:
            diferidas = []
        cols_insert = [c for c in nombres_col if c not in diferidas]
        cols = ", ".join(f'"{c}"' for c in cols_insert)
        updates: list[str] = []
        for fila in filas:
            vals = ", ".join(escapar_valor(fila[c]) for c in cols_insert)
            buffer.write(f'INSERT INTO "{tabla}" ({cols}) VALUES ({vals});\n')
            asignaciones = [f'"{c}" = {escapar_valor(fila[c])}' for c in diferidas if fila[c] is not None]
            if asignaciones:
                updates.append(
                    f'UPDATE "{tabla}" SET {", ".join(asignaciones)} WHERE "id" = {escapar_valor(fila["id"])};\n'
                )
        if updates:
            buffer.write("-- Restaurar FK autorreferencial\n")
            buffer.writelines(updates)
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

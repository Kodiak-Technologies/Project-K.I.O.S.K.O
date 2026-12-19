"""Restaurar un respaldo desde Google Drive.

Uso (desde backend/):
    python -m scripts.restaurar_respaldo                    # modo interactivo
    python -m scripts.restaurar_respaldo <nombre_archivo>   # directo (sin confirmar)

Requiere las variables de entorno en .env:
    DATABASE_URL, GOOGLE_DRIVE_CLIENT_ID, GOOGLE_DRIVE_CLIENT_SECRET
"""

import asyncio
import io
import os
import sys
from datetime import timezone
from pathlib import Path

import asyncpg
from dotenv import load_dotenv
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

from app.modules.modulo_d_documentos.infrastructure.adapters.database.asyncpg_generador_respaldo import (
    dividir_sentencias,
    parsear_database_url,
)
from app.shared.database.asyncpg_directo import conectar

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

BACKEND_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BACKEND_DIR / ".env")

GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"

# Tablas que el restore NO toca (se quedan como están en la BD actual):
# - respaldos: el historial de respaldos es de la BD viva.
# - oauth_tokens: el token vigente de Google Drive; restaurar uno viejo
#   desconectaría Drive (y los respaldos nuevos ya no lo incluyen).
# - alembic_version: la versión del esquema la maneja Alembic.
# `sesiones` SÍ se vacía: tras restaurar, todos vuelven a iniciar sesión.
TABLAS_PRESERVADAS = frozenset({"respaldos", "oauth_tokens", "alembic_version"})

# FKs de las tablas preservadas hacia tablas que se reemplazan. Si tras
# restaurar el usuario ya no existe, la referencia se pone en NULL (lo que
# habría hecho su ON DELETE SET NULL); si existe, se conserva.
REFERENCIAS_PRESERVADAS = [
    ("respaldos", "usuario_id", "usuarios"),
    ("oauth_tokens", "usuario_id", "usuarios"),
]

# Sentencias por viaje a la BD: ejecutarlas de a una tardaría horas por red.
TAMANO_LOTE = 500


def _es_de_tabla_preservada(sentencia: str) -> bool:
    for tabla in TABLAS_PRESERVADAS:
        if sentencia.startswith(f'INSERT INTO "{tabla}"'):
            return True
        if sentencia.upper().startswith("SELECT SETVAL(") and f"{tabla}_id_seq" in sentencia:
            return True
    return False


def sentencias_a_ejecutar(sql_content: str) -> list[str]:
    """Sentencias del respaldo que se aplican (sin DELETE ni tablas preservadas)."""
    resultado = []
    for sentencia in dividir_sentencias(sql_content):
        mayus = sentencia.upper()
        if mayus.startswith("DELETE FROM"):
            continue  # el borrado lo hace aplicar_respaldo() sobre la BD actual
        # Respaldos viejos (antes de excluir estas tablas) sí traen sus
        # INSERT/setval: se saltan para no pisar ni duplicar lo preservado.
        if _es_de_tabla_preservada(sentencia):
            continue
        if mayus.startswith("SELECT SETVAL(") and sentencia.rstrip().endswith(", 0)"):
            continue
        resultado.append(sentencia)
    return resultado


# ---------------------------------------------------------------------------
# Google Drive
# ---------------------------------------------------------------------------

async def _obtener_credenciales_drive(conn: asyncpg.Connection) -> Credentials:
    """Obtiene credenciales OAuth de Drive desde la BD y las refresca si es necesario."""
    client_id = os.environ.get("GOOGLE_DRIVE_CLIENT_ID", "")
    client_secret = os.environ.get("GOOGLE_DRIVE_CLIENT_SECRET", "")
    if not client_id or not client_secret:
        raise RuntimeError("GOOGLE_DRIVE_CLIENT_ID o GOOGLE_DRIVE_CLIENT_SECRET no configurados en .env")

    fila = await conn.fetchrow(
        "SELECT access_token, refresh_token, token_expiry "
        "FROM oauth_tokens WHERE proveedor = 'google_drive' LIMIT 1"
    )
    if fila is None:
        raise RuntimeError("No hay tokens de Google Drive en la BD. Ejecuta GET /drive/auth-url primero.")

    expiry = fila["token_expiry"]
    if expiry is not None and expiry.tzinfo is not None:
        expiry = expiry.replace(tzinfo=None)

    creds = Credentials(
        token=fila["access_token"],
        refresh_token=fila["refresh_token"],
        token_uri=GOOGLE_TOKEN_URL,
        client_id=client_id,
        client_secret=client_secret,
        expiry=expiry,
    )

    if creds.expired or not creds.valid:
        print("  Refrescando token de Drive...")
        await asyncio.to_thread(creds.refresh, Request())
        await conn.execute(
            "UPDATE oauth_tokens SET access_token = $1, token_expiry = $2 "
            "WHERE proveedor = 'google_drive'",
            creds.token,
            creds.expiry.replace(tzinfo=timezone.utc) if creds.expiry else None,
        )

    return creds


async def _listar_respaldos_drive(service) -> list[dict]:
    """Lista los .sql de Drive (busca en subcarpetas como respaldos/2026/07/)."""
    results = await asyncio.to_thread(
        service.files().list(
            q="name contains '.sql' and trashed=false",
            fields="files(id, name, size, createdTime)",
            orderBy="name desc",
        ).execute
    )
    # `contains` también trae p. ej. ".sql.enc": solo sirven los .sql en texto.
    return [f for f in results.get("files", []) if f["name"].endswith(".sql")]


async def _descargar_archivo(service, file_id: str) -> bytes:
    """Descarga un archivo de Drive por su ID."""
    request = service.files().get_media(fileId=file_id)
    buffer = io.BytesIO()
    downloader = MediaIoBaseDownload(buffer, request)
    done = False
    while not done:
        _, done = await asyncio.to_thread(downloader.next_chunk)
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Restore
# ---------------------------------------------------------------------------

async def aplicar_respaldo(conn: asyncpg.Connection, sql_content: str) -> int:
    """Reemplaza los datos de la BD por los del respaldo. Retorna las sentencias ejecutadas.

    Debe llamarse DENTRO de una transacción (la abre `_restaurar`); si algo
    falla, el llamador revierte y la BD queda como estaba.

    Con `session_replication_role = replica` no se disparan las FK ni los
    triggers de usuario (inmutabilidad de bitácora, comprobantes, etc.), así que
    el orden de borrado/inserción no importa y sirve para tablas nuevas que
    este script no conoce.
    """
    sentencias = sentencias_a_ejecutar(sql_content)

    await conn.execute("SET LOCAL session_replication_role = 'replica'")

    tablas_bd = {
        t["tablename"]
        for t in await conn.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    }
    print("  Eliminando datos actuales...")
    for tabla in sorted(tablas_bd - TABLAS_PRESERVADAS):
        await conn.execute(f'DELETE FROM "{tabla}"')

    print(f"  Insertando datos del respaldo ({len(sentencias)} sentencias)...")
    for i in range(0, len(sentencias), TAMANO_LOTE):
        await conn.execute(";\n".join(sentencias[i : i + TAMANO_LOTE]))

    for tabla, columna, padre in REFERENCIAS_PRESERVADAS:
        if tabla in tablas_bd and padre in tablas_bd:
            await conn.execute(
                f'UPDATE "{tabla}" SET "{columna}" = NULL '
                f'WHERE "{columna}" IS NOT NULL '
                f'AND NOT EXISTS (SELECT 1 FROM "{padre}" p WHERE p.id = "{tabla}"."{columna}")'
            )

    return len(sentencias)


async def _restaurar(sql_content: str, conn: asyncpg.Connection) -> None:
    """Ejecuta el restore completo dentro de una transacción (todo o nada)."""
    try:
        async with conn.transaction():
            ejecutadas = await aplicar_respaldo(conn, sql_content)
    except Exception as e:
        print(f"\n  ERROR: {e}")
        print("  Se revirtieron todos los cambios (ROLLBACK): la BD quedó como estaba.")
        raise
    print(f"  Transacción confirmada ({ejecutadas} sentencias ejecutadas).")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

async def main(nombre_archivo: str | None = None) -> None:
    database_url = os.environ.get("DATABASE_URL", "")
    if not database_url:
        print("ERROR: DATABASE_URL no configurada en .env")
        sys.exit(1)

    db_params = parsear_database_url(database_url)
    conn = await conectar(
        host=db_params["host"],
        port=db_params["port"],
        user=db_params["user"],
        password=db_params["password"],
        database=db_params["dbname"],
    )

    try:
        print("\n=== Restaurar respaldo desde Google Drive ===\n")

        # 1. Conectar a Drive
        print("Conectando a Google Drive...")
        creds = await _obtener_credenciales_drive(conn)
        service = await asyncio.to_thread(build, "drive", "v3", credentials=creds)

        # 2. Listar archivos
        print("Buscando respaldos disponibles...")
        archivos = await _listar_respaldos_drive(service)

        if not archivos:
            print("No se encontraron archivos .sql en la carpeta de respaldos de Drive.")
            return

        print(f"\nArchivos disponibles ({len(archivos)}):\n")
        for i, archivo in enumerate(archivos, 1):
            nombre = archivo["name"]
            tamano = int(archivo.get("size", 0))
            tamano_mb = tamano / (1024 * 1024)
            fecha = archivo.get("createdTime", "N/A")
            print(f"  {i}. {nombre}  ({tamano_mb:.1f} MB, {fecha})")

        # 3. Seleccionar archivo
        if nombre_archivo:
            archivo_seleccionado = next((a for a in archivos if a["name"] == nombre_archivo), None)
            if archivo_seleccionado is None:
                print(f"Archivo '{nombre_archivo}' no encontrado en la lista. Abortando.")
                return
            print(f"\nArchivo seleccionado (CLI): {archivo_seleccionado['name']}")
        else:
            print()
            nombre_input = input("Ingrese el nombre del archivo: ").strip()
            if not nombre_input:
                print("No se ingresó ningún nombre. Abortando.")
                return
            archivo_seleccionado = next((a for a in archivos if a["name"] == nombre_input), None)
            if archivo_seleccionado is None:
                print(f"Archivo '{nombre_input}' no encontrado en la lista. Abortando.")
                return

        # 4. Confirmar
        if not nombre_archivo:
            print(f"\nArchivo seleccionado: {archivo_seleccionado['name']}")
            confirmacion = input("¿Está seguro? Esto REEMPLAZARÁ toda la base de datos actual. (s/n): ").strip().lower()
            if confirmacion != "s":
                print("Operación cancelada.")
                return

        # 5. Descargar
        print("\nDescargando respaldo...")
        sql_bytes = await _descargar_archivo(service, archivo_seleccionado["id"])
        sql_content = sql_bytes.decode("utf-8")
        tamano_mb = len(sql_bytes) / (1024 * 1024)
        print(f"  Respaldo descargado ({tamano_mb:.1f} MB)")

        # 6. Restaurar
        print("\nRestaurando...")
        await _restaurar(sql_content, conn)

        print("\n¡Respaldo restaurado exitosamente!\n")

    finally:
        await conn.close()


if __name__ == "__main__":
    if sys.platform == "win32":
        # asyncpg y el loop por defecto de Windows no se llevan bien.
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    archivo = sys.argv[1] if len(sys.argv) > 1 else None
    asyncio.run(main(archivo))

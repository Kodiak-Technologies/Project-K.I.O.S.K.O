"""Respaldos de la BD: casos de uso, política de retención y formato del .sql.

Todo con dobles en memoria: sin BD, sin Drive y sin red.
"""

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app.modules.modulo_d_documentos.application.ejecutar_respaldo_usecase import EjecutarRespaldoUseCase
from app.modules.modulo_d_documentos.application.limpiar_respaldos_usecase import LimpiarRespaldosUseCase
from app.modules.modulo_d_documentos.domain.retencion_respaldos import calcular_expiracion, inicio_del_dia
from app.modules.modulo_d_documentos.infrastructure.adapters.database.asyncpg_generador_respaldo import (
    dividir_sentencias,
    escapar_valor,
    ordenar_por_dependencias,
    parsear_database_url,
    volcar,
)
from scripts.restaurar_respaldo import sentencias_a_ejecutar

TZ = ZoneInfo("America/Lima")
# Domingo 29/11/2026, 03:00 en Lima.
DOMINGO_3AM = datetime(2026, 11, 29, 8, 0, tzinfo=timezone.utc)


# --------------------------------------------------------------------------- dobles


class RepoFake:
    def __init__(self):
        self.filas = []

    async def crear(self, r):
        r.id = len(self.filas) + 1
        self.filas.append(r)
        return r

    async def buscar_completado_desde(self, desde):
        c = [r for r in self.filas if r.estado == "COMPLETADO" and r.generado_en >= desde]
        return c[-1] if c else None

    async def listar_expirados(self, ahora):
        return [r for r in self.filas if r.expira_en < ahora]

    async def eliminar(self, respaldo_id):
        self.filas = [r for r in self.filas if r.id != respaldo_id]


class GeneradorFake:
    def __init__(self, falla=False):
        self.falla = falla

    async def generar(self):
        if self.falla:
            raise RuntimeError("bd caída")
        return b"-- sql"


class DriveFake:
    def __init__(self, falla_borrar=False):
        self.subidos = []
        self.borrados = []
        self.falla_borrar = falla_borrar

    async def subir(self, archivo_bytes, nombre, carpeta):
        self.subidos.append((nombre, carpeta))
        return f"id-{len(self.subidos)}"

    async def eliminar(self, file_id):
        if self.falla_borrar:
            raise RuntimeError("drive 500")
        self.borrados.append(file_id)


class AvisoFake:
    def __init__(self):
        self.avisos = []

    async def ejecutar(self, tipo, titulo, mensaje, **kwargs):
        self.avisos.append((titulo, mensaje))


def _usecase(repo, drive=None, aviso=None, falla=False, ahora=DOMINGO_3AM):
    return EjecutarRespaldoUseCase(
        repo, GeneradorFake(falla), drive or DriveFake(), aviso or AvisoFake(), TZ, reloj=lambda: ahora
    )


# --------------------------------------------------------------------------- casos de uso


async def test_respaldo_diario_se_sube_y_no_se_duplica_en_reintentos():
    repo, drive = RepoFake(), DriveFake()
    uc = _usecase(repo, drive)

    primero = await uc.ejecutar()
    assert primero.respaldo.estado == "COMPLETADO" and not primero.omitido
    assert primero.respaldo.drive_file_id == "id-1"
    assert drive.subidos == [("tienda_sistema_20261129_030000.sql", "respaldos/2026/11")]

    reintento = await uc.ejecutar()
    assert reintento.omitido and len(drive.subidos) == 1


async def test_boton_manual_siempre_genera_uno_nuevo():
    repo, drive = RepoFake(), DriveFake()
    uc = _usecase(repo, drive)
    await uc.ejecutar()

    manual = await uc.ejecutar(forzar=True, usuario_id=7)
    assert not manual.omitido and manual.respaldo.usuario_id == 7
    assert len(drive.subidos) == 2


async def test_fallo_queda_registrado_y_avisa():
    repo, aviso = RepoFake(), AvisoFake()
    resultado = await _usecase(repo, aviso=aviso, falla=True).ejecutar()

    assert resultado.fallido and resultado.respaldo.estado == "FALLIDO"
    assert resultado.respaldo.expira_en - DOMINGO_3AM == timedelta(days=7)
    assert len(aviso.avisos) == 1 and "bd caída" in aviso.avisos[0][1]


async def test_limpieza_borra_drive_y_fila_y_reintenta_si_drive_falla():
    repo = RepoFake()
    await _usecase(repo).ejecutar()  # domingo: 28 días
    await _usecase(repo, falla=True).ejecutar(forzar=True)  # fallido: 7 días

    ocho_dias = await LimpiarRespaldosUseCase(repo, DriveFake(), reloj=lambda: DOMINGO_3AM + timedelta(days=8)).ejecutar()
    assert (ocho_dias.eliminados, ocho_dias.pendientes) == (1, 0)
    assert [r.estado for r in repo.filas] == ["COMPLETADO"]

    drive_caido = DriveFake(falla_borrar=True)
    resultado = await LimpiarRespaldosUseCase(repo, drive_caido, reloj=lambda: DOMINGO_3AM + timedelta(days=30)).ejecutar()
    assert (resultado.eliminados, resultado.pendientes) == (0, 1)
    assert len(repo.filas) == 1  # la fila se queda para reintentar mañana


def test_retencion_domingo_28_dias_resto_7():
    assert calcular_expiracion(DOMINGO_3AM, TZ) - DOMINGO_3AM == timedelta(days=28)
    lunes = DOMINGO_3AM + timedelta(days=1)
    assert calcular_expiracion(lunes, TZ) - lunes == timedelta(days=7)
    assert calcular_expiracion(DOMINGO_3AM, TZ, completado=False) - DOMINGO_3AM == timedelta(days=7)


def test_inicio_del_dia_usa_la_hora_del_negocio():
    # 01:00 UTC del 30/11 todavía es 29/11 en Lima.
    assert inicio_del_dia(datetime(2026, 11, 30, 1, 0, tzinfo=timezone.utc), TZ) == datetime(
        2026, 11, 29, 5, 0, tzinfo=timezone.utc
    )


# --------------------------------------------------------------------------- formato del .sql


@pytest.mark.parametrize(
    "valor, esperado",
    [
        (None, "NULL"),
        (True, "TRUE"),
        (5, "5"),
        (Decimal("12.50"), "12.50"),
        (1.5, "1.5"),
        (float("nan"), "'nan'"),
        ("O'Brien", "'O''Brien'"),
        ("línea 1\nlínea 2", "E'línea 1\\nlínea 2'"),
        ("C:\\ruta", "E'C:\\\\ruta'"),
        ("a\r\nb 'x'", "E'a\\r\\nb ''x'''"),
        (date(2026, 11, 29), "'2026-11-29'"),
        (time(3, 0), "'03:00:00'"),
        (b"\x00\xff", "'\\x00ff'"),
    ],
)
def test_escapar_valor(valor, esperado):
    assert escapar_valor(valor) == esperado
    assert "\n" not in escapar_valor(valor)


def test_dividir_sentencias_respeta_comillas_y_comentarios():
    sql = (
        "-- comentario; con punto y coma\n"
        "INSERT INTO \"t\" (\"a\") VALUES ('x; y');\n"
        "INSERT INTO \"t\" (\"a\") VALUES (E'it\\'s\\n-- no es comentario');\n"
        "INSERT INTO \"t\" (\"a\") VALUES ('vieja\n-- línea partida\nfin');\n"
        "SELECT setval('public.t_id_seq', 3);"
    )
    assert dividir_sentencias(sql) == [
        "INSERT INTO \"t\" (\"a\") VALUES ('x; y')",
        "INSERT INTO \"t\" (\"a\") VALUES (E'it\\'s\\n-- no es comentario')",
        "INSERT INTO \"t\" (\"a\") VALUES ('vieja\n-- línea partida\nfin')",
        "SELECT setval('public.t_id_seq', 3)",
    ]


def test_ordenar_por_dependencias_pone_padres_primero():
    tablas = {"ventas", "usuarios", "comprobantes_electronicos", "series_comprobante", "detalles_venta"}
    fks = [
        ("ventas", "usuarios"),
        ("detalles_venta", "ventas"),
        ("comprobantes_electronicos", "ventas"),
        ("comprobantes_electronicos", "series_comprobante"),
        ("usuarios", "usuarios"),  # autorreferencia: se ignora
    ]
    orden = ordenar_por_dependencias(tablas, fks)
    for hijo, padre in fks:
        if hijo != padre:
            assert orden.index(padre) < orden.index(hijo)


def test_parsear_database_url_decodifica_la_contrasena():
    p = parsear_database_url(
        "postgresql+asyncpg://postgres.ref:p%40ss%3Aw0rd@aws-0.pooler.supabase.com:6543/postgres?sslmode=require"
    )
    assert p == {
        "host": "aws-0.pooler.supabase.com",
        "port": 6543,
        "user": "postgres.ref",
        "password": "p@ss:w0rd",
        "dbname": "postgres",
    }


class ConnFake:
    """asyncpg simulado: usuarios (con FK a sí misma) y notificaciones multilínea."""

    TABLAS = {
        "usuarios": (["id", "nombre", "deleted_by"], [
            {"id": 1, "nombre": "Ana", "deleted_by": 2},
            {"id": 2, "nombre": "Luis", "deleted_by": None},
        ]),
        "notificaciones": (["id", "usuario_id", "mensaje"], [
            {"id": 1, "usuario_id": 1, "mensaje": "Stock bajo\n-- quedan 2; pedir 'ya'"},
        ]),
    }

    async def fetch(self, consulta, *args):
        if "pg_tables" in consulta:
            return [{"tablename": t} for t in [*self.TABLAS, "sesiones", "respaldos"]]
        if "pg_constraint" in consulta:
            return [
                {"hijo": "notificaciones", "padre": "usuarios", "columna": "usuario_id"},
                {"hijo": "usuarios", "padre": "usuarios", "columna": "deleted_by"},
            ]
        if "information_schema" in consulta:
            return [{"column_name": c} for c in self.TABLAS[args[0]][0]]
        tabla = consulta.split('"')[1]
        return self.TABLAS[tabla][1]

    async def fetchval(self, consulta, *args):
        if "pg_get_serial_sequence" in consulta:
            return f"public.{args[0].split(chr(34))[1]}_id_seq"
        return 2


async def test_volcado_una_sentencia_por_linea_y_restore_la_lee_entera():
    sql = await volcar(ConnFake())
    lineas = [l for l in sql.splitlines() if l and not l.startswith("--")]
    assert all(l.endswith(";") for l in lineas), "cada sentencia debe ocupar una sola línea"
    assert not any('"sesiones"' in l or '"respaldos"' in l for l in lineas)

    sentencias = sentencias_a_ejecutar(sql)
    assert sentencias == [
        'INSERT INTO "usuarios" ("id", "nombre") VALUES (1, \'Ana\')',
        'INSERT INTO "usuarios" ("id", "nombre") VALUES (2, \'Luis\')',
        'UPDATE "usuarios" SET "deleted_by" = 2 WHERE "id" = 1',
        'INSERT INTO "notificaciones" ("id", "usuario_id", "mensaje") '
        "VALUES (1, 1, E'Stock bajo\\n-- quedan 2; pedir ''ya''')",
        "SELECT setval('public.usuarios_id_seq', 2)",
        "SELECT setval('public.notificaciones_id_seq', 2)",
    ]


def test_restore_salta_tablas_preservadas_de_respaldos_viejos():
    viejo = (
        'DELETE FROM "ventas";\n'
        'INSERT INTO "oauth_tokens" ("id") VALUES (1);\n'
        'INSERT INTO "respaldos" ("id") VALUES (9);\n'
        "SELECT setval('public.respaldos_id_seq', 9);\n"
        "SELECT setval('public.ventas_id_seq', 0);\n"
        'INSERT INTO "ventas" ("id") VALUES (1);\n'
    )
    assert sentencias_a_ejecutar(viejo) == ['INSERT INTO "ventas" ("id") VALUES (1)']

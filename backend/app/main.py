# Entry point de FastAPI: crea la app, registra middlewares/manejadores de error
# y monta los routers de cada módulo.
import asyncio
import logging
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse

if sys.platform == "win32":
    # El ProactorEventLoop (default en Windows) rompe asyncpg sobre SSL: una
    # conexión caída lanza AttributeError en vez de un error de desconexión y
    # el pool no puede recuperarla. El SelectorEventLoop las cierra limpio.
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from app.modules.modulo_a_seguridad.infrastructure.http.auth_router import router as auth_router
from app.modules.modulo_a_seguridad.infrastructure.http.bitacora_router import (
    router as bitacora_router,
)
from app.modules.modulo_a_seguridad.infrastructure.http.configuracion_router import (
    router as configuracion_router,
)
from app.modules.modulo_a_seguridad.infrastructure.http.roles_router import router as roles_router
from app.modules.modulo_a_seguridad.infrastructure.http.usuarios_router import (
    router as usuarios_router,
)
from app.modules.modulo_b_inventario.infrastructure.http.categorias_router import (
    router as categorias_router,
)
from app.modules.modulo_b_inventario.infrastructure.http.ingresos_router import (
    router as ingresos_router,
)
from app.modules.modulo_b_inventario.infrastructure.http.inventario_movimientos_router import (
    router as inventario_movimientos_router,
)
from app.modules.modulo_b_inventario.infrastructure.http.productos_router import (
    router as productos_router,
)
from app.modules.modulo_b_inventario.infrastructure.http.proveedores_router import (
    router as proveedores_router,
)
from app.modules.modulo_b_inventario.infrastructure.http.storage_router import (
    router as storage_router,
)
from app.modules.modulo_c_ventas.application.cierre_automatico_usecase import (
    CierreAutomaticoUseCase,
)
from app.modules.modulo_c_ventas.infrastructure.adapters.database.sqlalchemy_caja_repository import (
    SqlAlchemyCajaRepository,
)
from app.modules.modulo_c_ventas.infrastructure.adapters.database.esquema_fiados import (
    asegurar_esquema_fiados,
)
from app.modules.modulo_c_ventas.infrastructure.http.caja_router import router as caja_router
from app.modules.modulo_c_ventas.infrastructure.http.fiados_router import router as fiados_router
from app.modules.modulo_c_ventas.infrastructure.http.metodos_pago_router import (
    router as metodos_pago_router,
)
from app.modules.modulo_c_ventas.infrastructure.http.ventas_router import router as ventas_router
from app.shared.database.salud import chequeo_base_datos
from app.shared.database.session import SessionLocal, engine
from app.shared.http.error_handlers import registrar_error_handlers
from app.shared.http.middlewares import registrar_middlewares

logger = logging.getLogger(__name__)

# Nota: el respaldo diario de la BD, la limpieza de respaldos vencidos y la
# purga de notificaciones antiguas YA NO corren en un bucle dentro del proceso.
# Cloud Run apaga el servidor sin tráfico y le quita la CPU fuera de las
# peticiones, así que el bucle casi nunca llegaba a las 3 AM. Ahora las dispara
# Cloud Scheduler llamando a `POST /tareas/diaria` (ver
# modulo_d_documentos/infrastructure/http/tareas_router.py y backend/DEPLOY.md §7).

# Nota: la tarea periódica de reintento de subidas a Drive
# (`modulo_d_documentos/infrastructure/tasks/reintentar_subidas.py`) NO se
# lanza en el arranque. Su definición se había perdido en la resolución de
# conflictos de `1f2f8ec` mientras `lifespan()` seguía llamándola, y el
# servidor no arrancaba (`NameError: _ejecutar_tarea_reintentar`). Se decidió
# dejarla apagada porque, tal como está, re-sube TODAS las ventas de los
# últimos 7 días cada 5 minutos (no lleva registro de lo ya subido) y duplica
# archivos en Drive. Las notas se siguen subiendo al registrar cada venta.


async def _ejecutar_cierre_automatico_background() -> None:
    """Cierre automático de caja como tarea en segundo plano.

    Se lanza como background task (create_task) durante el startup para no
    bloquear el arranque del servidor si la base de datos está lenta o el
    pool del Supabase Pooler tiene una conexión muerta al momento del
    arranque. Cualquier error se loguea y la app sigue funcionando con
    normalidad.
    """
    try:
        async with SessionLocal() as db:
            try:
                usecase = CierreAutomaticoUseCase(SqlAlchemyCajaRepository(db))
                await usecase.ejecutar()
                await db.commit()
            except Exception as exc:
                await db.rollback()
                logger.error(
                    "Cierre automático de caja falló (no afecta el funcionamiento del servidor): %s",
                    exc,
                    exc_info=True,
                )
    except Exception as exc:
        # Defensivo: si hasta el context manager falla, logueamos igual para
        # no perder visibilidad, pero sin propagar la excepción.
        logger.error(
            "Cierre automático de caja no se pudo inicializar: %s",
            exc,
            exc_info=True,
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Tablas de fiados (idempotente; solo crea lo que falta). Si falla, el resto
    # del sistema arranca igual: ver esquema_fiados.py.
    await asegurar_esquema_fiados(engine)

    # Cierre automático de caja DESACTIVADO temporalmente. El servidor corre en
    # UTC (Cloud Run), así que su "medianoche" cae ~19:00-20:00 hora Perú
    # (UTC-5) y estaba cerrando el turno del cajero a las 8pm, en plena jornada.
    # Se apaga hasta corregir la zona horaria en `CierreAutomaticoUseCase`. El
    # use case y `_ejecutar_cierre_automatico_background()` quedan intactos para
    # reactivarlo cuando corresponda. NO afecta al cierre/cuadre manual (/caja/cerrar).
    # task_cierre = asyncio.create_task(_ejecutar_cierre_automatico_background())

    try:
        yield
    finally:
        # task_cierre.cancel()
        pass


app = FastAPI(title="Tienda Sistema API", docs_url="/docs", lifespan=lifespan)

registrar_middlewares(app)
registrar_error_handlers(app)

app.include_router(auth_router)
app.include_router(usuarios_router)
app.include_router(roles_router)
app.include_router(bitacora_router)
app.include_router(configuracion_router)

app.include_router(productos_router)
app.include_router(categorias_router)
app.include_router(ingresos_router)
app.include_router(proveedores_router)
app.include_router(inventario_movimientos_router)
app.include_router(storage_router)

app.include_router(caja_router)
app.include_router(ventas_router)
app.include_router(metodos_pago_router)
app.include_router(fiados_router)

# --- Módulo D (Fabrizio): Documentos ---
from app.modules.modulo_d_documentos.infrastructure.http.notas_venta_router import router as notas_venta_router
from app.modules.modulo_d_documentos.infrastructure.http.reportes_router import router as reportes_router
from app.modules.modulo_d_documentos.infrastructure.http.notificaciones_router import router as notificaciones_router
from app.modules.modulo_d_documentos.infrastructure.http.respaldos_router import router as respaldos_router
from app.modules.modulo_d_documentos.infrastructure.http.drive_router import router as drive_router
from app.modules.modulo_d_documentos.infrastructure.http.tareas_router import router as tareas_router

app.include_router(notas_venta_router)
app.include_router(reportes_router)
app.include_router(notificaciones_router)
app.include_router(respaldos_router)
app.include_router(drive_router)
app.include_router(tareas_router)


@app.get("/health", tags=["Infra"])
async def health():
    return {"status": "ok"}


# Aparte de /health a propósito: el frontend usa /health cada 15 s para saber si
# hay servidor. Este lo consume la liveness probe de Cloud Run (DEPLOY.md §8).
@app.get("/health/db", tags=["Infra"])
async def health_db():
    if await chequeo_base_datos.alcanzable():
        return {"status": "ok"}
    return JSONResponse(status_code=503, content={"status": "sin conexión a la base de datos"})

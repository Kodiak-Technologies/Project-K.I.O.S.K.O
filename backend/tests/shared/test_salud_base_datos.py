"""Chequeo de la base (`/health/db`) y tope de espera al conectar.

Sin BD ni red externa: dobles en memoria y un servidor local que no contesta.
"""

import asyncio
import time

import asyncpg
import httpx
import pytest

from app import main
from app.shared.database.asyncpg_directo import TIMEOUT_CONEXION_SEGUNDOS, conectar
from app.shared.database.salud import VIGENCIA_SEGUNDOS, ChequeoBaseDatos


class Consulta:
    def __init__(self, error=None, demora=0):
        self.error, self.demora, self.llamadas = error, demora, 0

    async def __call__(self):
        self.llamadas += 1
        await asyncio.sleep(self.demora)
        if self.error:
            raise self.error


async def test_base_que_responde_es_alcanzable():
    assert await ChequeoBaseDatos(Consulta()).alcanzable() is True


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError(),
        ConnectionRefusedError(),
        OSError("sin red"),
        asyncpg.ConnectionDoesNotExistError("cortada"),
    ],
)
async def test_sin_red_no_es_alcanzable(error):
    assert await ChequeoBaseDatos(Consulta(error)).alcanzable() is False


@pytest.mark.parametrize(
    "error",
    [asyncpg.TooManyConnectionsError("lleno"), asyncpg.InvalidPasswordError("clave")],
)
async def test_error_contestado_por_la_base_no_pide_reinicio(error):
    assert await ChequeoBaseDatos(Consulta(error)).alcanzable() is True


async def test_base_colgada_vence_en_el_limite():
    assert await ChequeoBaseDatos(Consulta(demora=30), limite=0.05).alcanzable() is False


async def test_rafaga_hace_una_sola_consulta_y_luego_se_renueva():
    ahora = [100.0]
    consulta = Consulta(demora=0.01)
    chequeo = ChequeoBaseDatos(consulta, reloj=lambda: ahora[0])

    assert await asyncio.gather(*(chequeo.alcanzable() for _ in range(20))) == [True] * 20
    assert consulta.llamadas == 1

    consulta.error = OSError("se cayó")
    ahora[0] += VIGENCIA_SEGUNDOS
    assert await chequeo.alcanzable() is False
    consulta.error = None
    ahora[0] += VIGENCIA_SEGUNDOS
    assert await chequeo.alcanzable() is True


@pytest.mark.parametrize(("error", "codigo"), [(None, 200), (OSError("sin red"), 503)])
async def test_endpoint(monkeypatch, error, codigo):
    monkeypatch.setattr(main, "chequeo_base_datos", ChequeoBaseDatos(Consulta(error)))
    transporte = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transporte, base_url="http://test") as cliente:
        assert (await cliente.get("/health/db")).status_code == codigo
        # /health no depende de la base: el frontend lo usa para el modo local.
        assert (await cliente.get("/health")).status_code == 200


async def test_conectar_no_espera_mas_que_el_tope():
    async def mudo(_lector, escritor):
        try:
            await asyncio.sleep(60)
        finally:
            escritor.close()

    servidor = await asyncio.start_server(mudo, "127.0.0.1", 0)
    puerto = servidor.sockets[0].getsockname()[1]
    inicio = time.monotonic()
    try:
        with pytest.raises(TimeoutError):
            await conectar(host="127.0.0.1", port=puerto, user="x", database="x", timeout=0.2)
    finally:
        servidor.close()
    assert time.monotonic() - inicio < 5


async def test_tope_por_defecto_en_conectar_y_en_el_engine(monkeypatch):
    recibido = {}

    async def falso(*_args, **kwargs):
        recibido.update(kwargs)

    monkeypatch.setattr(asyncpg, "connect", falso)
    await conectar(host="x")
    assert recibido["timeout"] == TIMEOUT_CONEXION_SEGUNDOS == 10

    from app.shared.database import session

    recibido.clear()
    monkeypatch.setattr(asyncpg, "connect", falso)
    with pytest.raises(Exception):  # el doble no devuelve una conexión real
        async with session.engine.connect():
            pass
    assert recibido["timeout"] == TIMEOUT_CONEXION_SEGUNDOS


class ConexionColgada:
    """Conexión cuyo ping solo termina cuando alguien corta el socket."""

    def __init__(self, contesta):
        self.driver_connection = self
        self.cortada = False
        self._fin = asyncio.Event()
        if contesta:
            self._fin.set()

    def terminate(self):
        self.cortada = True
        self._fin.set()


@pytest.mark.parametrize("contesta", [True, False])
async def test_ping_del_pool_corta_solo_la_conexion_colgada(contesta):
    from sqlalchemy.util import await_only, greenlet_spawn

    from app.shared.database.session import acotar_ping

    class Dialecto:
        def do_ping(self, conexion):
            await_only(conexion._fin.wait())
            return not conexion.cortada

    dialecto, conexion = Dialecto(), ConexionColgada(contesta)
    acotar_ping(dialecto, limite=0.05)
    assert await asyncio.wait_for(greenlet_spawn(dialecto.do_ping, conexion), 5) is contesta
    await asyncio.sleep(0.1)  # el corte programado no debe quedar vivo
    assert conexion.cortada is not contesta

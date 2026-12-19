// Modo de contingencia del POS (HU-C10, RF-26): si se cae el internet, las
// ventas se guardan en el navegador (localStorage) y se sincronizan solas al
// volver la conexión. Ninguna venta se pierde:
//  - cada venta local lleva un client_uuid ÚNICO → reintentar nunca duplica
//  - el catálogo COMPLETO y el turno se cachean para seguir vendiendo sin backend
//  - si el servidor rechaza una venta al sincronizar (ej. otro cajero agotó el
//    stock), queda marcada con su error para revisarla, nunca se descarta sola.
import { productosHttpAdapter } from "../../modulo-b-inventario/services/productos.http-adapter";
import type { Producto } from "../../modulo-b-inventario/types";
import { ventasHttpAdapter } from "./ventas.http-adapter";
import type { ItemVenta, NuevaVenta, TurnoCaja, Venta, VentaPendiente } from "../types";

const CLAVE_PENDIENTES = "kiosko_ventas_pendientes";
const CLAVE_PRODUCTOS = "kiosko_productos_cache";
/** Cuándo se bajó por última vez el catálogo completo (ISO). */
const CLAVE_PRODUCTOS_FECHA = "kiosko_productos_cache_fecha";
const CLAVE_TURNO = "kiosko_turno_cache";
const CLAVE_CARRITO = "kiosko_carrito_cache";
/** Tope del backend para `page_size` en /productos. */
const TAMANO_PAGINA_CATALOGO = 100;

function leer<T>(clave: string, porDefecto: T): T {
  try {
    const crudo = localStorage.getItem(clave);
    return crudo ? (JSON.parse(crudo) as T) : porDefecto;
  } catch {
    return porDefecto;
  }
}

// ---------- Cola de ventas pendientes ----------
export const colaOffline = {
  listar(): VentaPendiente[] {
    return leer<VentaPendiente[]>(CLAVE_PENDIENTES, []);
  },

  guardar(venta: NuevaVenta, extras: Omit<VentaPendiente, "uuid" | "venta" | "vendida_en">): VentaPendiente {
    const pendiente: VentaPendiente = {
      uuid: crypto.randomUUID(),
      vendida_en: new Date().toISOString(),
      venta,
      ...extras,
    };
    const cola = colaOffline.listar();
    cola.push(pendiente);
    localStorage.setItem(CLAVE_PENDIENTES, JSON.stringify(cola));
    return pendiente;
  },

  descartar(uuid: string) {
    const cola = colaOffline.listar().filter((p) => p.uuid !== uuid);
    localStorage.setItem(CLAVE_PENDIENTES, JSON.stringify(cola));
  },

  /** Envía las pendientes una por una. Devuelve cuántas entraron y los errores. */
  async sincronizar(): Promise<{ sincronizadas: Venta[]; conError: VentaPendiente[] }> {
    const sincronizadas: Venta[] = [];
    const conError: VentaPendiente[] = [];
    for (const pendiente of colaOffline.listar()) {
      try {
        const venta = await ventasHttpAdapter.registrar({
          ...pendiente.venta,
          client_uuid: pendiente.uuid,
          registrada_offline: true,
          vendida_en: pendiente.vendida_en,
        });
        sincronizadas.push(venta);
        colaOffline.descartar(pendiente.uuid);
      } catch (e: unknown) {
        const respuesta = (e as { response?: { status?: number; data?: { detail?: string } } }).response;
        if (respuesta?.status && respuesta.status >= 400 && respuesta.status < 500) {
          // El backend la rechazó (sin stock, sin turno...): se conserva marcada
          // con el motivo para que el cajero decida, NUNCA se pierde en silencio.
          pendiente.error = respuesta.data?.detail ?? "No se pudo registrar esta venta.";
          const cola = colaOffline.listar().map((p) => (p.uuid === pendiente.uuid ? pendiente : p));
          localStorage.setItem(CLAVE_PENDIENTES, JSON.stringify(cola));
          conError.push(pendiente);
        } else {
          break; // seguimos sin conexión: se reintenta en la próxima
        }
      }
    }
    return { sincronizadas, conError };
  },
};

// ---------- Cachés para operar sin backend ----------
/** Solo lo que el POS necesita para buscar y vender: el caché ocupa menos. */
function aligerar(p: Producto): Producto {
  return {
    id: p.id,
    codigo: p.codigo,
    nombre: p.nombre,
    categoria_id: p.categoria_id,
    categoria_nombre: p.categoria_nombre,
    precio: p.precio,
    precio_venta: p.precio_venta,
    precio_compra_actual: 0,
    stock: p.stock,
    stock_minimo: p.stock_minimo,
    activo: p.activo,
    es_codigo_interno: p.es_codigo_interno,
    creado_por_nombre: null,
    actualizado_por_nombre: null,
    created_at: null,
    updated_at: null,
  };
}

export const cacheOffline = {
  guardarProductos(productos: Producto[]) {
    try {
      localStorage.setItem(CLAVE_PRODUCTOS, JSON.stringify(productos.map(aligerar)));
    } catch {
      // Almacenamiento lleno o bloqueado: el POS sigue funcionando en memoria.
    }
  },
  productos(): Producto[] {
    return leer<Producto[]>(CLAVE_PRODUCTOS, []);
  },
  /**
   * Baja TODO el catálogo activo (todas las páginas) y lo guarda en el equipo.
   *
   * Antes solo quedaba en caché la página a la vista (20 productos, y filtrada
   * por la última búsqueda): sin internet, buscar cualquier otro producto no
   * encontraba nada aunque existiera.
   */
  async refrescarCatalogo(): Promise<Producto[]> {
    const primera = await productosHttpAdapter.listar({ page: 1, page_size: TAMANO_PAGINA_CATALOGO, activo: true });
    const restantes = await Promise.all(
      Array.from({ length: Math.max(0, primera.total_pages - 1) }, (_, i) =>
        productosHttpAdapter.listar({ page: i + 2, page_size: TAMANO_PAGINA_CATALOGO, activo: true })
      )
    );
    cacheOffline.guardarProductos([primera, ...restantes].flatMap((r) => r.items));
    try {
      localStorage.setItem(CLAVE_PRODUCTOS_FECHA, new Date().toISOString());
    } catch {
      // Sin almacenamiento: solo se pierde la fecha de la copia.
    }
    return cacheOffline.productos();
  },
  /** Fecha de la última descarga completa del catálogo, o null si nunca se bajó. */
  fechaCatalogo(): Date | null {
    const iso = localStorage.getItem(CLAVE_PRODUCTOS_FECHA);
    return iso ? new Date(iso) : null;
  },
  /** Descuenta stock del caché local para no sobrevender mientras no hay internet. */
  descontarStock(items: { producto_id: number; cantidad: number }[]) {
    const productos = cacheOffline.productos().map((p) => {
      const item = items.find((i) => i.producto_id === p.id);
      return item ? { ...p, stock: Math.max(0, p.stock - item.cantidad) } : p;
    });
    cacheOffline.guardarProductos(productos);
    return productos;
  },
  guardarTurno(turno: TurnoCaja | null) {
    localStorage.setItem(CLAVE_TURNO, JSON.stringify(turno));
  },
  turno(): TurnoCaja | null {
    return leer<TurnoCaja | null>(CLAVE_TURNO, null);
  },
  guardarCarrito(items: ItemVenta[]) {
    localStorage.setItem(CLAVE_CARRITO, JSON.stringify(items));
  },
  carrito(): ItemVenta[] {
    return leer<ItemVenta[]>(CLAVE_CARRITO, []);
  },
  limpiarCarrito() {
    localStorage.removeItem(CLAVE_CARRITO);
  },
};


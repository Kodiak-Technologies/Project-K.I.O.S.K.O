// Botón "Catálogo PDF": descarga la lista de productos activos con sus precios
// para consultarla cuando se corta la luz o el internet en la tienda.
//
// Con conexión baja el catálogo completo del backend (y de paso actualiza la
// copia del POS offline). Sin conexión usa esa copia guardada en el equipo, y
// el PDF lo avisa en la portada.
//
// Va en DOS pasos a propósito: el botón prepara el PDF y después se toca
// "Descargar PDF", que es un enlace real. Antes se descargaba solo al terminar
// de preparar, pero como en el medio se espera al backend, el navegador del
// celular ya no lo consideraba un toque de la usuaria y bloqueaba la descarga
// en silencio (se veía el botón pero no bajaba nada).
import { useEffect, useState } from "react";
import { FileDown, Share2 } from "lucide-react";
import { Button, Modal } from "../../../shared/components/ui";
import { generarCatalogoPdf } from "../../modulo-b-inventario/lib/catalogo-pdf";
import { cacheOffline } from "../services/ventas-offline";

interface Props {
  className?: string;
  compacto?: boolean;
  /** Recibe el motivo si no se pudo generar (y null al reintentar, para limpiar el aviso). */
  onError?: (mensaje: string | null) => void;
}

interface PdfListo {
  url: string;
  archivo: File;
  productos: number;
  desdeCopiaLocal: boolean;
}

/** Compartir archivos (Archivos, WhatsApp, Drive…): sobre todo celulares. */
function puedeCompartir(archivo: File): boolean {
  return typeof navigator.canShare === "function" && navigator.canShare({ files: [archivo] });
}

export function BotonCatalogoPdf({ className = "", compacto = false, onError }: Props) {
  const [generando, setGenerando] = useState(false);
  const [listo, setListo] = useState<PdfListo | null>(null);

  // Libera el PDF en memoria al cerrar el aviso o al salir de la página.
  useEffect(() => {
    if (!listo) return;
    return () => URL.revokeObjectURL(listo.url);
  }, [listo]);

  async function preparar() {
    setGenerando(true);
    onError?.(null);
    try {
      let productos;
      let fecha = new Date();
      let desdeCopiaLocal = false;
      try {
        productos = await cacheOffline.refrescarCatalogo();
      } catch {
        productos = cacheOffline.productos();
        fecha = cacheOffline.fechaCatalogo() ?? fecha;
        desdeCopiaLocal = true;
      }
      if (productos.length === 0) {
        onError?.(
          desdeCopiaLocal
            ? "Sin conexión y sin una copia del catálogo en este equipo. Descárgalo cuando vuelva el internet."
            : "No hay productos activos en el catálogo."
        );
        return;
      }
      const { archivo, nombre } = generarCatalogoPdf(productos, { fecha, desdeCopiaLocal });
      const pdf = new File([archivo], nombre, { type: "application/pdf" });
      setListo({ url: URL.createObjectURL(pdf), archivo: pdf, productos: productos.length, desdeCopiaLocal });
    } catch {
      onError?.("No se pudo generar el PDF del catálogo.");
    } finally {
      setGenerando(false);
    }
  }

  async function compartir() {
    if (!listo) return;
    try {
      await navigator.share({ files: [listo.archivo], title: "Catálogo de precios" });
    } catch {
      // Cancelado por la usuaria: no es un error.
    }
  }

  return (
    <>
      <Button
        variante="secundario"
        compacto={compacto}
        onClick={() => void preparar()}
        cargando={generando}
        icono={<FileDown className="h-4 w-4" aria-hidden />}
        className={className}
        title="Descarga la lista de productos y precios para consultarla sin luz o sin internet"
      >
        Catálogo PDF
      </Button>

      <Modal
        abierto={listo !== null}
        titulo="Catálogo listo"
        alCerrar={() => setListo(null)}
        pie={
          <Button variante="secundario" onClick={() => setListo(null)}>
            Cerrar
          </Button>
        }
      >
        {listo && (
          <div className="space-y-4">
            <p className="text-sm text-zinc-600">
              {listo.productos} productos con sus precios. Guárdalo en el celular o la computadora para
              consultarlo si se corta la luz o el internet.
            </p>
            {listo.desdeCopiaLocal && (
              <p className="text-sm text-peligro">
                Sin conexión: se armó con la última copia guardada en este equipo.
              </p>
            )}
            <div className="flex flex-col gap-2 sm:flex-row">
              {/* Enlace real (no un botón con JS): la descarga sale del toque de
                  la usuaria y el navegador no la bloquea. */}
              <a
                href={listo.url}
                download={listo.archivo.name}
                className="inline-flex min-h-tactil items-center justify-center gap-2 rounded-lg bg-marca px-4 py-2 text-sm font-medium text-white hover:opacity-85"
              >
                <FileDown className="h-4 w-4" aria-hidden /> Descargar PDF
              </a>
              {puedeCompartir(listo.archivo) && (
                <Button variante="secundario" onClick={() => void compartir()} icono={<Share2 className="h-4 w-4" aria-hidden />}>
                  Compartir / Guardar en el celular
                </Button>
              )}
            </div>
          </div>
        )}
      </Modal>
    </>
  );
}

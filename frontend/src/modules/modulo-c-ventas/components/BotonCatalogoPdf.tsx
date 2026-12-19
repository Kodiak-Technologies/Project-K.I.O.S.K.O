// Botón "Catálogo PDF": descarga la lista de productos activos con sus precios
// para consultarla cuando se corta la luz o el internet en la tienda.
//
// Con conexión baja el catálogo completo del backend (y de paso actualiza la
// copia del POS offline). Sin conexión usa esa copia guardada en el equipo, y
// el PDF lo avisa en la portada.
import { useState } from "react";
import { FileDown } from "lucide-react";
import { Button } from "../../../shared/components/ui";
import { descargarCatalogoPdf } from "../../modulo-b-inventario/lib/catalogo-pdf";
import { cacheOffline } from "../services/ventas-offline";

interface Props {
  className?: string;
  compacto?: boolean;
  /** Recibe el motivo si no se pudo generar (y null al reintentar, para limpiar el aviso). */
  onError?: (mensaje: string | null) => void;
}

export function BotonCatalogoPdf({ className = "", compacto = false, onError }: Props) {
  const [generando, setGenerando] = useState(false);

  async function descargar() {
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
      descargarCatalogoPdf(productos, { fecha, desdeCopiaLocal });
    } catch {
      onError?.("No se pudo generar el PDF del catálogo.");
    } finally {
      setGenerando(false);
    }
  }

  return (
    <Button
      variante="secundario"
      compacto={compacto}
      onClick={() => void descargar()}
      cargando={generando}
      icono={<FileDown className="h-4 w-4" aria-hidden />}
      className={className}
      title="Descarga la lista de productos y precios para consultarla sin luz o sin internet"
    >
      Catálogo PDF
    </Button>
  );
}

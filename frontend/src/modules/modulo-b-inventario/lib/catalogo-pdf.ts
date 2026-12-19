// Catálogo de precios en PDF, para tenerlo a mano cuando no hay luz ni internet
// en la tienda: la lista de productos activos del momento con su precio.
//
// Se arma en el navegador (no en el backend) a propósito: sin conexión se puede
// generar igual a partir del catálogo que el POS ya guarda en el equipo.
//
// Navegación por hipervínculos:
//   · Índice al inicio: cada categoría (y su número de página) lleva a su sección.
//   · Cada página tiene "Volver al índice" arriba a la derecha.
//   · Marcadores del PDF (panel lateral del visor) con todas las categorías.
import { jsPDF } from "jspdf";
import { autoTable } from "jspdf-autotable";
import type { Producto } from "../types";

export interface OpcionesCatalogoPdf {
  /** Momento al que corresponden los precios. */
  fecha: Date;
  /** true si los datos salen de la copia guardada en el equipo (sin conexión). */
  desdeCopiaLocal: boolean;
}

const SIN_CATEGORIA = "Sin categoría";
const MARGEN = 40;
const ALTO_CABECERA = 50; // franja superior de las páginas de productos
const ALTO_PIE = 30;
const ALTO_FILA_INDICE = 20;
const GRIS_TEXTO: [number, number, number] = [82, 82, 91];
const GRIS_LINEA: [number, number, number] = [212, 212, 216];
const AZUL_ENLACE: [number, number, number] = [29, 78, 216];
const ROJO: [number, number, number] = [185, 28, 28];

interface Seccion {
  categoria: string;
  productos: Producto[];
  pagina: number;
}

const soles = (n: number) => `S/ ${n.toFixed(2)}`;
const cantidad = (n: number) => (Number.isInteger(n) ? String(n) : n.toFixed(2));
const dosDigitos = (n: number) => String(n).padStart(2, "0");

function fechaLegible(f: Date): string {
  return `${dosDigitos(f.getDate())}/${dosDigitos(f.getMonth() + 1)}/${f.getFullYear()} ${dosDigitos(f.getHours())}:${dosDigitos(f.getMinutes())}`;
}

function nombreArchivo(f: Date): string {
  return `catalogo-precios-${f.getFullYear()}-${dosDigitos(f.getMonth() + 1)}-${dosDigitos(f.getDate())}-${dosDigitos(f.getHours())}${dosDigitos(f.getMinutes())}.pdf`;
}

/** Agrupa por categoría (A-Z, "Sin categoría" al final) y ordena productos por nombre. */
function agrupar(productos: Producto[]): Omit<Seccion, "pagina">[] {
  const grupos = new Map<string, Producto[]>();
  for (const p of productos) {
    const clave = p.categoria_nombre?.trim() || SIN_CATEGORIA;
    grupos.set(clave, [...(grupos.get(clave) ?? []), p]);
  }
  const comparar = (a: string, b: string) => a.localeCompare(b, "es", { sensitivity: "base", numeric: true });
  return [...grupos.entries()]
    .sort(([a], [b]) => (a === SIN_CATEGORIA ? 1 : b === SIN_CATEGORIA ? -1 : comparar(a, b)))
    .map(([categoria, lista]) => ({
      categoria,
      productos: [...lista].sort((a, b) => comparar(a.nombre, b.nombre)),
    }));
}

function finalDeTabla(doc: jsPDF): number {
  return (doc as unknown as { lastAutoTable: { finalY: number } }).lastAutoTable.finalY;
}

export interface CatalogoPdf {
  archivo: Blob;
  nombre: string;
}

/**
 * Arma el PDF y lo devuelve; NO lo descarga. La descarga la tiene que disparar
 * un toque de la usuaria sobre un enlace real (ver BotonCatalogoPdf): como antes
 * hay que esperar al backend, el navegador del celular ya no lo toma como un
 * gesto suyo y bloquea la descarga automática (o la ventana emergente que usa
 * jsPDF como plan B en Safari/iOS).
 */
export function generarCatalogoPdf(productos: Producto[], { fecha, desdeCopiaLocal }: OpcionesCatalogoPdf): CatalogoPdf {
  const doc = new jsPDF({ unit: "pt", format: "a4" });
  const ancho = doc.internal.pageSize.getWidth();
  const alto = doc.internal.pageSize.getHeight();
  const grupos = agrupar(productos);
  const fechaTexto = fechaLegible(fecha);

  // 1) Se reservan las páginas del índice: sus números de página recién se
  //    conocen después de dibujar los productos.
  const inicioIndice = 170; // y de la primera fila del índice en la página 1
  const filasPrimera = Math.floor((alto - ALTO_PIE - MARGEN - inicioIndice) / ALTO_FILA_INDICE);
  const filasSiguientes = Math.floor((alto - ALTO_PIE - MARGEN - (MARGEN + 40)) / ALTO_FILA_INDICE);
  const paginasIndice =
    grupos.length <= filasPrimera ? 1 : 1 + Math.ceil((grupos.length - filasPrimera) / filasSiguientes);
  for (let i = 1; i < paginasIndice; i++) doc.addPage();

  // 2) Productos, categoría por categoría, en páginas corridas.
  const secciones: Seccion[] = [];
  doc.addPage();
  let y = MARGEN + ALTO_CABECERA;
  for (const grupo of grupos) {
    if (y > alto - ALTO_PIE - MARGEN - 90) {
      // No dejar un título de categoría huérfano al pie de la página.
      doc.addPage();
      y = MARGEN + ALTO_CABECERA;
    }
    const pagina = doc.getNumberOfPages();
    secciones.push({ ...grupo, pagina });

    doc.setFont("helvetica", "bold").setFontSize(14).setTextColor(24, 24, 27);
    doc.text(grupo.categoria, MARGEN, y);
    doc.setFont("helvetica", "normal").setFontSize(9).setTextColor(...GRIS_TEXTO);
    const etiqueta = `${grupo.productos.length} producto${grupo.productos.length === 1 ? "" : "s"}`;
    doc.text(etiqueta, ancho - MARGEN, y, { align: "right" });

    autoTable(doc, {
      startY: y + 8,
      margin: { top: MARGEN + ALTO_CABECERA + 4, bottom: ALTO_PIE + MARGEN, left: MARGEN, right: MARGEN },
      head: [["Código", "Producto", "Precio", "Stock"]],
      body: grupo.productos.map((p) => [
        p.es_codigo_interno ? `${p.codigo} (int.)` : p.codigo,
        p.nombre,
        soles(p.precio_venta ?? p.precio),
        p.stock <= 0 ? "Agotado" : cantidad(p.stock),
      ]),
      theme: "striped",
      showHead: "everyPage",
      styles: { font: "helvetica", fontSize: 9.5, cellPadding: 4, textColor: [24, 24, 27], overflow: "linebreak" },
      headStyles: { fillColor: [39, 39, 42], textColor: 255, fontStyle: "bold" },
      alternateRowStyles: { fillColor: [244, 244, 245] },
      columnStyles: {
        0: { cellWidth: 110 },
        2: { cellWidth: 70, halign: "right", fontStyle: "bold" },
        3: { cellWidth: 55, halign: "right" },
      },
      // Si la categoría sigue en otra página, se repite su nombre arriba.
      didDrawPage: (d) => {
        if (d.pageNumber === 1) return;
        doc.setFont("helvetica", "bold").setFontSize(11).setTextColor(24, 24, 27);
        doc.text(`${grupo.categoria} (continuación)`, MARGEN, MARGEN + ALTO_CABECERA - 8);
      },
      didParseCell: (d) => {
        if (d.section === "head" && (d.column.index === 2 || d.column.index === 3)) d.cell.styles.halign = "right";
        if (d.section === "body" && d.column.index === 3 && d.cell.raw === "Agotado") d.cell.styles.textColor = ROJO;
      },
    });
    y = finalDeTabla(doc) + 28;
  }
  const totalPaginas = doc.getNumberOfPages();
  const primeraDeProductos = paginasIndice + 1;

  // 3) Cabecera y pie de las páginas de productos (con el total ya conocido).
  for (let n = primeraDeProductos; n <= totalPaginas; n++) {
    doc.setPage(n);
    doc.setFont("helvetica", "bold").setFontSize(10).setTextColor(24, 24, 27);
    doc.text("Catálogo de precios", MARGEN, MARGEN);
    doc.setFont("helvetica", "normal").setFontSize(8.5).setTextColor(...GRIS_TEXTO);
    doc.text(`Precios al ${fechaTexto}`, MARGEN, MARGEN + 13);
    doc.setFont("helvetica", "bold").setFontSize(9.5).setTextColor(...AZUL_ENLACE);
    doc.text("<< Volver al índice", ancho - MARGEN, MARGEN + 4, { align: "right" });
    // El área del enlace se agrega a mano y algo más grande que el texto: más
    // fácil de acertar con el dedo.
    const anchoEnlace = doc.getTextWidth("<< Volver al índice");
    doc.link(ancho - MARGEN - anchoEnlace - 4, MARGEN - 10, anchoEnlace + 8, 20, { pageNumber: 1 });
    doc.setDrawColor(...GRIS_LINEA).setLineWidth(0.6);
    doc.line(MARGEN, MARGEN + 22, ancho - MARGEN, MARGEN + 22);
    pie(doc, n, totalPaginas, ancho, alto);
  }

  // 4) Índice en las páginas reservadas.
  doc.setPage(1);
  doc.setFont("helvetica", "bold").setFontSize(22).setTextColor(24, 24, 27);
  doc.text("Catálogo de precios", MARGEN, MARGEN + 30);
  doc.setFont("helvetica", "normal").setFontSize(10.5).setTextColor(...GRIS_TEXTO);
  doc.text(
    `Precios al ${fechaTexto}  ·  ${productos.length} productos activos  ·  ${grupos.length} categorías`,
    MARGEN,
    MARGEN + 52
  );
  let yAviso = MARGEN + 68;
  if (desdeCopiaLocal) {
    doc.setTextColor(...ROJO);
    doc.text(
      "Generado sin conexión con la última copia guardada en este equipo: puede no reflejar cambios recientes.",
      MARGEN,
      yAviso
    );
    yAviso += 16;
  }
  doc.setFontSize(9).setTextColor(...GRIS_TEXTO);
  doc.text("Toca una categoría para ir a sus productos. Cada página tiene \"Volver al índice\".", MARGEN, yAviso);

  let paginaIndice = 1;
  let yFila = inicioIndice;
  const encabezadoIndice = (yBase: number) => {
    doc.setFont("helvetica", "bold").setFontSize(9).setTextColor(...GRIS_TEXTO);
    doc.text("CATEGORÍA", MARGEN, yBase - 14);
    doc.text("PRODUCTOS", ancho - MARGEN - 90, yBase - 14, { align: "right" });
    doc.text("PÁGINA", ancho - MARGEN, yBase - 14, { align: "right" });
    doc.setDrawColor(...GRIS_LINEA).setLineWidth(0.6);
    doc.line(MARGEN, yBase - 9, ancho - MARGEN, yBase - 9);
  };
  encabezadoIndice(yFila);
  for (const s of secciones) {
    if (yFila > alto - ALTO_PIE - MARGEN) {
      paginaIndice += 1;
      doc.setPage(paginaIndice);
      doc.setFont("helvetica", "bold").setFontSize(14).setTextColor(24, 24, 27);
      doc.text("Índice (continuación)", MARGEN, MARGEN + 10);
      yFila = MARGEN + 40;
      encabezadoIndice(yFila);
    }
    const yTexto = yFila + 5;
    doc.setFont("helvetica", "normal").setFontSize(11).setTextColor(...AZUL_ENLACE);
    doc.text(s.categoria, MARGEN, yTexto);
    doc.setTextColor(...GRIS_TEXTO);
    doc.text(String(s.productos.length), ancho - MARGEN - 90, yTexto, { align: "right" });
    doc.setFont("helvetica", "bold").setTextColor(...AZUL_ENLACE);
    doc.text(String(s.pagina), ancho - MARGEN, yTexto, { align: "right" });
    // Toda la fila es el enlace: más fácil de acertar con el dedo en el celular.
    doc.link(MARGEN, yFila - ALTO_FILA_INDICE / 2, ancho - 2 * MARGEN, ALTO_FILA_INDICE, { pageNumber: s.pagina });
    doc.setDrawColor(...GRIS_LINEA).setLineWidth(0.3);
    doc.line(MARGEN, yFila + ALTO_FILA_INDICE / 2, ancho - MARGEN, yFila + ALTO_FILA_INDICE / 2);
    yFila += ALTO_FILA_INDICE;
  }
  for (let n = 1; n <= paginasIndice; n++) {
    doc.setPage(n);
    pie(doc, n, totalPaginas, ancho, alto);
  }

  // 5) Marcadores (panel lateral del visor de PDF).
  const raiz = doc.outline.add(null, "Índice", { pageNumber: 1 });
  for (const s of secciones) doc.outline.add(raiz, `${s.categoria} (${s.productos.length})`, { pageNumber: s.pagina });

  doc.setProperties({ title: `Catálogo de precios ${fechaTexto}`, subject: "Lista de productos y precios" });
  return { archivo: doc.output("blob"), nombre: nombreArchivo(fecha) };
}

function pie(doc: jsPDF, n: number, total: number, ancho: number, alto: number) {
  doc.setFont("helvetica", "normal").setFontSize(8).setTextColor(...GRIS_TEXTO);
  doc.text(`Página ${n} de ${total}`, ancho - MARGEN, alto - MARGEN + 10, { align: "right" });
}

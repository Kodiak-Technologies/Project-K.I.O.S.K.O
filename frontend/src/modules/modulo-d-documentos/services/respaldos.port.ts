import type { Respaldo, RespaldosPaginados } from "../types";

export interface RespaldosPort {
  listar(page?: number, pageSize?: number): Promise<RespaldosPaginados>;
  descargar(id: number): Promise<Blob>;
  /** Genera un respaldo en el momento (solo ADMIN). */
  generar(): Promise<Respaldo>;
}

import { httpClient, TIMEOUT_ARCHIVOS_MS } from "../../../shared/lib/http-client";
import type { RespaldosPort } from "./respaldos.port";

/**
 * Generar un respaldo vuelca toda la BD y la sube a Drive. Se espera hasta el
 * límite de una petición en Cloud Run (300 s): con un timeout menor la pantalla
 * mostraba error aunque el respaldo terminara bien en el servidor.
 */
const TIMEOUT_GENERAR_RESPALDO_MS = 300_000;

export const respaldosHttpAdapter: RespaldosPort = {
  async listar(page = 1, pageSize = 20) {
    const { data } = await httpClient.get("/respaldos", {
      params: { page, page_size: pageSize },
    });
    return data;
  },

  async descargar(id) {
    const { data } = await httpClient.get(`/respaldos/${id}/descargar`, {
      responseType: "blob",
      timeout: TIMEOUT_ARCHIVOS_MS,
    });
    return data;
  },

  async generar() {
    const { data } = await httpClient.post("/respaldos", null, {
      timeout: TIMEOUT_GENERAR_RESPALDO_MS,
    });
    return data;
  },
};

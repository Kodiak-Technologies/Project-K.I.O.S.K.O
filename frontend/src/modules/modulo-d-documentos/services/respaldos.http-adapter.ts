import { httpClient, TIMEOUT_ARCHIVOS_MS } from "../../../shared/lib/http-client";
import type { RespaldosPort } from "./respaldos.port";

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
    // Vuelca la BD y la sube a Drive: puede tardar más que una petición normal.
    const { data } = await httpClient.post("/respaldos", null, {
      timeout: TIMEOUT_ARCHIVOS_MS,
    });
    return data;
  },
};

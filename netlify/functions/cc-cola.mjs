// Call-center queue (for the AI call platform, or a person with a CSV).
//   GET /api/cc/cola?formato=json|csv|resumen&limite=100&motivo=activar_tarjeta&reservar=0
//   Authorization: Bearer <CC_TOKEN>
// json / csv hand out the people to call now and hold them for CC_BLOQUEO_HORAS (24 h) so the same person is
// never given to two callers; a result sent to /api/cc/resultado releases or reschedules them.
// reservar=0 only shows the list. resumen = counters.
import crypto from "node:crypto";
import { json } from "../lib/http.mjs";
import { CC, exportHeaders, exportRow, toCsv } from "../lib/llamadas.mjs";
import { takeQueue, summary } from "../lib/callcenter.mjs";

export function authorized(req) {
  const token = CC.token();
  if (!token) return null; // not configured
  const got = (req.headers.get("authorization") || "").replace(/^Bearer\s+/i, "") || req.headers.get("x-cc-token") || "";
  const a = Buffer.from(got), b = Buffer.from(token);
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

export default async (req) => {
  if (req.method !== "GET") return json({ error: "method_not_allowed" }, 405);
  const auth = authorized(req);
  if (auth === null) return json({ error: "no_configurado", message: "Falta CC_TOKEN en las variables de entorno." }, 503);
  if (!auth) return json({ error: "forbidden" }, 403);

  const p = new URL(req.url).searchParams;
  const formato = (p.get("formato") || "json").toLowerCase();
  if (formato === "resumen") return json({ ok: true, ...(await summary()) });

  const items = await takeQueue({ limite: p.get("limite") || 100, motivo: p.get("motivo") || null, reservar: p.get("reservar") !== "0" });
  console.log("cc_cola", formato, items.length, p.get("reservar") === "0" ? "vista" : "reservados");
  if (formato === "csv") {
    return new Response(toCsv([exportHeaders(), ...items.map(exportRow)]), { headers: {
      "content-type": "text/csv; charset=utf-8", "cache-control": "no-store",
      "content-disposition": `attachment; filename="fintienda-llamadas-${new Date().toISOString().slice(0, 10)}.csv"` } });
  }
  return json({ ok: true, total: items.length, llamadas: items });
};

export const config = { path: "/api/cc/cola" };

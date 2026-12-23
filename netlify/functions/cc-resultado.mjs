// Call results back into the database.
//   POST /api/cc/resultado      Authorization: Bearer <CC_TOKEN>
//   · JSON: one result or a list → { lead_id | telefono, resultado, fecha_promesa?, proximo?, duracion_s?, notas?, grabacion?, clave? }
//   · CSV (content-type text/csv): the outcome file of the call platform, as downloaded. Columns are recognised
//     by name (lead_id / phone, outcome / result / status, promise date, duration, summary…): lib/llamadas.mjs.
// "resultado" accepts our words (contactado, promesa, pagado, no_contesta, buzon, reagendar, no_interesa,
// numero_equivocado, no_llamar, humano) and the usual ones of call platforms in English or Spanish.
// At most MAX rows per request (the page /admin/llamadas/ sends a big file in parts). Sending the same rows
// again is safe: a result that is already registered is reported as "duplicados" and changes nothing.
import { json, background } from "../lib/http.mjs";
import { sheetsConfigured } from "../lib/config.mjs";
import { importRows } from "../lib/llamadas.mjs";
import { registerCall } from "../lib/callcenter.mjs";
import { getLead } from "../lib/store.mjs";
import { upsertLeadRow } from "../lib/sheets.mjs";
import { authorized } from "./cc-cola.mjs";

const MAX = 300;      // rows per request
const PARALLEL = 6;   // people processed at the same time (the rows of one person always go in order)

export default async (req, context) => {
  if (req.method !== "POST") return json({ error: "method_not_allowed" }, 405);
  const auth = authorized(req);
  if (auth === null) return json({ error: "no_configurado", message: "Falta CC_TOKEN en las variables de entorno." }, 503);
  if (!auth) return json({ error: "forbidden" }, 403);

  const ct = (req.headers.get("content-type") || "").toLowerCase();
  let list, origen;
  if (ct.includes("csv") || ct.includes("text/plain")) {
    list = importRows(await req.text()); origen = "csv";
  } else {
    let body; try { body = await req.json(); } catch { body = null; }
    if (!body) return json({ error: "bad_request" }, 400);
    list = Array.isArray(body) ? body : Array.isArray(body.resultados) ? body.resultados : [body]; origen = "api";
  }
  if (!list.length) return json({ error: "bad_request", message: "No hay resultados que registrar." }, 400);
  if (list.length > MAX) return json({ error: "demasiadas_filas", max: MAX, message: `Máximo ${MAX} resultados por envío: divide el archivo.` }, 413);

  const out = { ok: true, recibidos: list.length, registrados: 0, duplicados: 0, sin_lead: 0, por_resultado: {}, errores: [] };
  // rows of the same person one after another (each result depends on the one before); different people in parallel
  const groups = new Map();
  for (const [i, raw] of list.entries()) {
    if (!raw || typeof raw !== "object" || (!raw.lead_id && !raw.telefono) || !raw.resultado) { out.errores.push({ fila: i + 1, error: "faltan lead_id/telefono o resultado" }); continue; }
    const key = String(raw.telefono || "").replace(/\D/g, "").slice(-10) || String(raw.lead_id);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push([i, raw]);
  }
  const touched = new Set();
  const pending = [...groups.values()];
  async function worker() {
    for (let g = pending.shift(); g; g = pending.shift()) {
      for (const [i, raw] of g) {
        let r;
        try { r = await registerCall({ ...raw, origen: String(raw.origen || origen) }); }
        catch (e) { out.errores.push({ fila: i + 1, error: String(e?.message || e).slice(0, 120) }); continue; }
        if (!r.ok) { out.sin_lead++; out.errores.push({ fila: i + 1, error: r.error }); continue; }
        if (r.duplicado) { out.duplicados++; continue; }
        out.registrados++;
        out.por_resultado[r.resultado] = (out.por_resultado[r.resultado] || 0) + 1;
        touched.add(r.lead_id);
      }
    }
  }
  await Promise.all(Array.from({ length: PARALLEL }, worker));

  if (sheetsConfigured() && touched.size) {
    await background(context, (async () => { for (const id of touched) { const l = await getLead(id); if (l) await upsertLeadRow(l); } })().catch(() => {}));
  }
  out.errores = out.errores.sort((a, b) => a.fila - b.fila).slice(0, 50);
  console.log("cc_resultado", origen, out.recibidos, out.registrados, out.duplicados, out.sin_lead);
  return json(out);
};

export const config = { path: "/api/cc/resultado" };

// Requests from people about their data (ARCO).   POST /api/cc/borrar   Authorization: Bearer <CC_TOKEN>
//   { lead_id | email | telefono }                 delete every lead of that person with its lookups and calls
//   { telefono, accion: "no_llamar" }              keep the data, never call this phone again (exclusion list)
// Deleting does not remove a phone from the exclusion list: only its fingerprint is kept there, so that a
// person who asked not to be called is not called if they apply again.
import { json } from "../lib/http.mjs";
import { deletePerson, blockPhone, tel10 } from "../lib/store.mjs";
import { clearLeadRow } from "../lib/sheets.mjs";
import { authorized } from "./cc-cola.mjs";

export default async (req) => {
  if (req.method !== "POST") return json({ error: "method_not_allowed" }, 405);
  const auth = authorized(req);
  if (auth === null) return json({ error: "no_configurado", message: "Falta CC_TOKEN en las variables de entorno." }, 503);
  if (!auth) return json({ error: "forbidden" }, 403);
  let body; try { body = await req.json(); } catch { body = null; }
  if (!body || typeof body !== "object") return json({ error: "bad_request" }, 400);

  if (body.accion === "no_llamar") {
    if (!tel10(body.telefono)) return json({ error: "bad_request", message: "Indica el teléfono (10 dígitos)." }, 400);
    const r = await blockPhone(body.telefono, "manual");
    console.log("cc_no_llamar", r.leads);
    return json({ ok: true, no_llamar: true, leads: r.leads });
  }
  if (!(body.lead_id || body.email || body.telefono)) return json({ error: "bad_request", message: "Indica lead_id, email o telefono." }, 400);
  const gone = await deletePerson(body);
  for (const lead of gone) await clearLeadRow(lead.id).catch(() => {});
  console.log("cc_borrar", gone.length);
  return json({ ok: true, borrados: gone.length, lead_ids: gone.map((l) => l.id) });
};

export const config = { path: "/api/cc/borrar" };

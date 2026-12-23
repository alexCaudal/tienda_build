// Step 2, for products whose integration needs more data (providers/manifest.mjs): the extra fields
// (CURP, CP…) and, when the manifest says so, the explicit "call me with other options if <company> declines?"
// answer → the company's API → redirect to its continuation URL.
// Any failure still returns a working redirect and keeps the lead for the call center.
import { CONFIG } from "../lib/config.mjs";
import { json, originAllowed, readJson } from "../lib/http.mjs";
import { getLead, setIndex, findByIndex } from "../lib/store.mjs";
import { providerFor, twoSteps } from "../lib/providers/index.mjs";
import { readStep2 } from "../lib/fields.mjs";
import { finish } from "../lib/flujo.mjs";

export default async (req, context) => {
  if (req.method !== "POST") return json({ error: "method_not_allowed" }, 405);
  if (!originAllowed(req)) return json({ error: "forbidden" }, 403);
  const body = await readJson(req);
  if (!body || !body.lead_id) return json({ error: "bad_request" }, 400);

  const lead = await getLead(String(body.lead_id));
  if (!lead) return json({ error: "not_found", message: "Tu sesión expiró. Vuelve a llenar el formulario." }, 404);
  const prov = providerFor(lead.product || "vexi");
  // only products with a step 2; a one-step lead was already sent to its company
  if (!twoSteps(prov)) return json({ error: "not_found", message: "Vuelve a llenar el formulario." }, 404);

  // Idempotent: a second click returns the same link.
  if (lead.ext?.url) return json({ ok: true, redirect: prov.adapter.continuation ? prov.adapter.continuation(lead) : lead.ext.url, repeat: true });

  const { errors: fields, identity } = readStep2(prov.def.paso2, body);
  // Required choice, nothing preselected: either answer continues (consent is free, express and specific).
  const ofertas = body.ofertas === "si" || body.ofertas === "no" ? body.ofertas : null;
  if (prov.def.pregunta_rechazo && !ofertas) fields.ofertas = "Elige una opción para continuar.";
  if (Object.keys(fields).length) return json({ error: "validation", fields }, 400);

  if (prov.def.pregunta_rechazo) {
    lead.consent = {
      ...lead.consent,
      marketing: ofertas === "si",
      marketing_mode: "pregunta_explicita",
      marketing_scope: "solo_si_rechazo", // call with other options only if the company declines
      marketing_at: new Date().toISOString(),
      marketing_version: CONFIG.consentVersion,
    };
  }
  lead.identity = { ...(lead.identity || {}), ...identity };

  // Same CURP under another e-mail: flag for the call center, but never hand out the other person's link.
  if (identity.curp) {
    const twin = await findByIndex("curp", identity.curp);
    if (twin && twin.id !== lead.id && twin.id !== lead.repeat_of) lead.possible_duplicate_of = twin.id;
  }

  const end = await finish(lead, prov, context);
  // a repeat of an earlier application does not take over the CURP lookup
  if (identity.curp && lead.status !== "duplicado") await setIndex("curp", identity.curp, lead.id);
  return json({ ok: true, ...end });
};

export const config = { path: "/api/solicitud" };

// Step 1 of every product form: contact data + consent. The lead is stored right away, so the call center can
// reach people who stop here.
//   - product with an API that needs more data (manifest: paso2 / pregunta_rechazo) → { siguiente: "paso2" };
//     the page then shows step 2 and posts it to /api/solicitud;
//   - any other product → the application ends here → { siguiente: "redirigir", redirect }.
// Every submission creates its own lead: an earlier lead with the same e-mail is linked (repeat_of), never overwritten.
import crypto from "node:crypto";
import { staging } from "../lib/phone.mjs";
import { handoff } from "../lib/flametree.mjs";
import { CONFIG } from "../lib/config.mjs";
import { json, originAllowed, readJson, background } from "../lib/http.mjs";
import { validateStep1, pickAttribution, pickProfile } from "../lib/validate.mjs";
import { createLead, retireOlder, setIndex, findByIndex, hitRateLimit, sha } from "../lib/store.mjs";
import { upsertLeadRow } from "../lib/sheets.mjs";
import { providerFor, twoSteps } from "../lib/providers/index.mjs";
import { finish } from "../lib/flujo.mjs";
import { OFERTAS } from "../lib/ofertas.gen.mjs";

export default async (req, context) => {
  if (req.method !== "POST") return json({ error: "method_not_allowed" }, 405);
  if (!originAllowed(req)) return json({ error: "forbidden" }, 403);
  const body = await readJson(req);
  if (!body) return json({ error: "bad_request" }, 400);

  const producto = String(body.producto ?? "vexi").trim().toLowerCase() || "vexi";
  if (!Object.hasOwn(OFERTAS, producto)) return json({ error: "bad_request", message: "Producto no disponible." }, 400);
  const prov = providerFor(producto);
  const two = twoSteps(prov);

  // Bots: honeypot field filled or form sent impossibly fast → pretend success, store nothing.
  if (body.website || (typeof body.t_ms === "number" && body.t_ms < 1200)) {
    if (staging()) return json({ error: "invalid_test_submission" }, 400);
    return json({ ok: true, lead_id: crypto.randomUUID(), ...(two ? { siguiente: "paso2" } : { siguiente: "redirigir", redirect: `/go/${producto}/?v=f` }) });
  }

  const ip = context?.ip || req.headers.get("x-nf-client-connection-ip") || "";
  if (await hitRateLimit(ip, CONFIG.rateLimitPerHour)) return json({ error: "rate_limited", message: "Demasiados intentos. Intenta más tarde." }, 429);

  const v = validateStep1(body);
  if (!v.ok) return json({ error: "validation", fields: v.errors }, 400);

  const now = new Date().toISOString();
  const origen = String(body.origen ?? "").trim().toLowerCase();
  const perfil = pickProfile(body.perfil);
  const prev = await findByIndex("email", v.value.email);
  const consent = { accepted: true, at: now, version: CONFIG.consentVersion, ip_hash: ip ? sha(ip) : null };
  const lead = {
    id: crypto.randomUUID(),
    created_at: now,
    status: "paso1",
    product: producto,
    provider: prov.id,
    contact: v.value,
    consent: prov.def.pregunta_rechazo
      // asked in step 2 with an explicit yes/no question: null until the person answers
      ? { ...consent, marketing: null }
      // an optional, unticked "other options" box next to the required consent
      : { ...consent, marketing: body.ofertas === true, marketing_mode: "casilla_opcional", marketing_scope: "otras_ofertas" },
    attribution: pickAttribution(body.attribution),
    // the form was on another company's page (a brand we do not work with that leads to this product)
    ...(origen && origen !== producto && Object.hasOwn(OFERTAS, origen) ? { origen: { pagina: origen } } : {}),
    ...(perfil ? { perfil } : {}),
    events: [],
    ...(prev && Date.now() - Date.parse(prev.created_at) < 90 * 864e5 ? { repeat_of: prev.repeat_of || prev.id } : {}),
  };

  await createLead(lead);
  await Promise.all([setIndex("email", lead.contact.email, lead.id), setIndex("phone", lead.contact.celular, lead.id), retireOlder(lead)]);

  if (staging()) {
    const flow = await handoff(lead);
    console.log("vexi_pilot", lead.id, flow);
    return json({ ok: true, lead_id: lead.id, staging: true, flow });
  }
  if (two) {
    await background(context, upsertLeadRow(lead));
    console.log("lead_paso1", lead.id, producto, lead.repeat_of ? "repeat" : "new");
    return json({ ok: true, lead_id: lead.id, siguiente: "paso2" });
  }
  const end = await finish(lead, prov, context);
  return json({ ok: true, lead_id: lead.id, siguiente: "redirigir", ...end });
};

export const config = { path: "/api/lead" };

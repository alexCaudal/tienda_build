// TEMPLATE for a new company's API. Copy to <id>.mjs, fill in, then register it in index.mjs (ADAPTERS)
// and describe it in manifest.mjs. This file is not loaded by anything.
//
// What the adapter receives: the lead as stored by /api/lead and /api/solicitud:
//   lead.id                     our id (uuid)
//   lead.product                slug of the product page
//   lead.contact                { nombres, primer_nombre, segundo_nombre, ap_paterno, ap_materno, celular (10 digits), email }
//   lead.identity               fields of step 2 declared in the manifest, e.g. { curp, cp, fecha_nac, sex, state }
//   lead.attribution            { clickid, pid, utm_source, utm_campaign, utm_content, … }
//   lead.consent                { accepted, marketing, at, version }
// Credentials come from environment variables (never from the repository): read them here with process.env.
const env = (k, d = "") => String(process.env[k] ?? d).trim();
const BASE = env("EJEMPLO_API_BASE").replace(/\/+$/, "");
const TOKEN = env("EJEMPLO_API_TOKEN");
const SITE = env("EJEMPLO_SITE", "https://www.ejemplo.mx/");

export default {
  id: "ejemplo",

  /** false → leads are stored as "pendiente_api" and the person goes to fallbackUrl(). */
  configured: () => Boolean(BASE && TOKEN),

  /**
   * Create the application at the company.
   * Return { ok: true, ext_id, url }          ext_id: their id (postbacks are matched by it); url: where the person continues
   *     or { ok: false, status, message }     the person still goes to fallbackUrl(); the call center sees the error
   * Never throw: catch network errors and timeouts and return ok: false.
   */
  async submit(lead) {
    try {
      const res = await fetch(`${BASE}/v1/solicitudes`, {
        method: "POST",
        headers: { "content-type": "application/json", authorization: `Bearer ${TOKEN}` },
        body: JSON.stringify({
          nombre: lead.contact.nombres, apellido: lead.contact.ap_paterno, celular: lead.contact.celular, email: lead.contact.email,
          curp: lead.identity?.curp, referencia: lead.id,
        }),
        signal: AbortSignal.timeout(12000),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.id) return { ok: true, ext_id: String(data.id), url: data.url || null, track: [lead.id] };
      return { ok: false, status: res.status, message: String(data.message || "").slice(0, 200) };
    } catch (e) {
      return { ok: false, status: 0, message: String(e.message || e).slice(0, 200) };
    }
  },

  /** Where the person continues after submit() succeeded (default: the url the API returned). */
  continuation: (lead) => lead.ext?.url || SITE,
  /** Where the person goes when the API is off or failed. */
  fallbackUrl: (_lead) => SITE,
  /** /go/<slug>/ without the form. */
  outboundUrl: (_ctx) => SITE,

  /**
   * Optional: status postbacks from the company to /api/postback/<id>?secret=<POSTBACK_SECRET_<ID>>&…
   * Return how to find the lead (ext_id, track or lead_id) and the new status:
   *   iniciada · completada · aprobado · rechazado · activado   (see ../estados.mjs)
   * Optional approved: true | false says whether this event is the approval Google Ads learns (default: the
   * status is aprobado or activado).
   */
  parseEvent(p) {
    const map = { started: "iniciada", approved: "aprobado", declined: "rechazado", funded: "activado" };
    return { ext_id: String(p.id || ""), lead_id: String(p.referencia || ""), code: String(p.event || "").slice(0, 60),
      label: String(p.event || ""), status: map[p.event] || null, payable: p.event === "funded" };
  },
};

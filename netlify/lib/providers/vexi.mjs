// Vexi: pre-solicitud through APISOL-AFILIADOS (client in ../vexi.mjs) and status postbacks
// (Webhook Integration guide, Sep 2026).
import { CONFIG, vexiConfigured } from "../config.mjs";
import { getCatalogs, buildPresolicitud, createPresolicitud, continuationUrl, trackingUrl, affiliateId } from "../vexi.mjs";

// Event catalog: 1 pre-iniciada · 10 iniciada · 20 completada · 30/40/50/60 aprobada (by level) ·
// 70/80/90/100 activation (commission payout, same levels). The catalog has no decline event.
const LEVELS = { 0: "Avanzadas", 10: "Comienzos", 20: "Comienzos 750", 30: "Comienzos 450" };
export const VEXI_EVENTS = { 1: { status: "iniciada", label: "pre-iniciada" }, 10: { status: "iniciada", label: "iniciada" }, 20: { status: "completada", label: "completada" } };
for (const [d, level] of Object.entries(LEVELS)) {
  VEXI_EVENTS[30 + Number(d)] = { status: "aprobado", label: `aprobada, nivel ${level}` };
  VEXI_EVENTS[70 + Number(d)] = { status: "activado", label: `activada, nivel ${level}` };
}

export default {
  id: "vexi",
  /** API on (keys set) and the lead has what a pre-solicitud needs: the short form asks no CURP, so its leads go
   *  through the tracking link even after the keys are set, until the full form is back (manifest paso2). */
  configured: (lead) => vexiConfigured() && Boolean(lead?.identity?.curp),

  /** Create the pre-solicitud. → { ok, ext_id, url, ref, track } or { ok: false, status, message, details } */
  async submit(lead) {
    const payload = buildPresolicitud(lead, await getCatalogs());
    const res = await createPresolicitud(payload);
    if (res.ok && (res.data?._id || res.data?.url)) {
      return { ok: true, ext_id: res.data._id || null, url: res.data.url || null, ref: payload.id_afiliado_env, track: [affiliateId(lead), lead.id] };
    }
    return { ok: false, status: res.status, message: String(res.data?.message || "").slice(0, 200), details: String(res.data?.details || "").slice(0, 300) };
  },

  /** The ids Vexi sends back in its postbacks for this lead (known before the call). */
  tracks: (lead) => [affiliateId(lead), lead.id],
  /** Where the person continues after a successful submit. */
  continuation: (lead) => continuationUrl(lead.ext?.url, lead),
  /** Affiliate tracking link: used when the API is off or fails, so nobody gets stuck. */
  /** Our affiliate id (the click id from a network, otherwise our lead id) travels as trackid, so Vexi's postbacks
   *  find the lead even when the person came without a network click id. */
  fallbackUrl: (lead) => trackingUrl({ ...(lead.attribution || {}), clickid: affiliateId(lead) }),
  /** /go/vexi/ without the form (A/B arm "redirect", direct links). */
  outboundUrl: ({ attr }) => trackingUrl(attr),

  /** Postback → normalized event. Vexi echoes our redirection parameters (trackid) and its own id (fbid/_id). */
  parseEvent(p) {
    const code = String(p.event || p.evento || p.goal || p.code || p.codigo || p.status || "").slice(0, 60);
    const payable = CONFIG.payableEvents.includes(code) || /activ|commission|deposit/i.test(code);
    // a catalog code is never read as a decline, even if it was put in VEXI_REJECT_EVENTS by mistake (40 = approved)
    const declined = !payable && !VEXI_EVENTS[code] && (CONFIG.rejectEvents.includes(code) || /rechaz|declin|reject|denied|negad/i.test(code));
    return {
      ext_id: p._id || p.id_presolicitud || p.vexi_id || p.fbid || "",
      track: p.trackid || p.id_afiliado_env || p.clickid || p.track_id || "",
      code,
      label: VEXI_EVENTS[code]?.label || "",
      status: payable ? "activado" : declined ? "rechazado" : VEXI_EVENTS[code]?.status || `evento_${code || "x"}`.slice(0, 40),
      payable,
    };
  },
};

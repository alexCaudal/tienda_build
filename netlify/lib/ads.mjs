// Google Ads offline conversions: which ad click led to an approved application.
//   Google's click ids (gclid, or gbraid / wbraid on iOS) arrive in the landing URL; the pages keep them on the device
//   (localStorage ft_gclk, 90 days, unless the visitor switched measurement off) and send them with the lead or to
//   /go/<slug>/. Without a lead, /go/ stores a click row (table clicks) and the affiliate network gets sub1 = c-<id>.
//   The company's or the network's postback marks the approval; /api/ads/conversiones.csv lists the approvals in the
//   format of Google Ads → Conversions → Uploads (scheduled upload from an HTTPS address).
import { APROBADO } from "./estados.mjs";

export const GCLK_KEYS = ["gclid", "gbraid", "wbraid"];
const ID_RE = /^[A-Za-z0-9_-]{1,200}$/;
export const CLICK_PREFIX = "c-"; // sub1 of a click without a lead: c-<uuid> (a lead id is a bare uuid)

/** The Google click ids of an object (query params via get, attribution…), validated. → { gclid?, gbraid?, wbraid? } */
export function pickGclk(get) {
  const out = {};
  for (const k of GCLK_KEYS) { const v = String(get(k) ?? "").trim(); if (ID_RE.test(v)) out[k] = v; }
  return out;
}
export const hasGclk = (o) => GCLK_KEYS.some((k) => o?.[k]);

/** The approving event of a list (marked approved: true by postback.mjs). → the event or null */
export const approvalEvent = (events = []) => (events || []).find((x) => x?.approved) || null;

/** When a lead was approved: aprobado_at (set by postback.mjs); for leads approved before it existed, the event. */
export function leadApprovedAt(lead) {
  if (lead.aprobado_at) return lead.aprobado_at;
  const ev = (lead.events || []).find((x) => x?.approved || /^sync_.*_1$/.test(x?.code || ""));
  if (ev) return ev.at;
  return APROBADO.includes(lead.status) ? (lead.events || []).at(-1)?.at || lead.updated_at || null : null;
}

// "2026-12-15 10:23:45" in Mexico City time (Google Ads reads it with Parameters:TimeZone=America/Mexico_City)
const fmt = new Intl.DateTimeFormat("sv-SE", { timeZone: "America/Mexico_City", year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });
export const mxTime = (at) => fmt.format(new Date(at)).replace("T", " ");

/**
 * One CSV row of Google's offline click conversion template, or null.
 * Google takes one click id per row: gclid first, then gbraid, then wbraid.
 * The value is what the postback reported (Sync's sum), empty otherwise.
 */
export function conversionRow({ ids, at, event, name }) {
  const k = GCLK_KEYS.find((x) => ids?.[x] && ID_RE.test(ids[x]));
  if (!k || !at || Number.isNaN(Date.parse(at))) return null;
  const sum = String(event?.params?.sum ?? "").trim().replace(",", ".");
  const value = /^\d{1,9}(\.\d{1,4})?$/.test(sum) && Number(sum) > 0 ? sum : "";
  const cur = String(event?.params?.currency ?? "").trim().toUpperCase();
  return [k === "gclid" ? ids.gclid : "", k === "gbraid" ? ids.gbraid : "", k === "wbraid" ? ids.wbraid : "",
    name, mxTime(at), value, value && /^[A-Z]{3}$/.test(cur) ? cur : "MXN"];
}

export const CSV_HEAD = ["Parameters:TimeZone=America/Mexico_City"];
export const CSV_COLUMNS = ["Google Click ID", "GBRAID", "WBRAID", "Conversion Name", "Conversion Time", "Conversion Value", "Conversion Currency"];

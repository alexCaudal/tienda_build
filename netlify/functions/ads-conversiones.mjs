// Approved applications that came from a Google Ads click, as Google's offline click conversion file.
//   GET /api/ads/conversiones.csv   secret: HTTP basic auth password (any user name; what Google Ads → Uploads →
//                                   Schedule → HTTPS sends) or ?secret=… · ADS_EXPORT_SECRET; 403 otherwise
// Rows: leads approved in the last 60 days with gclid / gbraid / wbraid in their attribution, and ad clicks without a
// lead approved in the same period (lib/ads.mjs). Conversion times never change, so Google ignores a row it already has.
import crypto from "node:crypto";
import { adsConversions } from "../lib/store.mjs";
import { leadApprovedAt, approvalEvent, conversionRow, CSV_HEAD, CSV_COLUMNS } from "../lib/ads.mjs";
import { toCsv } from "../lib/llamadas.mjs";

const DAYS = 60;
const HEADERS = { "cache-control": "no-store, private", "x-robots-tag": "noindex, nofollow" };
const deny = () => new Response("forbidden\n", { status: 403, headers: { ...HEADERS, "content-type": "text/plain; charset=utf-8" } });
// compared as hashes: same length whatever was sent, so the time taken says nothing about the secret
const digest = (v) => crypto.createHash("sha256").update(String(v)).digest();
const safeEqual = (a, b) => crypto.timingSafeEqual(digest(a), digest(b));

export function authorized(req) {
  const secret = String(process.env.ADS_EXPORT_SECRET || "").trim();
  if (!secret) return false;
  const query = new URL(req.url).searchParams.get("secret");
  if (query && safeEqual(query, secret)) return true;
  const m = /^Basic\s+(.+)$/i.exec(req.headers.get("authorization") || "");
  if (!m) return false;
  let pass = "";
  try { const plain = Buffer.from(m[1].trim(), "base64").toString("utf8"); pass = plain.slice(plain.indexOf(":") + 1); } catch { return false; }
  return safeEqual(pass, secret);
}

export default async (req) => {
  if (req.method !== "GET" && req.method !== "HEAD") return new Response(null, { status: 405, headers: { ...HEADERS, allow: "GET, HEAD" } });
  if (!authorized(req)) return deny();

  const name = String(process.env.ADS_CONVERSION_NAME || "").trim() || "Tarjeta aprobada";
  const since = new Date(Date.now() - DAYS * 864e5);
  const { leads, clicks } = await adsConversions(since);
  const rows = [];
  for (const l of leads) {
    const at = leadApprovedAt(l);
    if (!at || new Date(at) < since) continue;
    const row = conversionRow({ ids: l.attribution, at, event: approvalEvent(l.events), name });
    if (row) rows.push([at, row]);
  }
  for (const c of clicks) {
    const at = new Date(c.converted_at).toISOString();
    const events = typeof c.events === "string" ? JSON.parse(c.events) : c.events;
    const row = conversionRow({ ids: c, at, event: approvalEvent(events), name });
    if (row) rows.push([at, row]);
  }
  rows.sort((a, b) => (a[0] < b[0] ? -1 : 1));
  console.log("ads_conversiones", rows.length);
  const body = toCsv([CSV_HEAD, CSV_COLUMNS, ...rows.map((r) => r[1])]);
  return new Response(req.method === "HEAD" ? null : body, { headers: { ...HEADERS, "content-type": "text/csv; charset=utf-8",
    "content-disposition": 'inline; filename="conversiones-google-ads.csv"' } });
};

export const config = { path: "/api/ads/conversiones.csv" };

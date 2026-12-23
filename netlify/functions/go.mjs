// /go/<slug>/ — every outbound click to a company goes through here (302).
//   ?l=<lead_id>  the person came through the form: the click is noted on the lead and, for Sync offers,
//                 the lead id travels as sub1 (Sync's report and postbacks are matched to our leads by it)
//   ?v=f|d        f: through the form · d: straight from a button (no form, or the "direct" arm of an A/B test);
//                 sent to Sync as sub2 = form | directo
//   ?gclid= / ?gbraid= / ?wbraid=   Google Ads click ids (kept on the device by the pages). Without a lead, and where the
//                 offer's network reports back (Sync link), the click is stored (table clicks) and travels as
//                 sub1 = c-<click id>, so an approval can be reported to Google Ads (lib/ads.mjs). The id is made
//                 here and the row is written after the answer: a slow or absent database never holds the redirect.
// The destination always comes from the published cards (lib/ofertas.gen.mjs, written by the build), never
// from the request: this cannot be used as an open redirect.
import crypto from "node:crypto";
import { getLead, updateLead, createClick } from "../lib/store.mjs";
import { pickGclk, hasGclk } from "../lib/ads.mjs";
import { background } from "../lib/http.mjs";
import { providerFor } from "../lib/providers/index.mjs";
import { OFERTAS } from "../lib/ofertas.gen.mjs";

const to = (location) => new Response(null, { status: 302, headers: { location, "cache-control": "no-store", "x-robots-tag": "noindex, nofollow", "referrer-policy": "no-referrer" } });

export default async (req, context) => {
  const url = new URL(req.url);
  const slug = (context?.params?.slug || url.pathname.split("/").filter(Boolean)[1] || "").toLowerCase();
  if (!Object.hasOwn(OFERTAS, slug)) return to("/");
  const oferta = OFERTAS[slug], q = url.searchParams;
  const arm = q.get("v") === "f" ? "f" : q.get("v") === "d" ? "d" : "";

  let lead = null;
  const id = q.get("l") || "";
  if (/^[0-9a-f-]{36}$/i.test(id)) {
    try { lead = await getLead(id); } catch { lead = null; }
    if (lead && lead.product !== slug) lead = null;
  }
  const pick = (...names) => { for (const n of names) { const v = q.get(n); if (v) return v.slice(0, 200); } return ""; };
  const attr = lead?.attribution || { clickid: pick("clickid", "trackid", "click_id"), pid: pick("pid", "pub_id", "sub_id"),
    utm_campaign: pick("utm_campaign"), utm_content: pick("utm_content") };

  const adapter = providerFor(slug).adapter;
  const gclk = pickGclk((k) => q.get(k));
  let click = null;
  try { if (!lead && hasGclk(gclk) && adapter.takesClick?.({ slug, oferta })) click = crypto.randomUUID(); } catch { click = null; }

  let target;
  try { target = adapter.outboundUrl({ slug, oferta, lead, arm, attr, click }); } catch { target = ""; }
  if (!/^https:\/\//.test(target || "")) target = oferta.url;

  if (lead) {
    await background(context, updateLead(lead.id, (l) => { if (l.click_at) return false; l.click_at = new Date().toISOString(); })
      .catch((e) => console.error("go_click_error", lead.id, String(e.message || e))));
  }
  if (click) {
    await background(context, createClick({ id: click, product: slug, ...gclk })
      .catch((e) => console.error("go_clic_error", click, String(e.message || e))));
  }
  console.log("go", slug, arm || "-", lead ? "lead" : click ? "clic" : "directo");
  return to(target);
};

export const config = { path: ["/go/:slug", "/go/:slug/"] };

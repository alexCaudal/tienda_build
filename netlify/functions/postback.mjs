// Status postbacks (server to server), one address per sender:
//   /api/postback/vexi?secret=…&fbid={fbid}&evento={no_evento}&<our redirection params>     (also plain /api/postback)
//   /api/postback/sync?secret=…&sub1={sub1}&goal={goal}&status={status}&sum={sum}&currency={currency}
//   /api/postback/<id>?secret=…                                                             any integration with parseEvent()
// Secret: POSTBACK_SECRET_<ORIGEN> (letters and digits), or POSTBACK_SECRET for all senders.
// The sender's adapter turns its parameters into { how to find the lead, code, label, status }; the rest is common.
// click_id instead of a lead: an ad click that went without our form (sub1 = c-<id>, see lib/ads.mjs).
// An approval (estados.isApproval) is marked on the event and dated once (aprobado_at / converted_at) for Google Ads.
import crypto from "node:crypto";
import { CONFIG, postbackSecret } from "../lib/config.mjs";
import { advance, isApproval } from "../lib/estados.mjs";
import { json, background } from "../lib/http.mjs";
import { getLead, findByIndex, updateLead, saveOrphanEvent, recordClickEvent } from "../lib/store.mjs";
import { upsertLeadRow } from "../lib/sheets.mjs";
import { sourceFor } from "../lib/providers/index.mjs";

const safeEqual = (a, b) => {
  const x = Buffer.from(String(a)), y = Buffer.from(String(b));
  return x.length === y.length && crypto.timingSafeEqual(x, y);
};

export default async (req, context) => {
  const url = new URL(req.url);
  const origen = (context?.params?.origen || url.pathname.split("/").filter(Boolean)[2] || "vexi").toLowerCase();
  let p = Object.fromEntries(url.searchParams);
  if (req.method === "POST") {
    const ct = req.headers.get("content-type") || "";
    try { p = { ...p, ...(ct.includes("json") ? await req.json() : Object.fromEntries(new URLSearchParams(await req.text()))) }; } catch { /* keep query params */ }
  }
  const secret = postbackSecret(origen);
  if (!secret || !safeEqual(p.secret || "", secret)) return json({ error: "forbidden" }, 403);
  const src = sourceFor(origen);
  if (!src) return json({ error: "not_found" }, 404);

  const e = src.adapter.parseEvent(p) || {};
  const evt = { source: origen, code: e.code || "", label: e.label || "", at: new Date().toISOString(),
    params: Object.fromEntries(Object.entries(p).filter(([k]) => k !== "secret").map(([k, v]) => [k, String(v).slice(0, 300)]).slice(0, 40)) };
  const approved = isApproval(e);
  if (approved) evt.approved = true;

  if (e.click_id) {
    const click = await recordClickEvent(e.click_id, evt, { approved, status: e.status || null });
    if (!click) await saveOrphanEvent({ track: `c-${String(e.click_id).slice(0, 60)}`, ...evt });
    console.log("postback", origen, click ? `clic ${click.id}` : "clic_sin_registro", evt.code);
    return json({ ok: true, matched: Boolean(click) });
  }

  const found = (e.lead_id && (await getLead(e.lead_id)))
    || (e.ext_id && (await findByIndex("ext", `${origen}:${e.ext_id}`)))
    || (e.track && (await findByIndex("track", e.track)))
    || null;
  if (!found) {
    await saveOrphanEvent({ track: e.track || e.lead_id || e.ext_id || "", ...evt });
    return json({ ok: true, matched: false });
  }

  const lead = await updateLead(found.id, (l) => {
    l.events = [...(l.events || []), evt].slice(-50);
    advance(l, e.status);
    if (approved && !l.aprobado_at) l.aprobado_at = evt.at;
  });
  if (!lead) { // deleted between the two reads (a person's data removed on request)
    await saveOrphanEvent({ track: e.track || e.lead_id || e.ext_id || "", ...evt });
    return json({ ok: true, matched: false });
  }

  // Optional relay to Sync for leads created through an API (the company reports to us, we report to Sync).
  if (e.payable && CONFIG.syncPostbackTemplate && lead.attribution?.clickid) {
    const target = CONFIG.syncPostbackTemplate
      .replace("{clickid}", encodeURIComponent(lead.attribution.clickid))
      .replace("{pid}", encodeURIComponent(lead.attribution.pid || ""));
    await background(context, fetch(target, { signal: AbortSignal.timeout(8000) }).then((r) => console.log("sync_relay", lead.id, r.status)).catch((err) => console.error("sync_relay_error", lead.id, String(err))));
  }
  await background(context, upsertLeadRow(lead));
  console.log("postback", origen, lead.id, evt.code);
  return json({ ok: true, matched: true });
};

export const config = { path: ["/api/postback", "/api/postback/:origen"] };

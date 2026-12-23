// The last step of every application, the same for every company: hand the lead to the integration
// (or just to the company's site), store the outcome, mirror it to the sheet and say where the person goes next.
import { CONFIG } from "./config.mjs";
import { advance } from "./estados.mjs";
import { getLead, saveLead, updateLead, setIndex } from "./store.mjs";
import { upsertLeadRow } from "./sheets.mjs";
import { background } from "./http.mjs";

const WINDOW_MS = 90 * 864e5;
const MAX_API = 3; // calls to a company's API for one lead (a page that keeps re-sending step 2 stops here)

// the company's API gets this long in total; after that the person continues through the tracking link
function within(promise, ms) {
  let timer;
  const late = new Promise((resolve) => { timer = setTimeout(() => resolve({ ok: false, status: 0, message: "timeout" }), ms); });
  return Promise.race([promise, late]).finally(() => clearTimeout(timer));
}

/** → { redirect, api, repeat? } Any failure still returns a working redirect: nobody gets stuck. */
export async function finish(lead, prov, context) {
  const a = prov.adapter;
  let redirect, repeat = false;

  if (!a.submit) {
    // no API: the person finishes on the company's site; /go/ adds our lead id to the tracking link
    lead.status = "redirigido";
    redirect = `/go/${lead.product}/?l=${lead.id}&v=f`;
  } else {
    // same e-mail already sent to this company in the last 90 days → reuse that link instead of a second application
    const prev = lead.repeat_of ? await getLead(lead.repeat_of) : null;
    if (prev?.ext?.url && prev.product === lead.product && prev.contact?.email === lead.contact.email
        && Date.now() - Date.parse(prev.created_at) < WINDOW_MS) {
      lead.status = "duplicado";
      lead.duplicate_of = prev.id;
      redirect = a.continuation ? a.continuation(prev) : prev.ext.url;
      repeat = true;
    } else if (!a.configured(lead)) {
      lead.status = "pendiente_api";
      redirect = a.fallbackUrl(lead);
      // the tracking link carries these ids: index them so the company's postbacks find this lead
      if (a.tracks) for (const t of new Set(a.tracks(lead).filter(Boolean))) await setIndex("track", t, lead.id);
    } else if ((lead.api_intentos || 0) >= MAX_API) {
      if (lead.status === "paso1") lead.status = "error_api";
      redirect = a.fallbackUrl(lead);
    } else {
      // Before the call: what the person just typed (step 2, the answer about other offers) is stored, and the
      // ids the company will send back are indexed. If its API hangs or its first postback arrives before
      // our own answer is written, nothing is lost and the postback still finds the lead.
      lead.api_intentos = (lead.api_intentos || 0) + 1;
      await saveLead(lead);
      if (a.tracks) for (const t of new Set(a.tracks(lead).filter(Boolean))) await setIndex("track", t, lead.id);
      let res;
      try { res = await within(a.submit(lead), CONFIG.apiBudgetMs); } catch (e) { res = { ok: false, status: 0, message: String(e?.message || e).slice(0, 200) }; }
      if (res?.ok) {
        lead.status = "enviado";
        lead.ext = { id: res.ext_id || null, url: res.url || null, ref: res.ref || null, sent_at: new Date().toISOString() };
        delete lead.error;
        for (const t of new Set((res.track || [lead.id]).filter(Boolean))) await setIndex("track", t, lead.id);
        if (lead.ext.id) await setIndex("ext", `${prov.id}:${lead.ext.id}`, lead.id);
        redirect = (a.continuation ? a.continuation(lead) : lead.ext.url) || a.fallbackUrl(lead);
      } else {
        lead.status = "error_api";
        lead.error = { status: res?.status ?? 0, message: res?.message || "", details: res?.details || "", at: new Date().toISOString() };
        redirect = a.fallbackUrl(lead);
      }
    }
  }

  // Written over the stored lead, not instead of it: a postback or a click that arrived while we were talking
  // to the company stays (its events, and a status that is already further ahead than ours).
  const mine = lead.status;
  let stored = await updateLead(lead.id, (l) => {
    if (l.ext?.url && !lead.ext?.url && a.submit && mine !== "duplicado") return false; // a parallel request already got the link
    for (const [k, v] of Object.entries(lead)) if (!["events", "click_at", "status", "updated_at"].includes(k)) l[k] = v;
    if (!Object.hasOwn(lead, "error")) delete l.error;
    advance(l, mine);
  });
  if (!stored) stored = await saveLead(lead);
  if (stored.ext?.url && !lead.ext?.url && a.submit && mine !== "duplicado") {
    redirect = (a.continuation ? a.continuation(stored) : stored.ext.url) || redirect;
    repeat = true;
  }
  await background(context, upsertLeadRow(stored));
  console.log("lead_fin", lead.id, lead.product, stored.status, CONFIG.consentVersion);
  return { redirect, api: mine === "enviado", ...(repeat ? { repeat: true } : {}) };
}

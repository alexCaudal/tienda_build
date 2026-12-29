import { staging, international } from "./phone.mjs";
// Lead storage: Postgres (tables in netlify/database/migrations/, connection in db.mjs).
//
// Everything that touches the database for leads is in this file. A lead is one row: the whole lead as JSON
// (what the functions read and write) plus a few columns copied out of it for filters, reports and the
// call-center queue. Leads change after they are created (step 2, postbacks, clicks), so every change of an
// existing lead goes through updateLead(): it writes only if nobody else changed the row in between
// (version check) and retries otherwise: two postbacks arriving together never overwrite each other.
import crypto from "node:crypto";
import { q } from "./db.mjs";
import { callPlan } from "./llamadas.mjs";

export const sha = (v) => crypto.createHash("sha256").update(String(v).trim().toLowerCase()).digest("hex");
const now = () => new Date().toISOString();
/** Canonical lookup key. Keep the full country code on the pilot site. */
export const tel10 = (v) => {
  if (staging()) return international(v);
  const d = String(v ?? "").replace(/\D/g, "").slice(-10); return d.length === 10 ? d : ""; };

// columns copied out of the lead on every write
function columns(lead) {
  const plan = callPlan(lead);
  return [
    lead.product || "vexi", lead.provider || null, lead.status || "paso1",
    typeof lead.consent?.marketing === "boolean" ? lead.consent.marketing : null,
    plan?.motivo || null, plan?.espera_min ?? 0,
    tel10(lead.contact?.celular) || null,
  ];
}

// The call-center columns follow the lead: a new reason to call puts it back in the queue with a clean counter,
// no reason takes it out, and "no_llamar" (the person asked not to be called) is never undone by a later change.
const SET = `data = $2::jsonb, version = version + 1, updated_at = $3::timestamptz,
  product = $4, provider = $5, status = $6, marketing = $7::boolean, celular = $10,
  cc_estado = CASE WHEN cc_estado = 'no_llamar' THEN 'no_llamar'
                   WHEN $8::text IS NULL THEN NULL
                   WHEN cc_motivo IS DISTINCT FROM $8::text THEN 'pendiente' ELSE cc_estado END,
  cc_intentos = CASE WHEN cc_motivo IS DISTINCT FROM $8::text THEN 0 ELSE cc_intentos END,
  cc_proximo = CASE WHEN $8::text IS NULL THEN NULL
                    WHEN cc_motivo IS DISTINCT FROM $8::text THEN $3::timestamptz + make_interval(mins => $9::int)
                    ELSE cc_proximo END,
  cc_bloqueo = CASE WHEN cc_motivo IS DISTINCT FROM $8::text THEN NULL ELSE cc_bloqueo END,
  cc_motivo = $8::text`;

function fromRow(row) {
  if (!row) return null;
  const lead = row.data;
  // call-center state travels with the lead for reading; it is not part of the stored JSON
  Object.defineProperty(lead, "cc", { enumerable: false, value: {
    motivo: row.cc_motivo, estado: row.cc_estado, intentos: row.cc_intentos, proximo: row.cc_proximo, resultado: row.cc_resultado } });
  return lead;
}

// ---- leads --------------------------------------------------------------------------------------
export async function getLead(id) {
  return fromRow((await q("SELECT * FROM leads WHERE id = $1", [String(id)]))[0]);
}

/** Store a new lead (an existing id is left as it is). */
export async function createLead(lead) {
  lead.updated_at = now();
  const c = columns(lead);
  // a phone on the "do not call" list never enters the queue, whatever the new application is
  await q(
    `INSERT INTO leads (id, data, created_at, updated_at, product, provider, status, marketing, celular, cc_motivo, cc_estado, cc_proximo)
     VALUES ($1, $2::jsonb, $11::timestamptz, $3::timestamptz, $4, $5, $6, $7::boolean, $10, $8::text,
             CASE WHEN $8::text IS NULL THEN NULL
                  WHEN EXISTS (SELECT 1 FROM no_llamar WHERE tel_hash = $12) THEN 'no_llamar' ELSE 'pendiente' END,
             CASE WHEN $8::text IS NULL THEN NULL ELSE $3::timestamptz + make_interval(mins => $9::int) END)
     ON CONFLICT (id) DO NOTHING`,
    [lead.id, JSON.stringify(lead), lead.updated_at, ...c, lead.created_at || lead.updated_at, c[6] ? sha(c[6]) : ""]);
  return lead;
}

/**
 * Change an existing lead safely: change(lead) edits the lead in place (return false to leave it as it is).
 * Written only if the lead did not change meanwhile; otherwise the change is applied again to the fresh copy.
 * → the stored lead, or null if there is no such lead.
 */
export async function updateLead(id, change, tries = 5) {
  for (let i = 0; i < tries; i++) {
    const row = (await q("SELECT * FROM leads WHERE id = $1", [String(id)]))[0];
    if (!row) return null;
    const lead = fromRow(row);
    if ((await change(lead)) === false) return lead;
    lead.updated_at = now();
    const done = await q(`UPDATE leads SET ${SET} WHERE id = $1 AND version = $11 RETURNING id`,
      [lead.id, JSON.stringify(lead), lead.updated_at, ...columns(lead), row.version]);
    if (done.length) return lead;
    await new Promise((r) => setTimeout(r, 15 * (i + 1) + Math.random() * 25));
  }
  throw new Error(`lead ${id}: no se pudo guardar tras ${tries} intentos (escrituras simultáneas)`);
}

/** Overwrite a lead the caller owns (the request that created it, before anyone else can know its id). */
export async function saveLead(lead) {
  lead.updated_at = now();
  const done = await q(`UPDATE leads SET ${SET} WHERE id = $1 RETURNING id`, [lead.id, JSON.stringify(lead), lead.updated_at, ...columns(lead)]);
  if (!done.length) await createLead(lead);
  return lead;
}

/**
 * The person filled the form again (same product, same phone or e-mail): the earlier unfinished applications
 * no longer need a call — the new one carries on. → how many were retired from the queue
 */
export async function retireOlder(lead) {
  const tel = tel10(lead.contact?.celular), mail = String(lead.contact?.email || "").trim().toLowerCase();
  if (!tel && !mail) return 0;
  const rows = await q(
    `UPDATE leads SET cc_estado = 'hecho', cc_resultado = 'reemplazado', cc_proximo = NULL, cc_bloqueo = NULL
     WHERE id <> $1 AND product = $2 AND status IN ('paso1', 'error_api', 'pendiente_api')
       AND cc_estado IN ('pendiente', 'exportado')
       AND (($3 <> '' AND celular = $3) OR ($4 <> '' AND data -> 'contact' ->> 'email' = $4))
     RETURNING id`, [lead.id, lead.product || "vexi", tel, mail]);
  return rows.length;
}

// ---- lookups --------------------------------------------------------------------------------------
// email / phone / curp are stored hashed; "ext" = "<integration>:<the company's own id>";
// "track" = the affiliate id we sent (one click can produce more than one submission, so it keeps a list).
const key = (kind, value) => (kind === "ext" ? String(value) : sha(value));

export async function setIndex(kind, value, id) {
  if (value === undefined || value === null || value === "") return;
  if (kind === "track") {
    await q(`INSERT INTO lead_tracks (track, lead_id) VALUES ($1, $2)
               ON CONFLICT (track, lead_id) DO UPDATE SET n = nextval(pg_get_serial_sequence('lead_tracks', 'n'))`, [String(value), id]);
    return;
  }
  await q(`INSERT INTO lookups (kind, key, lead_id) VALUES ($1, $2, $3)
             ON CONFLICT (kind, key) DO UPDATE SET lead_id = EXCLUDED.lead_id, at = now()`, [kind, key(kind, value), id]);
}

export async function findByIndex(kind, value) {
  if (!value) return null;
  if (kind === "track") {
    const rows = await q(`SELECT l.* FROM lead_tracks t JOIN leads l ON l.id = t.lead_id WHERE t.track = $1 ORDER BY t.n DESC LIMIT 20`, [String(value)]);
    const leads = rows.map(fromRow); // latest first
    return leads.find((l) => l.ext?.url) || leads[0] || null;
  }
  return fromRow((await q(`SELECT l.* FROM lookups k JOIN leads l ON l.id = k.lead_id WHERE k.kind = $1 AND k.key = $2`, [kind, key(kind, value)]))[0]);
}

export async function saveOrphanEvent(evt) {
  await q("INSERT INTO orphan_events (data) VALUES ($1::jsonb)", [JSON.stringify(evt)]);
}

// ---- ad clicks without a lead (Google Ads offline conversions, lib/ads.mjs) ----------------------------------
/** Store a click that went to a company without our form; the id was generated by the caller (it is already in sub1). */
export async function createClick({ id, product, gclid = null, gbraid = null, wbraid = null }) {
  await q(`INSERT INTO clicks (id, product, gclid, gbraid, wbraid) VALUES ($1::uuid, $2, $3, $4, $5) ON CONFLICT (id) DO NOTHING`,
    [id, product, gclid || null, gbraid || null, wbraid || null]);
}

/**
 * A postback for a click: the event is added (after 50 events, only an approval), the status follows the postback and stays
 * "aprobado" once reached, converted_at is set by the first approval and never moved (Google deduplicates by it).
 * One statement: two postbacks at once cannot overwrite each other. → the click, or null if there is no such click
 */
export async function recordClickEvent(id, evt, { approved = false, status = null } = {}) {
  if (!/^[0-9a-f-]{36}$/i.test(String(id))) return null;
  const rows = await q(
    `UPDATE clicks SET
       events = CASE WHEN jsonb_array_length(events) >= 50 AND NOT $3::boolean THEN events ELSE events || jsonb_build_array($2::jsonb) END,
       status = CASE WHEN status = 'aprobado' THEN status WHEN $3::boolean THEN 'aprobado' ELSE COALESCE($4::text, status) END,
       converted_at = CASE WHEN converted_at IS NULL AND $3::boolean THEN $5::timestamptz ELSE converted_at END
     WHERE id = $1::uuid RETURNING id, product, status, converted_at`,
    [String(id), JSON.stringify(evt), Boolean(approved), status || null, evt.at || now()]);
  return rows[0] || null;
}

/** Approved conversions since a moment, with a Google click id: leads (whole JSON) and clicks. */
export async function adsConversions(since) {
  const cut = new Date(since).toISOString();
  const leads = (await q(
    `SELECT data FROM leads WHERE updated_at >= $1::timestamptz AND status IN ('aprobado', 'activado', 'convertido')
       AND (data -> 'attribution' ->> 'gclid' IS NOT NULL OR data -> 'attribution' ->> 'gbraid' IS NOT NULL
            OR data -> 'attribution' ->> 'wbraid' IS NOT NULL)`, [cut])).map((r) => r.data);
  const clicks = await q(`SELECT id, product, gclid, gbraid, wbraid, converted_at, events FROM clicks
                          WHERE converted_at >= $1::timestamptz ORDER BY converted_at`, [cut]);
  return { leads, clicks };
}

// ---- rate limit ------------------------------------------------------------------------------------
// Per-IP hourly counter (the IP itself is never stored, only its hash).
export async function hitRateLimit(ip, limit) {
  if (!ip || !limit) return false;
  const rows = await q(`INSERT INTO rate_limits (hour, ip_hash, n) VALUES ($1, $2, 1)
                        ON CONFLICT (hour, ip_hash) DO UPDATE SET n = rate_limits.n + 1 RETURNING n`, [now().slice(0, 13), sha(ip)]);
  return rows[0].n > limit;
}

// ---- retention -------------------------------------------------------------------------------------
/**
 * Delete leads whose last change or call is older than `months` (privacy notice: 12 months after the last
 * contact) with their lookups and calls, plus old rate-limit counters, unmatched postbacks and ad clicks.
 * onDelete(lead) lets the caller clean the sheet.
 */
export async function purge({ months = 12, today = new Date(), onDelete = null } = {}) {
  const cut = new Date(today); cut.setMonth(cut.getMonth() - months);
  const out = { leads: 0, contadores: 0, huerfanos: 0, clics: 0 };
  const gone = await q("DELETE FROM leads WHERE updated_at < $1::timestamptz RETURNING data", [cut.toISOString()]);
  out.leads = gone.length;
  if (onDelete) for (const row of gone) await onDelete(row.data);
  out.contadores = (await q("DELETE FROM rate_limits WHERE hour < $1 RETURNING 1", [new Date(today.getTime() - 48 * 3600e3).toISOString().slice(0, 13)])).length;
  out.huerfanos = (await q("DELETE FROM orphan_events WHERE at < $1::timestamptz RETURNING 1", [new Date(today.getTime() - 90 * 864e5).toISOString()])).length;
  // ad clicks: all of them after `months`; one that never converted after 90 days (Google takes no conversion later)
  out.clics = (await q(`DELETE FROM clicks WHERE COALESCE(converted_at, created_at) < $1::timestamptz
                          OR (converted_at IS NULL AND created_at < $2::timestamptz) RETURNING 1`,
    [cut.toISOString(), new Date(today.getTime() - 90 * 864e5).toISOString()])).length;
  return out;
}

// ---- a person asks to delete their data ---------------------------------------------------------------
/** Delete every lead of a person (by lead id, e-mail or phone) with its lookups and calls. → the deleted leads */
export async function deletePerson({ lead_id = "", email = "", telefono = "" } = {}) {
  const mail = String(email).trim().toLowerCase(), tel = tel10(telefono), id = String(lead_id).trim();
  if (!id && !mail && !tel) return [];
  const rows = await q(`DELETE FROM leads WHERE ($1 <> '' AND id = $1) OR ($2 <> '' AND data -> 'contact' ->> 'email' = $2)
                        OR ($3 <> '' AND celular = $3) RETURNING data`, [id, mail, tel]);
  return rows.map((r) => r.data);
}

// ---- "do not call me" ------------------------------------------------------------------------------------
/** Latest lead with this phone; the one handed to the call platform first (a result by phone belongs to it). */
export async function findByPhone(telefono) {
  const tel = tel10(telefono);
  if (!tel) return null;
  return fromRow((await q(`SELECT * FROM leads WHERE celular = $1
    ORDER BY (cc_estado = 'exportado') DESC NULLS LAST, (cc_estado = 'pendiente') DESC NULLS LAST, updated_at DESC LIMIT 1`, [tel]))[0]);
}

/**
 * The person asked not to be called: the phone goes to the exclusion list (fingerprint only, kept even if the
 * person's data is deleted later) and every lead with that phone leaves the queue and loses the
 * "other offers" permission. → { ok, leads }
 */
export async function blockPhone(telefono, origen = "") {
  const tel = tel10(telefono);
  if (!tel) return { ok: false, leads: 0 };
  const at = now();
  await q("INSERT INTO no_llamar (tel_hash, origen) VALUES ($1, $2) ON CONFLICT (tel_hash) DO NOTHING", [sha(tel), String(origen).slice(0, 40) || null]);
  const rows = await q(
    `UPDATE leads SET cc_estado = 'no_llamar', cc_proximo = NULL, cc_bloqueo = NULL, marketing = false,
       version = version + 1, updated_at = $2::timestamptz,
       data = jsonb_set(jsonb_set(jsonb_set(data, '{updated_at}', to_jsonb($2::text)),
              '{consent,marketing}', 'false'::jsonb), '{consent,no_llamar_at}', to_jsonb($2::text))
     WHERE celular = $1 RETURNING id`, [tel, at]);
  return { ok: true, leads: rows.length };
}

export async function isBlocked(telefono) {
  const tel = tel10(telefono);
  return Boolean(tel && (await q("SELECT 1 FROM no_llamar WHERE tel_hash = $1", [sha(tel)])).length);
}

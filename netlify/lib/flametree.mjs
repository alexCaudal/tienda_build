// One consented Vexi form on the private staging site -> one Flow participant.
// Scheduling, call attempts and their outcomes belong to FlameReach.
import { createHash } from "node:crypto";
import { q } from "./db.mjs";
import { staging, international } from "./phone.mjs";
import buildPilot from "./ft-pilot-config.mjs";

const digest = s => createHash("sha256").update(s).digest("hex");
const campaign = /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i;

export function pilotFor(lead, env = process.env, now = Date.now()) {
  if (!staging(env) || (env.CONTEXT && env.CONTEXT !== "production") ||
      lead.product !== "vexi" || lead.origen || lead.status !== "paso1" ||
      lead.consent?.accepted !== true || !lead.id) return null;
  let cfg;
  try { cfg = env.FT_REACH_PILOT == null ? buildPilot : JSON.parse(env.FT_REACH_PILOT); } catch { return null; }
  const phone = international(lead.contact?.celular);
  const email = lead.contact?.email?.trim().toLowerCase();
  const expires = Date.parse(cfg?.expires);
  if (!phone || !email || !campaign.test(cfg?.flow) || !Number.isFinite(expires) ||
      expires <= now || expires - now > 3600000 ||
      digest(phone + "\n" + email) !== cfg.contact) return null;
  return { flow:cfg.flow, phone, key:cfg.contact, expires:cfg.expires,
    retryRejectedLeadId: campaign.test(cfg.retryRejectedLeadId ?? "") ? cfg.retryRejectedLeadId : null };
}

// A single statement reserves the test across simultaneous requests and restarts.
// Use a dedicated lookup namespace. Do not write a fictitious phone call to calls.
// The claim stays in place even if the response is lost after the remote upsert.
// An explicitly authorized retry may transfer only the prior, known rejected claim.
const reserve = `
WITH held AS (
  INSERT INTO lookups(kind,key,lead_id)
  SELECT 'ft_reach_pilot', $2, l.id FROM leads l
  WHERE l.id=$1 AND l.product='vexi' AND l.status='paso1' AND l.celular=$3
    AND l.created_at > now() - interval '5 minutes' AND now() < $4::timestamptz
    AND l.data->'consent'->>'accepted' = 'true'
    AND l.cc_estado IS DISTINCT FROM 'no_llamar'
    AND NOT EXISTS (SELECT 1 FROM no_llamar WHERE tel_hash IN ($5,$6))
    AND NOT EXISTS (SELECT 1 FROM leads other WHERE other.celular=$3
      AND (other.cc_estado='no_llamar' OR (other.cc_estado='exportado' AND other.cc_bloqueo >= now())))
    AND NOT EXISTS (SELECT 1 FROM calls c JOIN leads o ON o.id=c.lead_id
      WHERE o.celular=$3 AND c.at > now() - interval '12 hours')
  ON CONFLICT (kind,key) DO UPDATE SET lead_id=EXCLUDED.lead_id, at=now()
  WHERE $7::text IS NOT NULL AND lookups.lead_id::text=$7::text
  RETURNING lead_id
)
UPDATE leads SET cc_resultado='ft_pending', cc_proximo=NULL
WHERE id IN (SELECT lead_id FROM held) RETURNING id`;

export async function uploadParticipant(lead, pilot, apiKey, request = fetch) {
  const contact = {
    phone: pilot.phone.replace(/^\+/, ""),
    client_name: lead.contact.primer_nombre,
    is_test: true,
    call_immediately: true
  };
  const url = "https://portal.flametree.ai/api/v1/private/campaigns_v2/" + pilot.flow + "/participants";
  try {
    const res = await request(url, {
      method:"POST", redirect:"error", signal:AbortSignal.timeout(8000),
      headers:{ "Content-Type":"application/json", "X-API-Key":apiKey },
      body: JSON.stringify({ contacts:[contact] })
    });
    if ([401,403].includes(res.status)) return "auth_" + res.status;
    if ([400,404,422].includes(res.status)) return "rejected";
    if (res.status !== 200) return "unknown";
    const data = await res.json();
    if (data.error_records === 1) return "rejected";
    if (data.status !== "SUCCESS" || data.error_records !== 0) return "unknown";
    if (data.created === 1 && data.updated === 0) return "created";
    if (data.updated === 1 && data.created === 0) return "updated";
    return "unknown";
  } catch { return "unknown"; }
}

export async function handoff(lead, {env = process.env, db = q, request = fetch} = {}) {
  const pilot = pilotFor(lead, env);
  if (!pilot) return "disabled";
  const apiKey = env.FT_API_KEY?.trim();
  if (!apiKey) return "no_key";
  let result;
  try {
    const { key, phone, expires, retryRejectedLeadId } = pilot;
    const rows = await db(reserve, [lead.id, key, phone, expires, digest(phone), digest(phone.slice(1)), retryRejectedLeadId]);
    if (rows.length !== 1) return "skipped";
    result = await uploadParticipant(lead, pilot, apiKey, request);
    await db(`UPDATE leads SET cc_resultado=$2 WHERE id=$1 AND cc_resultado='ft_pending'`,
      [lead.id, "ft_" + result]);
  } catch {
    // The form is saved. Never ask the browser to repeat a possibly accepted request.
    return result || "storage_error";
  }
  return result;
}

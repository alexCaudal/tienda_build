import { staging, international } from "./phone.mjs";
import { q } from "./db.mjs";
import { OFERTAS } from "./ofertas.gen.mjs";

const agent = "007708c5-10a4-4906-8e35-665c14d963e3";
const endpoint = "https://portal.flametree.ai/api/v1/bots/" + agent + "/voice-call";
const active = env => env.FT_CALLS_ENABLED === "true" && !!env.FT_VOICE_TOKEN?.trim()
  && (!env.CONTEXT || env.CONTEXT === "production");

// Set only on new submissions. Enabling the worker must never call a historical list.
export function enroll(product, env = process.env) {
  return active(env) && Object.hasOwn(OFERTAS, product)
    && (env.FT_PRODUCTS === "*" || (env.FT_PRODUCTS || "vexi").split(",").map(x => x.trim()).includes(product));
}

export function withinHours(date) {
  const hour = Number(new Intl.DateTimeFormat("en-GB", {
    timeZone: "America/Mexico_City", hour: "2-digit", hourCycle: "h23"
  }).format(date));
  return hour >= 10 && hour < 20;
}

// Reserve before the network request. A timeout can mean the call already started.
// Never automatically replay an ambiguous request. Only the latest form per phone wins.
const claim = `
WITH candidates AS (
 SELECT l.id FROM leads l
 WHERE l.cc_motivo = 'ft_followup' AND l.cc_estado = 'pendiente'
   AND l.cc_intentos = 0 AND l.cc_proximo <= now()
   AND l.created_at BETWEEN now() - interval '24 hours' AND now() - interval '5 minutes'
   AND l.product = ANY(string_to_array($1::text, ','))
   AND l.status IN ('paso1','redirigido','pendiente_api','error_api','enviado','iniciada')
   AND l.data->'consent'->>'accepted' = 'true'
   AND l.celular ~ $2::text
   AND NOT EXISTS (SELECT 1 FROM no_llamar x WHERE x.tel_hash = encode(sha256(convert_to(l.celular,'UTF8')),'hex'))
   AND NOT EXISTS (SELECT 1 FROM leads o WHERE o.celular=l.celular AND o.id<>l.id AND
     ((o.created_at,o.id) > (l.created_at,l.id) OR o.cc_estado='no_llamar'
      OR (o.cc_estado='exportado' AND o.cc_bloqueo >= now())))
   AND NOT EXISTS (SELECT 1 FROM calls c JOIN leads o ON o.id=c.lead_id
     WHERE o.celular=l.celular AND c.at > now() - interval '12 hours')
 ORDER BY l.created_at, l.id LIMIT 10 FOR UPDATE OF l SKIP LOCKED
), reserved AS (
 UPDATE leads l SET cc_estado='humano', cc_resultado='ft_unknown', cc_proximo=NULL,
   cc_intentos=1 FROM candidates WHERE l.id=candidates.id
 RETURNING l.id,l.celular,l.product,l.data->'contact'->>'nombres' AS nombre
), logged AS (
 INSERT INTO calls(lead_id,origen,motivo,resultado,clave)
 SELECT id,'flametree','ft_followup','ft_unknown','ft:' || id FROM reserved
 RETURNING lead_id
)
SELECT r.* FROM reserved r JOIN logged h ON h.lead_id=r.id`;

async function dial(row, token, request, pilot) {
  const first = row.nombre?.trim().split(/\s+/)[0];
  const phone = pilot ? international(row.celular).slice(1)
    : (/^\d{10}$/.test(row.celular) ? "52" + row.celular : "");
  if (!phone || !first || !/^[\p{L}'-]+$/u.test(first)) return "invalid";
  try {
    const res = await request(endpoint, {
      method: "POST", redirect: "error", signal: AbortSignal.timeout(8000),
      headers: { authorization: "Bearer " + token, "content-type": "application/json" },
      body: JSON.stringify({
        phone, name: first,
        start_phrase: "Hola, soy Valeria, asistente virtual de FinTienda. ¿Hablo con " + first + "?",
        env_info: { client_name: first, product: OFERTAS[row.product].marca, source: "FinTienda" }
      })
    });
    if (res.status >= 400 && res.status < 500 && res.status !== 408) return "rejected";
    if (res.status === 200 && (await res.json()).bot_id === agent) return "accepted";
  } catch { /* Do not log tokens, phone numbers or provider response bodies. */ }
  return "unknown";
}

export async function dispatch({ env = process.env, now = new Date(), db = q, request = fetch } = {}) {
  if (!active(env) || !withinHours(now)) return [];
  const products = Object.keys(OFERTAS).filter(p => enroll(p, env));
  if (!products.length) return [];
  const pilot = staging(env);
  const rows = await db(claim, [products.join(","), pilot ? "^[+][1-9][0-9]{7,14}$" : "^[0-9]{10}$"]);
  return Promise.all(rows.map(async row => {
    const result = await dial(row, env.FT_VOICE_TOKEN.trim(), request, pilot);
    await db(`WITH logged AS (
      UPDATE calls SET resultado=$2 WHERE clave='ft:' || $1 RETURNING lead_id
    ) UPDATE leads SET cc_resultado=$2, cc_estado=CASE WHEN $2='ft_accepted' THEN 'hecho' ELSE 'humano' END
      WHERE id IN (SELECT lead_id FROM logged) AND cc_motivo='ft_followup'
      AND cc_estado='humano' AND cc_resultado='ft_unknown'`, [row.id, "ft_" + result]);
    return result;
  }));
}

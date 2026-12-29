// Call-center queue on top of the leads table. The rules (who, why, what a result means) are in llamadas.mjs;
// here are the three things a call platform — or a person with a CSV — does with the database:
//   takeQueue()     hand out the people to call now
//   registerCall()  write down what happened and decide the next attempt
//   summary()       how many are waiting, handed out, done…
// What the queue guarantees:
//   · a lead is handed out to one caller at a time (held for CC_BLOQUEO_HORAS);
//   · a phone gets one call at a time: a second application of the same person waits (CC_PAUSA_HORAS);
//   · a phone on the "do not call" list is never handed out;
//   · a hand-out that never got a result counts as an attempt, so nobody is called forever;
//   · the same result reported twice (a file uploaded again) is counted once.
import { q } from "./db.mjs";
import { getLead, findByPhone, blockPhone } from "./store.mjs";
import { CC, afterCall, motivoLabel, normalizeResult, formatPhone } from "./llamadas.mjs";
import { providerFor } from "./providers/index.mjs";

// The link the caller can send (WhatsApp / SMS) so the person does the next step themselves:
//   form not finished on our site → our product page, at the form;
//   application at the company → its continuation link, or the tracking link if we never got one;
//   declined + permission for other offers → our catalog.
function linkFor(row) {
  const l = row.data, motivo = row.cc_motivo;
  const site = String(process.env.SITIO_URL || process.env.URL || "https://fintienda.mx").replace(/\/+$/, "");
  const utm = "utm_source=llamada&utm_medium=asistente";
  if (motivo === "otras_opciones") return `${site}/?${utm}&utm_campaign=otras_opciones#cuentas`;
  if (motivo === "terminar_solicitud" && l.status === "paso1") return `${site}/emisores/${l.product}/?${utm}#solicitud`;
  try {
    const a = providerFor(l.product).adapter;
    return (l.ext?.url && (a.continuation ? a.continuation(l) : l.ext.url)) || (a.fallbackUrl ? a.fallbackUrl(l) : "") || "";
  } catch { return l.ext?.url || ""; }
}

function item(row) {
  const l = row.data, c = l.contact || {};
  return {
    lead_id: l.id,
    telefono: formatPhone(c.celular),
    nombre: [c.nombres, c.ap_paterno].filter(Boolean).join(" "),
    producto: l.product,
    estado: l.status,
    motivo: row.cc_motivo,
    motivo_texto: motivoLabel(row.cc_motivo, l),
    intentos: row.cc_intentos,
    enlace: linkFor(row),
    otras_ofertas: l.consent?.marketing === true,
  };
}

// who may be called at $1: due, not on the exclusion list, and nobody is calling (or just called) that phone
// about another application. $2 = only this reason (or null), $4 = pause between two applications, hours.
const DUE = `l.cc_proximo <= $1::timestamptz AND l.celular IS NOT NULL
  AND l.cc_motivo IS DISTINCT FROM 'ft_followup'
  AND (l.cc_estado = 'pendiente' OR (l.cc_estado = 'exportado' AND l.cc_bloqueo < $1::timestamptz))
  AND ($2::text IS NULL OR l.cc_motivo = $2::text)
  AND NOT EXISTS (SELECT 1 FROM no_llamar x WHERE x.tel_hash = encode(sha256(convert_to(l.celular, 'UTF8')), 'hex'))
  AND NOT EXISTS (SELECT 1 FROM leads o WHERE o.celular = l.celular AND o.id <> l.id
                  AND o.cc_estado = 'exportado' AND o.cc_bloqueo >= $1::timestamptz)
  AND NOT EXISTS (SELECT 1 FROM calls c JOIN leads o ON o.id = c.lead_id WHERE o.celular = l.celular AND o.id <> l.id
                  AND c.at > $1::timestamptz - make_interval(hours => $4::int))`;
// one application per phone; approved cards first, then whoever has waited longest
const PICK = `SELECT d.id FROM (
    SELECT DISTINCT ON (l.celular) l.id, l.cc_motivo, l.cc_proximo FROM leads l WHERE ${DUE}
    ORDER BY l.celular, (l.cc_motivo = 'activar_tarjeta') DESC, l.cc_proximo ASC, l.id ASC
  ) d ORDER BY (d.cc_motivo = 'activar_tarjeta') DESC, d.cc_proximo ASC, d.id ASC LIMIT $3`;

/** People to call now. reservar=false only looks (nothing is handed out). */
export async function takeQueue({ limite = 100, motivo = null, reservar = true, ahora = new Date() } = {}) {
  const n = Math.max(1, Math.min(1000, Number(limite) || 100));
  const t = ahora.toISOString(), max = Math.max(1, CC.maxIntentos()), pausa = Math.max(0, CC.pausaHoras());
  let rows;
  if (reservar) {
    // handed out before and no result ever came back: that was an attempt. After the last one, stop.
    await q(`UPDATE leads SET cc_estado = 'agotado', cc_intentos = cc_intentos + 1, cc_resultado = 'sin_resultado',
               cc_proximo = NULL, cc_bloqueo = NULL
             WHERE cc_estado = 'exportado' AND cc_bloqueo < $1::timestamptz AND cc_intentos + 1 >= $2::int`, [t, max]);
    // the outer condition is checked again on the row as it is at the moment of writing: two callers asking
    // at the same time never both get the same lead
    rows = await q(`UPDATE leads SET cc_intentos = cc_intentos + CASE WHEN cc_estado = 'exportado' THEN 1 ELSE 0 END,
                      cc_estado = 'exportado', cc_bloqueo = $1::timestamptz + make_interval(hours => $5::int)
                    WHERE id IN (${PICK}) AND (cc_estado = 'pendiente' OR (cc_estado = 'exportado' AND cc_bloqueo < $1::timestamptz))
                    RETURNING *`, [t, motivo, n, pausa, Math.max(1, CC.bloqueoHoras())]);
  } else {
    rows = await q(`SELECT * FROM leads WHERE id IN (${PICK})`, [t, motivo, n, pausa]);
  }
  const first = (r) => (r.cc_motivo === "activar_tarjeta" ? 0 : 1);
  return rows.sort((a, b) => first(a) - first(b) || new Date(a.cc_proximo) - new Date(b.cc_proximo) || (a.id < b.id ? -1 : 1)).map(item);
}

/**
 * One call result:
 *   { lead_id | telefono, resultado, fecha_promesa?, proximo?, duracion_s?, notas?, grabacion?, origen?, clave?, fecha?, fila? }
 * clave = the platform's id of the call (or a fingerprint of the row): a result already registered is not counted again.
 * → { ok, lead_id, resultado, estado } · { ok, duplicado: true } · { ok: false, error }
 */
export async function registerCall(input, ahora = new Date()) {
  const id = String(input.lead_id ?? "").trim();
  let lead = /^[0-9a-f-]{36}$/i.test(id) ? await getLead(id) : null;
  if (!lead && input.telefono) lead = await findByPhone(input.telefono);
  if (!lead) return { ok: false, error: "lead_no_encontrado", lead_id: input.lead_id || null };

  const origen = String(input.origen || "api").slice(0, 40);
  const resultado = normalizeResult(input.resultado);
  const fecha = /^\d{4}-\d{2}-\d{2}/.test(String(input.fecha_promesa || "")) ? String(input.fecha_promesa).slice(0, 10) : null;
  const proximo = input.proximo && !Number.isNaN(Date.parse(input.proximo)) ? new Date(input.proximo) : null;
  const dur = Number.parseInt(input.duracion_s, 10);
  // the time of the call as the platform reports it, if it is a believable one (last 7 days); otherwise now
  const told = input.fecha ? Date.parse(input.fecha) : NaN;
  const at = !Number.isNaN(told) && told <= ahora.getTime() && told > ahora.getTime() - 7 * 864e5 ? new Date(told) : ahora;
  const clave = input.clave ? `${origen}:${String(input.clave).slice(0, 140)}` : null;

  const saved = await q(
    `INSERT INTO calls (lead_id, at, origen, motivo, resultado, resultado_original, fecha_promesa, duracion_s, notas, grabacion, datos, clave)
     VALUES ($1, $2::timestamptz, $3, $4, $5, $6, $7::date, $8::int, $9, $10, $11::jsonb, $12)
     ON CONFLICT (clave) DO NOTHING RETURNING id`,
    [lead.id, at.toISOString(), origen, lead.cc?.motivo || null, resultado,
      String(input.resultado ?? "").slice(0, 200), fecha, Number.isFinite(dur) ? dur : null,
      String(input.notas ?? "").slice(0, 2000) || null, String(input.grabacion ?? "").slice(0, 500) || null,
      input.fila ? JSON.stringify(input.fila) : null, clave]);
  if (!saved.length) return { ok: true, duplicado: true, lead_id: lead.id, resultado };

  // the person asked not to be called: the phone leaves the queue for good, with every application it has
  if (resultado === "no_llamar") await blockPhone(lead.contact?.celular, origen);

  const next = afterCall({ resultado, intentos: lead.cc?.intentos || 0, proximo, fecha_promesa: fecha, ahora });
  // a lead that no longer needs a call (its status moved on meanwhile) keeps cc_estado = null
  await q(
    `UPDATE leads SET cc_intentos = $2::int, cc_resultado = $3, cc_bloqueo = NULL, updated_at = $5::timestamptz,
       data = jsonb_set(data, '{updated_at}', to_jsonb($5::text)),
       cc_estado = CASE WHEN $6::text = 'no_llamar' OR cc_estado = 'no_llamar' THEN 'no_llamar'
                        WHEN cc_motivo IS NULL THEN NULL ELSE $6::text END,
       cc_proximo = CASE WHEN cc_motivo IS NULL OR $6::text = 'no_llamar' OR cc_estado = 'no_llamar' THEN NULL ELSE $4::timestamptz END
     WHERE id = $1 RETURNING id`,
    [lead.id, next.intentos, resultado, next.proximo ? next.proximo.toISOString() : null, ahora.toISOString(), next.estado]);
  return { ok: true, lead_id: lead.id, resultado, estado: next.estado, proximo: next.proximo ? next.proximo.toISOString() : null };
}

export async function summary() {
  const rows = await q(`SELECT COALESCE(cc_estado, 'sin_llamada') AS estado, COALESCE(cc_motivo, '') AS motivo, count(*)::int AS n
                        FROM leads GROUP BY 1, 2 ORDER BY 1, 2`);
  // the same selection takeQueue() would make right now
  const listos = await q(`SELECT count(*)::int AS n FROM (${PICK}) z`, [new Date().toISOString(), null, 100000, Math.max(0, CC.pausaHoras())]);
  const lista = await q("SELECT count(*)::int AS n FROM no_llamar");
  return { listos_para_llamar: listos[0].n, no_llamar: lista[0].n, por_estado: rows };
}

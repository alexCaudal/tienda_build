// Vexi pilot: one initial handoff per application. The Flow owns the voice action.
const eligible = `
  l.product = 'vexi' AND l.provider = 'vexi'
  AND l.status IN ('pendiente_api','error_api','enviado','iniciada')
  AND l.cc_motivo = 'ayudar_a_avanzar' AND l.cc_estado = 'pendiente'
  AND COALESCE(l.cc_intentos,0) = 0
  AND COALESCE(l.cc_resultado,'') NOT LIKE 'ft!_%' ESCAPE '!'
  AND NOT EXISTS (SELECT 1 FROM leads f WHERE f.cc_estado='exportado'
    AND f.cc_resultado IN ('ft_pending','ft_unknown','ft_rejected') AND f.cc_proximo IS NULL)
   AND l.cc_proximo <= now()
  AND l.created_at >= $1::timestamptz
  AND l.data->'consent'->>'accepted' = 'true'
  AND l.celular ~ '^[0-9]{10}$'
  AND NOT EXISTS (SELECT 1 FROM no_llamar x
    WHERE x.tel_hash = encode(sha256(convert_to(l.celular, 'UTF8')), 'hex'))
  AND NOT EXISTS (SELECT 1 FROM leads o WHERE o.celular = l.celular
    AND o.id <> l.id AND o.cc_estado = 'exportado' AND o.cc_bloqueo >= now())
  AND NOT EXISTS (SELECT 1 FROM calls c JOIN leads o ON o.id = c.lead_id
    WHERE o.celular = l.celular AND (o.id = l.id OR c.at > now() - make_interval(hours => $2::int)))`;

// Recheck the reservation on UPDATE. Concurrent ticks contend for the same first row.
// NULL next due date prevents a blind retry after a timeout or missing outcome.
const claim = `UPDATE leads l SET cc_estado='exportado', cc_proximo=NULL,
    cc_bloqueo=now()+make_interval(hours => $3::int), cc_resultado='ft_pending'
  WHERE l.id = (SELECT l.id FROM leads l WHERE ${eligible} ORDER BY l.cc_proximo,l.id LIMIT 1)
    AND ${eligible}
  RETURNING l.id, l.celular, l.data->'contact'->>'nombres' AS nombre`;

export async function dispatch(q, env = process.env, send = fetch) {
  const { FT_MODE: mode, FT_START_AT: start, FT_FLOW_ID: flow, FT_API_KEY: key } = env;
  if (!['preview','live'].includes(mode)) return 'disabled';
  const pause = Number(env.CC_PAUSA_HORAS || 12);
  const hold = Number(env.CC_BLOQUEO_HORAS || 24);
  if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/.test(start || '') ||
      !Number.isFinite(Date.parse(start)) || !Number.isInteger(pause) || pause < 0 ||
      !Number.isInteger(hold) || hold < 1) return 'invalid_config';
  if (mode === 'preview') {
    const [r] = await q(`SELECT count(*)::int AS n FROM leads l WHERE ${eligible}`, [start,pause]);
    return 'eligible_rows=' + r.n;
  }
  if (!key?.trim() || !/^[A-Za-z0-9_-]+$/.test(flow || '')) return 'invalid_config';
  const [row] = await q(claim, [start,pause,hold]);
  if (!row) return 'idle';
  const item = {
    object_id: row.id, timezone: 'America/Mexico_City',
    attributes: { phone: '+52' + row.celular, name: (row.nombre || '').trim().split(/\s+/)[0],
      lead_id: row.id, product: 'vexi', reason: 'ayudar_a_avanzar' }
  };
  let result = 'ft_unknown';
  try {
    const res = await send('https://portal.flametree.ai/api/v1/private/campaigns_v2/' + flow + '/participants', {
      method: 'POST', redirect: 'error', signal: AbortSignal.timeout(8000),
      headers: { 'Content-Type': 'application/json', 'X-API-Key': key.trim() },
      body: JSON.stringify({ items: [item] })
    });
    if (res.ok) {
      const data = await res.json();
      if (data.total_records === 1 && data.uploaded_records === 1 && data.error_records === 0)
        result = 'ft_enrolled';
      else if (data.error_records === 1) result = 'ft_rejected';
    } else if ([400,401,403,404,422].includes(res.status)) result = 'ft_rejected';
  } catch { /* The server may have accepted the request. Reconcile by object_id. */ }
  // A newer postback, opt-out or result takes precedence.
  const saved = await q(`UPDATE leads SET cc_resultado=$2::text
    WHERE id=$1 AND cc_estado='exportado' AND cc_motivo='ayudar_a_avanzar'
    AND cc_resultado='ft_pending' AND cc_proximo IS NULL RETURNING id`, [row.id,result]);
  return saved.length ? result : 'state_changed';
}

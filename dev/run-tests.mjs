// End-to-end tests of the Netlify functions against the Vexi mock (node run-tests.mjs).
import fs from "node:fs";
import path from "node:path";
import assert from "node:assert/strict";
import { startMock } from "./mock-vexi.mjs";

import { startDb } from "./test-db.mjs";
const db = await startDb();
const mock = await startMock();
Object.assign(process.env, {
  VEXI_API_BASE: mock.base, VEXI_API_TOKEN: "test-token", POSTBACK_SECRET: "s3cret",
  VEXI_TIMEOUT_MS: "1500", RATE_LIMIT_PER_HOUR: "50", VEXI_REJECT_EVENTS: "40,99",
});

const FN = "../netlify";
const { CONFIG } = await import(`${FN}/lib/config.mjs`);
const { checkDigit } = await import(`${FN}/lib/curp.mjs`);
const { HEADERS, leadToRow, nextAction } = await import(`${FN}/lib/sheets.mjs`);
const lead = (await import(`${FN}/functions/lead.mjs`)).default;
const solicitud = (await import(`${FN}/functions/solicitud.mjs`)).default;
const postback = (await import(`${FN}/functions/postback.mjs`)).default;
// The site ships Vexi's short form while the API keys are pending (manifest.mjs). Most checks below cover the full
// two-step form that comes back with the API, so it is switched on here; the short form has its own check at the end.
const { MANIFEST } = await import(`${FN}/lib/providers/manifest.mjs`);
const SHIPPED_VEXI = { ...MANIFEST.vexi };
Object.assign(MANIFEST.vexi, { paso2: ["curp", "cp"], pregunta_rechazo: true });

const pending = [];
const ctx = { ip: "200.1.2.3", waitUntil: (p) => pending.push(p) };
async function call(fn, { method = "POST", url = "https://landing.test/api/x", body, headers = {} } = {}) {
  const res = await fn(new Request(url, { method, headers: { "content-type": "application/json", ...headers }, body: body ? JSON.stringify(body) : undefined }), ctx);
  await Promise.all(pending.splice(0));
  return { status: res.status, body: await res.json() };
}
const readLead = (id) => db.lead(id);
const rowsStored = async () => Number((await db.one("SELECT (SELECT count(*) FROM leads) + (SELECT count(*) FROM lookups) + (SELECT count(*) FROM orphan_events) AS n")).n);
const curp = (base17) => base17 + checkDigit(base17);
const ADULT = curp("GOMA900215MDFRRN0");   // 1990-02-15, mujer, CDMX
const MINOR = curp("PERJ100101HJCRRNA");   // 2010-01-01
const BADDV = ADULT.slice(0, 17) + ((Number(ADULT[17]) + 1) % 10);

const S = (b) => ({ ofertas: "si", ...b }); // step-2 body with the explicit answer (default "Sí")
const col = (l, name) => leadToRow(l)[HEADERS.indexOf(name)];
let clk = 0;
const step1 = (over = {}) => ({
  nombres: "Ana María", ap_paterno: "Gómez", ap_materno: "Ramírez", celular: "+52 55 1234 5678",
  email: "ana.gomez@test.mx", consent: true, t_ms: 9000,
  attribution: { clickid: `CLK-${++clk}`, pid: "pub77", utm_campaign: "vx_test", utm_content: "vx_a_primera_1080x1080_v1", ang: "a" },
  ...over,
});

let n = 0; const ok = (name) => console.log(`  ✓ ${++n}. ${name}`);
console.log("Vexi landing functions — e2e against mock built from documentacion (1).yaml\n");

// 1. Step 1 happy path
let r = await call(lead, { body: step1() });
assert.equal(r.status, 200); const L1 = r.body.lead_id;
let saved = (await readLead(L1));
assert.equal(saved.status, "paso1"); assert.equal(saved.contact.celular, "5512345678");
assert.equal(saved.contact.primer_nombre, "Ana"); assert.equal(saved.contact.segundo_nombre, "María");
assert.equal(saved.consent.accepted, true); assert.equal(saved.consent.marketing, null); assert.equal(saved.consent.version, "2026-12-v5");
assert.equal(col(saved, "ofertas_otros"), ""); assert.equal(col(saved, "accion"), "llamar: ayudar a terminar la solicitud");
ok("paso 1: lead guardado, celular normalizado (+52 → 10 dígitos), nombres separados; otras ofertas aún sin preguntar");
r = await call(lead, { body: step1({ email: "viejo@test.mx", consent_marketing: true, consent_marketing_mode: "preseleccionada" }) });
assert.equal((await readLead(r.body.lead_id)).consent.marketing, null);
ok("paso 1 ignora cualquier «otras ofertas» enviado ahí: el permiso solo sale de la pregunta explícita del paso 2");

// 2. Step 1 validation
r = await call(lead, { body: step1({ celular: "123", email: "x@", consent: false, nombres: "" }) });
assert.equal(r.status, 400); assert.deepEqual(Object.keys(r.body.fields).sort(), ["celular", "consent", "email", "nombres"]);
ok("paso 1: errores por campo (celular, correo, nombre, consentimiento)");

// 3. Honeypot
const before = await rowsStored();
r = await call(lead, { body: step1({ website: "http://spam", email: "bot@test.mx" }) });
assert.equal(r.status, 200); assert.equal(await rowsStored(), before);
ok("bots: honeypot responde ok y no guarda nada");

// 4a. Step 2 without the answer (or with anything other than si/no) → 400, nothing sent to Vexi
let postsBefore = mock.state.posts.length;
r = await call(solicitud, { body: { lead_id: L1, curp: ADULT, cp: "06700" } });
assert.equal(r.status, 400); assert.deepEqual(Object.keys(r.body.fields), ["ofertas"]); assert.match(r.body.fields.ofertas, /Elige una opción/);
r = await call(solicitud, { body: { lead_id: L1, curp: ADULT, cp: "06700", ofertas: "true" } });
assert.equal(r.status, 400); assert.equal(mock.state.posts.length, postsBefore); assert.equal((await readLead(L1)).consent.marketing, null);
ok("paso 2: la pregunta «¿te llamamos si Vexi no te aprueba?» es obligatoria (sí/no, nada preseleccionado); sin respuesta no se envía nada");

// 4. Step 2 → Vexi pre-solicitud
r = await call(solicitud, { body: S({ lead_id: L1, curp: ADULT.toLowerCase(), cp: "06700" }) });
assert.equal(r.status, 200); assert.equal(r.body.api, true);
assert.match(r.body.redirect, /^https:\/\/solicitud-qa\.intravexi\.mx\?email=ana\.gomez@test\.mx$/);
assert.equal(mock.state.problems.length, 0, JSON.stringify(mock.state.problems));
const P = mock.state.posts.at(-1);
assert.equal(P.cod_ref, 508449); assert.equal(P.id_afiliado_env, (await readLead(L1)).attribution.clickid); assert.ok(!("visible" in P));
assert.deepEqual(P.telefono, { celular: "5512345678", lada: "52" }); assert.deepEqual(P.direccion, { cp: "06700" });
assert.equal(P.prospecto.fecha_nac, "1990-02-15"); assert.equal(P.prospecto.genero, "2"); assert.equal(P.prospecto.CURP, ADULT);
assert.equal(P.prospecto.RFC, ADULT.slice(0, 10)); assert.equal(P.prospecto.id_entidad_nac, 7);
assert.equal(P.prospecto.id_nacionalidad, 1); assert.equal(P.prospecto.id_pais_nacimiento, 1);
assert.match(P.fecha_hora_envio, /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d-06:00$/);
saved = (await readLead(L1)); assert.equal(saved.status, "enviado"); assert.ok(saved.ext.id && saved.ext.url);
assert.equal(saved.consent.marketing, true); assert.equal(saved.consent.marketing_mode, "pregunta_explicita");
assert.equal(saved.consent.marketing_scope, "solo_si_rechazo"); assert.ok(saved.consent.marketing_at);
assert.equal(col(saved, "ofertas_otros"), "sí, si Vexi rechaza"); assert.equal(col(saved, "accion"), "esperar 2 h; si no hay avance en Vexi, llamar para ayudar");
ok("paso 2: pre-solicitud válida según el YAML de Vexi (sin campos extra, sin 'visible'), url devuelta");
ok("datos derivados de la CURP: fecha_nac, genero, RFC10, entidad (CDMX→7), nacionalidad, país");

// 5. Idempotent
const posts = mock.state.posts.length;
r = await call(solicitud, { body: S({ lead_id: L1, curp: ADULT, cp: "06700" }) });
assert.equal(r.body.repeat, true); assert.equal(mock.state.posts.length, posts);
ok("doble clic: misma url, no se crea otra pre-solicitud");

// 6. Same email again → new lead linked, reuses link, no new POST
r = await call(lead, { body: step1({ celular: "5598765432" }) });
const L2 = r.body.lead_id; assert.notEqual(L2, L1); assert.equal((await readLead(L2)).repeat_of, L1);
assert.equal((await readLead(L1)).contact.celular, "5512345678");
r = await call(solicitud, { body: S({ lead_id: L2, curp: ADULT, cp: "06700" }) });
assert.equal(r.body.repeat, true); assert.equal(mock.state.posts.length, posts); assert.equal((await readLead(L2)).status, "duplicado");
ok("mismo correo otra vez: lead nuevo enlazado, el original no se sobrescribe, sin duplicar en Vexi");

// 7–8. CURP errors
r = await call(lead, { body: step1({ email: "otro@test.mx" }) }); const L3 = r.body.lead_id;
r = await call(solicitud, { body: S({ lead_id: L3, curp: BADDV, cp: "06700" }) });
assert.equal(r.status, 400); assert.match(r.body.fields.curp, /error de captura/);
r = await call(solicitud, { body: S({ lead_id: L3, curp: MINOR, cp: "44100" }) });
assert.equal(r.status, 400); assert.match(r.body.fields.curp, /mayor de 18/);
r = await call(solicitud, { body: S({ lead_id: L3, curp: ADULT, cp: "123" }) });
assert.equal(r.status, 400); assert.ok(r.body.fields.cp);
ok("CURP con dígito verificador incorrecto, menor de edad y CP inválido: rechazados antes de llamar a Vexi");

// 9. Same CURP, other email → flagged, never gets the other person's link
r = await call(solicitud, { body: S({ lead_id: L3, curp: ADULT, cp: "06700" }) });
const s3 = (await readLead(L3)); assert.equal(s3.possible_duplicate_of, L1); assert.doesNotMatch(r.body.redirect, /ana\.gomez/);
ok("misma CURP con otro correo: se marca posible duplicado, no se expone la url del otro");

// 10. Vexi business error → fallback tracking link
r = await call(lead, { body: step1({ email: "rechazo@test.mx" }) }); const L4 = r.body.lead_id;
r = await call(solicitud, { body: S({ lead_id: L4, curp: curp("LOPE850710HJCPRD0"), cp: "44100" }) });
assert.equal(r.status, 200); assert.equal(r.body.api, false);
assert.match(r.body.redirect, new RegExp(`^https://www\\.vexi\\.mx/\\?codRef=508449.*trackid=${(await readLead(L4)).attribution.clickid}.*pub_id=pub77`));
assert.equal((await readLead(L4)).status, "error_api"); assert.equal((await readLead(L4)).error.status, 422);
ok("Vexi responde error: el usuario sigue por el link de tracking (trackid/pub_id), lead queda 'error_api'");

// 11. Vexi down
const realBase = CONFIG.vexiBase; CONFIG.vexiBase = "http://127.0.0.1:9";
r = await call(lead, { body: step1({ email: "caida@test.mx" }) }); const L5 = r.body.lead_id;
r = await call(solicitud, { body: S({ lead_id: L5, curp: curp("MARL920303MMCRRS0"), cp: "50000" }) });
assert.equal(r.body.api, false); assert.equal((await readLead(L5)).status, "error_api"); assert.equal((await readLead(L5)).error.status, 0);
CONFIG.vexiBase = realBase;
ok("Vexi caído: no se pierde el lead, redirección de respaldo");

// 12. Catalogs down → still sends, without catalog ids
mock.state.catalogsDown = true;
const mod = await import(`${FN}/lib/vexi.mjs`);
r = await call(lead, { body: step1({ email: "sincat@test.mx", attribution: {} }) }); const L6 = r.body.lead_id;
// new module instance cache is warm from test 4 → clear by reimport with cache-busting query
const fresh = await import(`${FN}/lib/vexi.mjs?nocache=1`);
const payload = fresh.buildPresolicitud({ ...(await readLead(L6)), identity: { curp: ADULT, cp: "06700", fecha_nac: "1990-02-15", sex: "M", state: "DF" } }, await fresh.getCatalogs());
assert.ok(!("genero" in payload.prospecto) && !("id_entidad_nac" in payload.prospecto)); assert.equal(payload.id_afiliado_env, L6);
mock.state.catalogsDown = false; void mod;
ok("catálogos caídos: se envía igual, sin ids de catálogo; sin clickid → id_afiliado_env = lead_id");

// 13. No API configured → pendiente_api
const realTok = CONFIG.vexiToken; CONFIG.vexiToken = "";
r = await call(solicitud, { body: S({ lead_id: L6, curp: curp("SANC880808HDFNRR0"), cp: "06700" }) });
assert.equal(r.body.api, false); assert.equal((await readLead(L6)).status, "pendiente_api"); CONFIG.vexiToken = realTok;
ok("sin token de Vexi todavía: lead guardado 'pendiente_api', usuario va por tracking link");

// 13b. Vexi declines → "rechazado"; the sheet says whether the call center may offer other options
r = await call(lead, { body: step1({ email: "dijo.si@test.mx" }) }); const RS = r.body.lead_id;
await call(solicitud, { body: S({ lead_id: RS, curp: curp("NUSA930101MDFXXL0"), cp: "06700" }) });
r = await call(lead, { body: step1({ email: "dijo.no@test.mx" }) }); const RN = r.body.lead_id;
await call(solicitud, { body: S({ lead_id: RN, curp: curp("NUNO940202HDFXXL0"), cp: "06700", ofertas: "no" }) });
assert.equal((await readLead(RN)).consent.marketing, false); assert.equal(col((await readLead(RN)), "ofertas_otros"), "no");
r = await call(postback, { method: "GET", url: `https://landing.test/api/postback?secret=s3cret&trackid=${(await readLead(RS)).attribution.clickid}&event=solicitud_rechazada` });
assert.equal(r.body.matched, true); assert.equal((await readLead(RS)).status, "rechazado");
assert.equal(col((await readLead(RS)), "accion"), "llamar: ofrecer otras opciones");
r = await call(postback, { method: "POST", url: "https://landing.test/api/postback?secret=s3cret", body: { _id: (await readLead(RN)).ext.id, event: "99" } });
assert.equal((await readLead(RN)).status, "rechazado"); assert.equal(col((await readLead(RN)), "accion"), "no llamar: no autorizó otras ofertas");
ok("rechazo de Vexi (por nombre del evento o por código en VEXI_REJECT_EVENTS): con «Sí» → «llamar: ofrecer otras opciones»; con «No» → «no llamar»");

// 13c. Vexi event catalog (Webhook Integration, Sep 2026): 10 iniciada → 20 completada → 40 aprobada → 80 activación.
// 40 is an approval even though VEXI_REJECT_EVENTS lists it; a late 10 never moves the lead back.
r = await call(lead, { body: step1({ email: "catalogo@test.mx" }) }); const RC = r.body.lead_id;
await call(solicitud, { body: S({ lead_id: RC, curp: curp("CATA950505HDFXXL0"), cp: "06700" }) });
const pb = async (code) => call(postback, { method: "GET", url: `https://landing.test/api/postback?secret=s3cret&fbid=777&evento=${code}&trackid=${(await readLead(RC)).attribution.clickid}` });
await pb("10"); assert.equal((await readLead(RC)).status, "iniciada"); assert.equal(col((await readLead(RC)), "accion"), "llamar: ayudar a terminar en Vexi");
await pb("20"); assert.equal((await readLead(RC)).status, "completada");
assert.equal(col((await readLead(RC)), "accion"), "esperar 24 h; si no hay aprobación, llamar para conocer la respuesta");
await pb("40"); assert.equal((await readLead(RC)).status, "aprobado");
assert.equal(col((await readLead(RC)), "accion"), "llamar: ayudar a activar la tarjeta (pago de apertura)");
assert.match(col((await readLead(RC)), "ultimo_evento"), /^40 \(aprobada, nivel Comienzos\), /);
await pb("10"); assert.equal((await readLead(RC)).status, "aprobado");
await pb("80"); assert.equal((await readLead(RC)).status, "activado"); assert.equal(col((await readLead(RC)), "accion"), "no llamar: ya es cliente de Vexi");
ok("catálogo de eventos de Vexi: 10 → «terminar en Vexi», 20 → esperar 24 h, 40 → «ayudar a activar» (nunca rechazo), 80 → activado; un evento tardío no hace retroceder el estado");

// 14. Postbacks
const C1 = (await readLead(L1)).attribution.clickid;
r = await call(postback, { method: "GET", url: `https://landing.test/api/postback?secret=bad&trackid=${C1}&event=70` });
assert.equal(r.status, 403);
r = await call(postback, { method: "GET", url: `https://landing.test/api/postback?secret=s3cret&trackid=${C1}&pub_id=pub77&event=70` });
assert.equal(r.body.matched, true); assert.equal((await readLead(L1)).status, "activado"); assert.equal((await readLead(L1)).events.at(-1).code, "70");
assert.equal(col((await readLead(L1)), "accion"), "no llamar: ya es cliente de Vexi");
await call(postback, { method: "GET", url: `https://landing.test/api/postback?secret=s3cret&trackid=${C1}&event=rechazada` });
assert.equal((await readLead(L1)).status, "activado");
r = await call(postback, { method: "GET", url: "https://landing.test/api/postback?secret=s3cret&trackid=NOPE&event=80" });
assert.equal(r.body.matched, false); assert.equal(Number((await db.one("SELECT count(*) AS n FROM orphan_events")).n), 1);
ok("postback: secreto obligatorio; evento 70 marca 'activado' (un rechazo posterior no lo deshace); trackid desconocido se guarda para conciliación");
r = await call(postback, { method: "POST", url: "https://landing.test/api/postback?secret=s3cret", body: { _id: (await readLead(L3)).ext.id, event: "80" } });
assert.equal(r.body.matched, true); assert.equal((await readLead(L3)).status, "activado");
ok("postback por POST con _id de Vexi: encuentra el lead exacto aunque no venga trackid");

// 14b. Two submissions with the same click → postback goes to the latest one sent to Vexi
r = await call(lead, { body: step1({ email: "uno@test.mx", attribution: { clickid: "SAME-CLICK", pid: "p1" } }) }); const A1 = r.body.lead_id;
await call(solicitud, { body: S({ lead_id: A1, curp: curp("ROVA950505HDFDLL0"), cp: "06700" }) });
r = await call(lead, { body: step1({ email: "dos@test.mx", attribution: { clickid: "SAME-CLICK", pid: "p1" } }) }); const A2 = r.body.lead_id;
await call(solicitud, { body: S({ lead_id: A2, curp: curp("ROVB960606MDFDLL0"), cp: "06700" }) });
r = await call(postback, { method: "GET", url: "https://landing.test/api/postback?secret=s3cret&trackid=SAME-CLICK&event=90" });
assert.equal((await readLead(A2)).status, "activado"); assert.equal((await readLead(A1)).status, "enviado");
ok("mismo clickid en dos solicitudes: el postback va a la más reciente enviada a Vexi");

// 14c. id_afiliado_env = lead_id mode
CONFIG.affiliateIdMode = "lead_id";
r = await call(lead, { body: step1({ email: "modo@test.mx" }) }); const M1 = r.body.lead_id;
await call(solicitud, { body: S({ lead_id: M1, curp: curp("TOLM870909HJCRPS0"), cp: "44100" }) });
assert.equal(mock.state.posts.at(-1).id_afiliado_env, M1); CONFIG.affiliateIdMode = "clickid";
ok("modo VEXI_AFFILIATE_ID=lead_id: se envía nuestro lead_id como id_afiliado_env");

// 15. Origin guard + rate limit
process.env.URL = "https://landing.test";
r = await call(lead, { body: step1({ email: "evil@test.mx" }), headers: { origin: "https://evil.example" } });
assert.equal(r.status, 403);
r = await call(lead, { body: step1({ email: "same@test.mx" }), headers: { origin: "https://landing.test" } });
assert.equal(r.status, 200);
CONFIG.rateLimitPerHour = 1; ctx.ip = "9.9.9.9";
await call(lead, { body: step1({ email: "rl1@test.mx" }) });
r = await call(lead, { body: step1({ email: "rl2@test.mx" }) }); assert.equal(r.status, 429);
ok("POST desde otro dominio bloqueado; límite por IP responde 429");

// 16. Sheet row shape
assert.equal(leadToRow((await readLead(L1))).length, HEADERS.length); assert.equal(HEADERS.length, 27);
assert.equal(HEADERS[2], "producto"); assert.equal(HEADERS[4], "accion"); assert.equal(HEADERS.at(-2), "ofertas_otros");
assert.equal(col((await readLead(L1)), "producto"), "vexi");
assert.equal(nextAction({ status: "error_api" }), "llamar: ayudar a terminar en Vexi");
assert.equal(nextAction({ status: "duplicado" }), "no llamar: ver la solicitud original");
ok(`fila para Google Sheets: ${HEADERS.length} columnas (A–AA) con «producto», «accion» junto al estado y «ofertas_otros»; el call center escribe desde AB`);

// 17. Product pages (/emisores/<slug>/): one step, no CURP, then the company's site
CONFIG.rateLimitPerHour = 50; ctx.ip = "200.9.9.1";
const PG = (over = {}) => ({ nombres: "Luis", ap_paterno: "Pérez", celular: "55 8765 4321", email: "luis.perez@test.mx", consent: true, t_ms: 7000,
  attribution: { utm_source: "google", landing: "https://fintienda.mx/emisores/nu/" }, ...over });
r = await call(lead, { body: PG({ producto: "nu", ofertas: true }) });
assert.equal(r.status, 200);
let G1 = (await readLead(r.body.lead_id));
assert.equal(G1.status, "redirigido"); assert.equal(G1.product, "nu"); assert.equal(G1.identity, undefined);
assert.equal(G1.consent.marketing, true); assert.equal(G1.consent.marketing_mode, "casilla_opcional");
assert.equal(col(G1, "producto"), "nu"); assert.equal(col(G1, "estado"), "redirigido"); assert.equal(col(G1, "curp"), "");
assert.equal(col(G1, "ofertas_otros"), "sí"); assert.match(col(G1, "accion"), /terminó en Nu\? si no lo aprobaron, ofrecer otras opciones/);
r = await call(lead, { body: PG({ producto: "klar", email: "luis2@test.mx" }) });
let G2 = (await readLead(r.body.lead_id));
assert.equal(G2.consent.marketing, false); assert.equal(col(G2, "ofertas_otros"), "no");
assert.match(col(G2, "accion"), /no ofrecer otros productos/);
r = await call(lead, { body: PG({ producto: "../etc/passwd" }) }); assert.equal(r.status, 400);
r = await call(lead, { body: PG({ producto: "nu", celular: "123" }) }); assert.equal(r.status, 400); assert.ok(r.body.fields.celular);
r = await call(solicitud, { body: S({ lead_id: G1.id, curp: ADULT, cp: "06700" }) }); assert.equal(r.status, 404);
assert.equal((await readLead(G1.id)).status, "redirigido");
r = await call(lead, { body: step1({ producto: "vexi", email: "vexi.explicito@test.mx", ofertas: true }) });
assert.equal((await readLead(r.body.lead_id)).status, "paso1"); assert.equal((await readLead(r.body.lead_id)).consent.marketing, null);
ok("fichas de producto: un paso sin CURP → «redirigido» con el producto; «otras opciones» solo con la casilla marcada; sin paso 2 de Vexi");

// 18. /go/<slug>/: outbound redirect through a function (lead id → Sync sub1, arm → sub2), never an open redirect
const go = (await import(`${FN}/functions/go.mjs`)).default;
const hop = async (path) => { const res = await go(new Request(`https://landing.test${path}`), ctx); await Promise.all(pending.splice(0)); return res.headers.get("location"); };
r = await call(lead, { body: PG({ producto: "credmex", email: "go1@test.mx" }) });
assert.equal(r.body.siguiente, "redirigir"); assert.equal(r.body.redirect, `/go/credmex/?l=${r.body.lead_id}&v=f`);
const GL = r.body.lead_id;
let loc = await hop(r.body.redirect);
assert.equal(loc, `https://track.s17y02n20c25.space/click?pid=455&offer_id=1386&sub1=${GL}&sub2=form`);
assert.ok((await readLead(GL)).click_at, "el clic queda anotado en el lead");
assert.equal(await hop("/go/credmex/?v=d"), "https://track.s17y02n20c25.space/click?pid=455&offer_id=1386&sub2=directo");
assert.equal(await hop("/go/credmex"), "https://track.s17y02n20c25.space/click?pid=455&offer_id=1386");
assert.equal(await hop(`/go/abea/?l=${GL}&v=f`), "https://track.s17y02n20c25.space/click?pid=455&offer_id=163&sub2=form", "lead de otro producto: no se usa");
assert.equal(await hop("/go/nu/?l=" + G1.id), "https://nubank.com.mx/credito/");
assert.equal(await hop("/go/no-existe/?url=https://evil.example"), "/");
assert.match(await hop("/go/vexi/?clickid=CK9&pid=p7&utm_campaign=vx_x&v=d"), /^https:\/\/www\.vexi\.mx\/\?codRef=508449.*utm_campaign=vx_x.*trackid=CK9&pub_id=p7$/);
ok("/go/<slug>/: sub1 = lead, sub2 = form|directo, clic anotado; sin oferta Sync → sitio de la empresa; destino solo desde las fichas");

// 19. Sync postback (Affise): conversion reported for a lead we sent with sub1
process.env.POSTBACK_SECRET_SYNC = "syncOnly1";
r = await call(postback, { method: "GET", url: `https://landing.test/api/postback/sync?secret=s3cret&sub1=${GL}&goal=1&status=1&sum=48&currency=MXN` });
assert.equal(r.status, 403, "el secreto general ya no sirve para Sync cuando tiene el suyo");
r = await call(postback, { method: "GET", url: `https://landing.test/api/postback/sync?secret=syncOnly1&sub1=${GL}&goal=1&status=2&sum=48&currency=MXN` });
assert.equal(r.body.matched, true); assert.equal((await readLead(GL)).status, "convertido");
assert.match(col((await readLead(GL)), "ultimo_evento"), /^Sync: meta 1, pendiente, pago 48 MXN, /);
assert.equal(col((await readLead(GL)), "accion"), "no llamar: meta alcanzada en Credmex");
r = await call(postback, { method: "GET", url: `https://landing.test/api/postback/sync?secret=syncOnly1&sub1=${GL}&goal=1&status=3` });
assert.equal((await readLead(GL)).status, "convertido"); assert.equal((await readLead(GL)).events.length, 2);
r = await call(postback, { method: "GET", url: "https://landing.test/api/postback/nadie?secret=s3cret" }); assert.equal(r.status, 404);
ok("postback de Sync: /api/postback/sync con su propio secreto → «convertido»; una conversión rechazada no cambia el estado");

// 20. Two writers at once: the second change is applied on top of the first, nothing is lost
const { updateLead, saveLead, purge, createLead } = await import(`${FN}/lib/store.mjs`);
let raced = false;
await updateLead(GL, async (l) => {
  if (!raced) { raced = true; const other = (await readLead(GL)); other.nota_otro = "escrito en medio"; await saveLead(other); }
  l.nota_mia = "mi cambio";
});
assert.equal((await readLead(GL)).nota_otro, "escrito en medio"); assert.equal((await readLead(GL)).nota_mia, "mi cambio");
ok("dos escrituras simultáneas del mismo lead: se reintenta sobre la copia nueva, no se pierde ninguna");

// 21. A second company's API, added without touching the functions: adapter + manifest entry
const { registerProvider } = await import(`${FN}/lib/providers/index.mjs`);
const apiCalls = [];
registerProvider("ejemplo", { productos: ["uala"], paso2: ["cp"], pregunta_rechazo: false }, {
  id: "ejemplo", configured: () => true,
  async submit(l) { apiCalls.push({ email: l.contact.email, cp: l.identity.cp, ref: l.id }); return { ok: true, ext_id: "E-" + apiCalls.length, url: "https://solicitud.ejemplo.test/continuar/" + apiCalls.length }; },
  fallbackUrl: () => "https://www.uala.mx/", outboundUrl: () => "https://www.uala.mx/",
  parseEvent: (q) => ({ ext_id: q.id, code: q.event, label: q.event, status: { approved: "aprobado", funded: "activado" }[q.event] || null, payable: q.event === "funded" }),
});
r = await call(lead, { body: PG({ producto: "uala", email: "api2@test.mx", ofertas: true }) });
assert.equal(r.body.siguiente, "paso2"); const E1 = r.body.lead_id;
assert.equal((await readLead(E1)).status, "paso1"); assert.equal((await readLead(E1)).provider, "ejemplo");
r = await call(solicitud, { body: { lead_id: E1, cp: "1" } }); assert.equal(r.status, 400); assert.ok(r.body.fields.cp); assert.equal(r.body.fields.ofertas, undefined);
r = await call(solicitud, { body: { lead_id: E1, cp: "64000" } });
assert.equal(r.body.redirect, "https://solicitud.ejemplo.test/continuar/1"); assert.equal(r.body.api, true);
assert.deepEqual(apiCalls[0], { email: "api2@test.mx", cp: "64000", ref: E1 });
assert.equal((await readLead(E1)).status, "enviado"); assert.equal((await readLead(E1)).ext.id, "E-1"); assert.equal(col((await readLead(E1)), "id_externo"), "E-1");
r = await call(postback, { method: "GET", url: "https://landing.test/api/postback/ejemplo?secret=s3cret&id=E-1&event=approved" });
assert.equal(r.body.matched, true); assert.equal((await readLead(E1)).status, "aprobado");
assert.equal(col((await readLead(E1)), "accion"), "llamar: ayudar a terminar el trámite en Ualá");
r = await call(postback, { method: "GET", url: "https://landing.test/api/postback/vexi?secret=s3cret&_id=E-1&event=80" });
assert.equal(r.body.matched, false, "el id de una empresa no se confunde con el de otra");
registerProvider("directo", { productos: ["stori"] }, { id: "directo", configured: () => true,
  submit: async () => ({ ok: true, ext_id: "D-1", url: "https://stori.ejemplo.test/ok" }), fallbackUrl: () => "https://www.storicard.com/", outboundUrl: () => "https://www.storicard.com/" });
r = await call(lead, { body: PG({ producto: "stori", email: "api3@test.mx" }) });
assert.equal(r.body.siguiente, "redirigir"); assert.equal(r.body.redirect, "https://stori.ejemplo.test/ok"); assert.equal((await readLead(r.body.lead_id)).status, "enviado");
ok("segunda integración (API de otra empresa): adaptador + manifiesto; paso 2 con sus campos, postback propio, API de un solo paso");

// 22. Retention: leads untouched for more than 12 months are deleted with their lookups; recent ones stay
const old = { id: "00000000-0000-4000-8000-000000000001", created_at: "2025-06-01T12:00:00.000Z", status: "redirigido", product: "nu", provider: "redirect",
  contact: { nombres: "Vieja", ap_paterno: "Solicitud", celular: "5500001111", email: "vieja@test.mx" }, consent: { accepted: true }, attribution: {}, events: [] };
await createLead(old);
await db.pool.query("UPDATE leads SET updated_at = '2025-06-02T12:00:00Z' WHERE id = $1", [old.id]);
const { setIndex, findByIndex } = await import(`${FN}/lib/store.mjs`);
await setIndex("email", "vieja@test.mx", old.id);
const gone = [];
const pr = await purge({ months: 12, onDelete: (l) => gone.push(l.id) });
assert.equal(pr.leads, 1); assert.deepEqual(gone, [old.id]); assert.equal(await readLead(old.id), undefined);
assert.equal(await findByIndex("email", "vieja@test.mx"), null); assert.ok((await readLead(L1)), "los leads recientes siguen ahí");
ok("retención: lead sin cambios en más de 12 meses → borrado con sus índices; se avisa para limpiar la hoja");

// ---- Call center (queue in Postgres; FlameReach works with CSV lists, any other platform with the JSON API) ----
const { takeQueue, registerCall, summary } = await import(`${FN}/lib/callcenter.mjs`);
const { normalizeResult, afterCall, importRows, parseCsv } = await import(`${FN}/lib/llamadas.mjs`);
const ccCola = (await import(`${FN}/functions/cc-cola.mjs`)).default;
const ccRes = (await import(`${FN}/functions/cc-resultado.mjs`)).default;
const cc = (id) => db.one("SELECT cc_motivo, cc_estado, cc_intentos, cc_proximo, cc_bloqueo, cc_resultado, updated_at FROM leads WHERE id = $1", [id]);
const later = (min) => new Date(Date.now() + min * 60000);
const near = (date, min) => Math.abs(new Date(date).getTime() - later(min).getTime()) < 90000;
await db.pool.query("UPDATE leads SET cc_estado = 'hecho' WHERE cc_estado IS NOT NULL"); // park the leads of the tests above

// 30. Who gets into the queue, and when
r = await call(lead, { body: step1({ email: "cola1@test.mx", celular: "5511110001" }) }); const Q1 = r.body.lead_id;
r = await call(lead, { body: step1({ email: "cola2@test.mx", celular: "5511110002" }) }); const Q2 = r.body.lead_id;
r = await call(lead, { body: PG({ producto: "credmex", email: "cola3@test.mx", celular: "5511110003" }) }); const Q3 = r.body.lead_id;
let s1 = await cc(Q1);
assert.equal(s1.cc_estado, "pendiente"); assert.equal(s1.cc_motivo, "terminar_solicitud"); assert.ok(near(s1.cc_proximo, 20));
assert.equal((await cc(Q3)).cc_estado, null, "producto sin API: no hay con qué ayudar por teléfono");
assert.equal((await takeQueue({})).length, 0, "nadie antes de sus 20 minutos");
assert.deepEqual((await takeQueue({ ahora: later(30), reservar: false })).map((x) => x.lead_id).sort(), [Q1, Q2].sort());
const [ta, tb] = await Promise.all([takeQueue({ ahora: later(30), limite: 1 }), takeQueue({ ahora: later(30), limite: 1 })]);
assert.equal(ta.length + tb.length, 2); assert.notEqual(ta[0].lead_id, tb[0].lead_id);
assert.equal((await takeQueue({ ahora: later(30) })).length, 0); assert.equal((await cc(Q1)).cc_estado, "exportado");
assert.equal(ta[0].telefono.startsWith("+5255"), true); assert.match(ta[0].motivo_texto, /terminar la solicitud de Vexi/);
assert.equal((await takeQueue({ ahora: later(30 + 25 * 60) })).length, 2, "si la plataforma no reporta en 24 h, vuelven a la cola");
assert.equal((await cc(Q1)).cc_intentos, 1, "una entrega sin resultado cuenta como intento");
await db.pool.query("UPDATE leads SET cc_intentos = 0 WHERE id = ANY($1)", [[Q1, Q2]]); // the next block counts retries from zero
ok("cola de llamadas: entra quien dejó el paso 1 (a los 20 min), no los productos sin API; cada persona se entrega a un solo llamador; sin reporte en 24 h vuelve (y cuenta como intento)");

// 31. Results: retries, promise, done, do-not-call
let rc = await registerCall({ lead_id: Q1, resultado: "No answer", duracion_s: "0" });
assert.equal(rc.resultado, "no_contesta"); s1 = await cc(Q1);
assert.equal(s1.cc_estado, "pendiente"); assert.equal(s1.cc_intentos, 1); assert.ok(near(s1.cc_proximo, 240)); assert.equal(s1.cc_bloqueo, null);
await registerCall({ lead_id: Q1, resultado: "buzón" }); await registerCall({ lead_id: Q1, resultado: "busy" });
assert.equal((await cc(Q1)).cc_estado, "pendiente"); assert.ok(near((await cc(Q1)).cc_proximo, 2880));
await registerCall({ lead_id: Q1, resultado: "no_contesta" });
assert.equal((await cc(Q1)).cc_estado, "agotado"); assert.equal((await cc(Q1)).cc_intentos, 4);
assert.equal(Number((await db.one("SELECT count(*) AS n FROM calls WHERE lead_id = $1", [Q1])).n), 4);
// the person finishes step 2 on their own → a new reason, a clean counter
r = await call(solicitud, { body: S({ lead_id: Q1, curp: curp("LOPC920310HDFPRR0"), cp: "03100" }) }); assert.equal(r.status, 200);
s1 = await cc(Q1); assert.equal(s1.cc_motivo, "ayudar_a_avanzar"); assert.equal(s1.cc_estado, "pendiente"); assert.equal(s1.cc_intentos, 0); assert.ok(near(s1.cc_proximo, 120));
const Q1click = (await readLead(Q1)).attribution.clickid;
r = await call(postback, { method: "GET", url: `https://landing.test/api/postback?secret=s3cret&evento=30&trackid=${Q1click}` }); assert.equal(r.body.matched, true);
s1 = await cc(Q1); assert.equal((await readLead(Q1)).status, "aprobado"); assert.equal(s1.cc_motivo, "activar_tarjeta"); assert.ok(near(s1.cc_proximo, 5));
const first = (await takeQueue({ ahora: later(60 * 26) }))[0]; assert.equal(first.lead_id, Q1, "los aprobados van primero"); assert.match(first.motivo_texto, /activar la tarjeta Vexi/);
rc = await registerCall({ lead_id: Q1, resultado: "PTP", fecha_promesa: "2027-01-15", notas: "paga el viernes" });
assert.equal(rc.resultado, "promesa"); assert.equal(rc.proximo, "2027-01-16T16:00:00.000Z"); assert.equal((await cc(Q1)).cc_estado, "pendiente");
rc = await registerCall({ telefono: "+52 55 1111 0001", resultado: "Reported as paid" });
assert.equal(rc.lead_id, Q1, "sin lead_id se busca por teléfono"); assert.equal((await cc(Q1)).cc_estado, "hecho");
r = await call(postback, { method: "GET", url: `https://landing.test/api/postback?secret=s3cret&evento=80&trackid=${Q1click}` });
assert.equal((await readLead(Q1)).status, "activado"); assert.equal((await cc(Q1)).cc_estado, null, "ya es cliente: sale de la cola");
rc = await registerCall({ lead_id: Q2, resultado: "do not call" });
assert.equal((await cc(Q2)).cc_estado, "no_llamar"); assert.equal((await readLead(Q2)).consent.marketing, false);
r = await call(solicitud, { body: S({ lead_id: Q2, curp: curp("MARL880712MDFRZS0"), cp: "03100" }) });
assert.equal((await readLead(Q2)).status, "enviado"); assert.equal((await cc(Q2)).cc_estado, "no_llamar", "pidió no recibir llamadas: ningún cambio posterior lo devuelve a la cola");
assert.equal((await takeQueue({ ahora: later(60 * 24 * 30) })).some((x) => x.lead_id === Q2), false);
assert.equal((await registerCall({ lead_id: "no-existe", resultado: "contactado" })).ok, false);
ok("resultados: sin respuesta → 3 reintentos (4 h, 1 día, 2 días) y «agotado»; nuevo estado → nuevo motivo; aprobados primero; promesa → llamada al día siguiente de la fecha; pagó → fuera; «no llamar» es definitivo");

// 32. Words of the platforms → our results
const words = { "Promise to pay": "promesa", "promesa de pago": "promesa", "Reported as paid": "pagado", "Passed to your team": "humano", "Unanswered": "no_contesta",
  "Not paid yet": "contactado", "Wrong number": "numero_equivocado", "Voicemail": "buzon", "Call back later": "reagendar", "No le interesa": "no_interesa",
  "Answered": "contactado", "no_llamar": "no_llamar", "": "otro", "algo raro": "otro" };
for (const [w, exp] of Object.entries(words)) assert.equal(normalizeResult(w), exp, w);
assert.equal(afterCall({ resultado: "otro" }).estado, "humano");
assert.deepEqual(parseCsv('a;b\n"x;1";"dice ""hola"""\n\n'), [["a", "b"], ["x;1", 'dice "hola"']]);
ok("resultados en inglés o español de las plataformas de llamadas se traducen a los nuestros; lo desconocido pasa a revisión de una persona");

// 33. The two addresses: token, CSV out (the list for FlameReach), CSV in (its outcome file)
const ccCall = async (fn, { method = "GET", url, token, body, type } = {}) => {
  const res = await fn(new Request(url, { method, headers: { ...(token ? { authorization: `Bearer ${token}` } : {}), ...(type ? { "content-type": type } : {}) }, body }), ctx);
  await Promise.all(pending.splice(0));
  return { status: res.status, type: res.headers.get("content-type") || "", text: await res.text() };
};
const COLA = "https://landing.test/api/cc/cola", RES = "https://landing.test/api/cc/resultado";
assert.equal((await ccCall(ccCola, { url: COLA, token: "x" })).status, 503, "sin CC_TOKEN configurado no se entrega nada");
process.env.CC_TOKEN = "tok-de-prueba-0123456789";
assert.equal((await ccCall(ccCola, { url: COLA })).status, 403); assert.equal((await ccCall(ccCola, { url: COLA, token: "otro" })).status, 403);
assert.equal((await ccCall(ccRes, { method: "POST", url: RES, token: "otro", body: "{}", type: "application/json" })).status, 403);
r = await call(lead, { body: step1({ email: "cola4@test.mx", celular: "5511110004" }) }); const Q4 = r.body.lead_id; assert.ok(Q4, JSON.stringify(r.body));
await db.pool.query(`UPDATE leads SET data = jsonb_set(data, '{contact,nombres}', to_jsonb('José, "Pepe"'::text)) WHERE id = $1`, [Q4]); // a name that needs CSV quoting
r = await call(lead, { body: step1({ email: "cola5@test.mx", celular: "5511110005" }) }); const Q5 = r.body.lead_id;
await db.pool.query("UPDATE leads SET cc_proximo = now() - interval '1 minute' WHERE id = ANY($1)", [[Q4, Q5]]);
let out = await ccCall(ccCola, { url: COLA + "?formato=csv", token: process.env.CC_TOKEN });
assert.equal(out.status, 200); assert.match(out.type, /text\/csv/);
const csvOut = parseCsv(out.text);
assert.deepEqual(csvOut[0], ["phone", "name", "amount", "due_date", "lead_id", "product", "reason", "attempts", "link"]);
const rowQ4 = csvOut.find((x) => x[4] === Q4); assert.equal(rowQ4[0], "+525511110004"); assert.equal(rowQ4[1], 'José, "Pepe" Gómez'); assert.equal(rowQ4[5], "vexi");
assert.equal(JSON.parse((await ccCall(ccCola, { url: COLA, token: process.env.CC_TOKEN })).text).total, 0, "ya entregados");
const outcome = 'Phone,Customer name,Outcome,Promise date,Call duration,Summary\r\n+525511110004,José,Promise to pay,2027-02-01,95,"Dijo que paga el lunes, pidió el enlace"\r\n5511110005,Ana,No answer,,0,\r\n+525599999999,Nadie,Answered,,10,\r\n';
out = await ccCall(ccRes, { method: "POST", url: RES, token: process.env.CC_TOKEN, body: outcome, type: "text/csv" });
const imp = JSON.parse(out.text);
assert.equal(imp.recibidos, 3); assert.equal(imp.registrados, 2); assert.equal(imp.sin_lead, 1); assert.deepEqual(imp.por_resultado, { promesa: 1, no_contesta: 1 });
const callQ4 = await db.one("SELECT * FROM calls WHERE lead_id = $1", [Q4]);
assert.equal(callQ4.origen, "csv"); assert.equal(callQ4.duracion_s, 95); assert.match(callQ4.notas, /paga el lunes/); assert.equal(callQ4.resultado_original, "Promise to pay");
assert.equal((await cc(Q5)).cc_intentos, 1); assert.equal((await cc(Q5)).cc_estado, "pendiente");
out = await ccCall(ccRes, { method: "POST", url: RES, token: process.env.CC_TOKEN, type: "application/json",
  body: JSON.stringify([{ lead_id: Q5, resultado: "contactado", notas: "terminó solo" }, { resultado: "contactado" }]) });
assert.equal(JSON.parse(out.text).registrados, 1); assert.equal(JSON.parse(out.text).errores.length, 1); assert.equal((await cc(Q5)).cc_estado, "hecho");
const sum = JSON.parse((await ccCall(ccCola, { url: COLA + "?formato=resumen", token: process.env.CC_TOKEN })).text);
assert.ok(sum.por_estado.some((x) => x.estado === "no_llamar" && x.n === 1)); assert.equal(typeof sum.listos_para_llamar, "number");
ok("API del colcentro: sin token nada; lista en CSV (teléfono +52, nombre, motivo) y en JSON; el archivo de resultados de la plataforma entra tal cual (por teléfono o lead_id)");

// 34. A call is a contact: the 12 months of the privacy notice count from the last one
await db.pool.query("UPDATE leads SET updated_at = '2025-01-01T00:00:00Z' WHERE id = $1", [Q5]);
await registerCall({ lead_id: Q5, resultado: "contactado" });
assert.ok(new Date((await cc(Q5)).updated_at) > new Date(Date.now() - 60000)); assert.ok(new Date((await readLead(Q5)).updated_at) > new Date(Date.now() - 60000));
ok("retención: una llamada cuenta como último contacto");

// 35. A person asks to delete their data: every lead of theirs goes, with lookups and calls
const ccDel = (await import(`${FN}/functions/cc-borrar.mjs`)).default;
const DEL = "https://landing.test/api/cc/borrar";
assert.equal((await ccCall(ccDel, { method: "POST", url: DEL, token: "otro", body: "{}", type: "application/json" })).status, 403);
assert.equal((await ccCall(ccDel, { method: "POST", url: DEL, token: process.env.CC_TOKEN, body: "{}", type: "application/json" })).status, 400);
out = await ccCall(ccDel, { method: "POST", url: DEL, token: process.env.CC_TOKEN, body: JSON.stringify({ email: "COLA4@test.mx" }), type: "application/json" });
assert.deepEqual(JSON.parse(out.text).lead_ids, [Q4]); assert.equal(await readLead(Q4), undefined);
assert.equal(Number((await db.one("SELECT (SELECT count(*) FROM calls WHERE lead_id = $1) + (SELECT count(*) FROM lookups WHERE lead_id = $1) AS n", [Q4])).n), 0);
out = await ccCall(ccDel, { method: "POST", url: DEL, token: process.env.CC_TOKEN, body: JSON.stringify({ telefono: "55 1111 0005" }), type: "application/json" });
assert.equal(JSON.parse(out.text).borrados, 1); assert.ok(await readLead(Q1), "los demás siguen ahí");
ok("derechos ARCO: borrar por correo o teléfono elimina las solicitudes de la persona con sus índices y llamadas");

// 36. One phone, one call at a time: a second application of the same person waits
const { blockPhone, isBlocked, updateLead: upd } = await import(`${FN}/lib/store.mjs`);
await db.pool.query("UPDATE leads SET cc_estado = 'hecho' WHERE cc_estado IN ('pendiente', 'exportado')");
r = await call(lead, { body: step1({ email: "dos-a@test.mx", celular: "5522220001" }) }); const D1 = r.body.lead_id;
r = await call(solicitud, { body: S({ lead_id: D1, curp: curp("DOSA900101HDFSXN0"), cp: "03100" }) }); assert.equal(r.body.api, true); // already at Vexi
r = await call(lead, { body: step1({ email: "dos-b@test.mx", celular: "55 2222 0001" }) }); const D2 = r.body.lead_id;                 // and a new form, same phone
r = await call(lead, { body: step1({ email: "dos-c@test.mx", celular: "5522220003" }) }); const D3 = r.body.lead_id;
assert.equal((await db.one("SELECT celular FROM leads WHERE id = $1", [D2])).celular, "5522220001");
assert.equal((await cc(D1)).cc_estado, "pendiente", "la solicitud que ya está en Vexi sigue en la cola");
let batch = await takeQueue({ ahora: later(130) });
assert.equal(batch.length, 2, "dos solicitudes del mismo teléfono: una sola llamada"); const dA = batch.find((x) => x.lead_id !== D3).lead_id, dB = dA === D1 ? D2 : D1;
assert.equal((await takeQueue({ ahora: later(131) })).length, 0, "mientras la primera está entregada, la segunda espera");
await registerCall({ lead_id: dA, resultado: "contactado" }, later(140));
assert.equal((await takeQueue({ ahora: later(160) })).length, 0, "recién llamada por otra solicitud: pausa");
batch = await takeQueue({ ahora: later(140 + 13 * 60) });
assert.deepEqual(batch.map((x) => x.lead_id), [dB], "pasada la pausa (12 h), la segunda solicitud entra");
ok("un teléfono, una llamada a la vez: la segunda solicitud de la misma persona espera a que termine la primera y 12 h más");

// 37. "Do not call" belongs to the phone, not to one application, and survives deleting the person's data
await registerCall({ lead_id: D3, resultado: "contactado" });
r = await call(lead, { body: step1({ email: "nl-a@test.mx", celular: "5533330001" }) }); const N1 = r.body.lead_id;
r = await call(lead, { body: step1({ email: "nl-b@test.mx", celular: "5533330001" }) }); const N2 = r.body.lead_id;
await registerCall({ lead_id: N1, resultado: "No llamar más" });
assert.equal((await cc(N1)).cc_estado, "no_llamar"); assert.equal((await cc(N2)).cc_estado, "no_llamar", "también su otra solicitud");
assert.equal((await readLead(N2)).consent.marketing, false); assert.equal(await isBlocked("+52 55 3333 0001"), true);
r = await call(lead, { body: step1({ email: "nl-c@test.mx", celular: "5533330001" }) }); const N3 = r.body.lead_id;
assert.equal((await cc(N3)).cc_estado, "no_llamar", "una solicitud nueva con ese teléfono nace fuera de la cola");
await upd(N3, (l) => { l.status = "aprobado"; }); // even an approval does not bring the phone back
assert.equal((await takeQueue({ ahora: later(60 * 24 * 40), reservar: false })).some((x) => [N1, N2, N3].includes(x.lead_id)), false);
out = await ccCall(ccDel, { method: "POST", url: DEL, token: process.env.CC_TOKEN, body: JSON.stringify({ telefono: "5533330001" }), type: "application/json" });
assert.equal(JSON.parse(out.text).borrados, 3);
r = await call(lead, { body: step1({ email: "nl-d@test.mx", celular: "5533330001" }) });
assert.equal((await cc(r.body.lead_id)).cc_estado, "no_llamar", "borrar sus datos no la devuelve a la cola");
assert.equal(Number((await db.one("SELECT count(*) AS n FROM no_llamar")).n) >= 1, true);
assert.equal(JSON.stringify(await db.one("SELECT * FROM no_llamar LIMIT 1")).includes("5533330001"), false, "en la lista solo queda la huella del teléfono");
r = await call(lead, { body: step1({ email: "nl-e@test.mx", celular: "5533330009" }) }); const N5 = r.body.lead_id;
out = await ccCall(ccDel, { method: "POST", url: DEL, token: process.env.CC_TOKEN, body: JSON.stringify({ telefono: "55 3333 0009", accion: "no_llamar" }), type: "application/json" });
assert.equal(JSON.parse(out.text).leads, 1); assert.equal((await cc(N5)).cc_estado, "no_llamar"); assert.ok(await readLead(N5), "los datos siguen: solo se dejó de llamar");
assert.equal((await ccCall(ccDel, { method: "POST", url: DEL, token: process.env.CC_TOKEN, body: JSON.stringify({ accion: "no_llamar", telefono: "123" }), type: "application/json" })).status, 400);
ok("«no llamar» vale para el teléfono: saca todas sus solicitudes, las nuevas nacen fuera de la cola, sobrevive al borrado de datos (solo queda la huella) y se puede pedir a mano");

// 38. The same outcome file twice: counted once. Two rows of one person: in order.
await db.pool.query("UPDATE leads SET cc_estado = 'hecho' WHERE cc_estado IN ('pendiente', 'exportado')");
r = await call(lead, { body: step1({ email: "rep-a@test.mx", celular: "5544440001" }) }); const R1 = r.body.lead_id;
r = await call(lead, { body: step1({ email: "rep-b@test.mx", celular: "5544440002" }) }); const R2 = r.body.lead_id;
await takeQueue({ ahora: later(30) });
const file2 = 'phone,outcome,summary\r\n+525544440001,No answer,\r\n+525544440001,Promise to pay,"segunda llamada,\nen dos líneas"\r\n+525544440002,Voicemail,\r\n';
let imp2 = JSON.parse((await ccCall(ccRes, { method: "POST", url: RES, token: process.env.CC_TOKEN, body: file2, type: "text/csv" })).text);
assert.equal(imp2.registrados, 3); assert.equal(imp2.duplicados, 0);
assert.equal((await cc(R1)).cc_intentos, 2); assert.equal((await cc(R1)).cc_resultado, "promesa", "las dos filas de una persona, en su orden");
const before2 = JSON.stringify([await cc(R1), await cc(R2)]);
imp2 = JSON.parse((await ccCall(ccRes, { method: "POST", url: RES, token: process.env.CC_TOKEN, body: file2, type: "text/csv" })).text);
assert.equal(imp2.registrados, 0); assert.equal(imp2.duplicados, 3); assert.equal(JSON.stringify([await cc(R1), await cc(R2)]), before2, "subir el mismo archivo otra vez no cambia nada");
assert.equal(Number((await db.one("SELECT count(*) AS n FROM calls WHERE lead_id = ANY($1)", [[R1, R2]])).n), 3);
const twice = [{ lead_id: R2, resultado: "contactado", clave: "call-777" }];
assert.equal(JSON.parse((await ccCall(ccRes, { method: "POST", url: RES, token: process.env.CC_TOKEN, body: JSON.stringify(twice), type: "application/json" })).text).registrados, 1);
assert.equal(JSON.parse((await ccCall(ccRes, { method: "POST", url: RES, token: process.env.CC_TOKEN, body: JSON.stringify(twice), type: "application/json" })).text).duplicados, 1);
const big = "phone,outcome\r\n" + Array.from({ length: 301 }, (_, i) => `+5255${String(60000000 + i)},No answer`).join("\r\n");
out = await ccCall(ccRes, { method: "POST", url: RES, token: process.env.CC_TOKEN, body: big, type: "text/csv" });
assert.equal(out.status, 413); assert.equal(JSON.parse(out.text).max, 300);
ok("resultados: el mismo archivo dos veces cuenta una; dos filas de una persona van en orden; el id de la llamada evita repetidos por API; más de 300 filas por envío → se pide dividir");

// 39. Lists handed out again and again with no result ever: every hand-out is an attempt, and it ends
r = await call(lead, { body: step1({ email: "sinres@test.mx", celular: "5555550001" }) }); const X1 = r.body.lead_id;
let handed = 0;
for (let day = 0; day < 8; day++) handed += (await takeQueue({ ahora: later(30 + day * 25 * 60) })).filter((x) => x.lead_id === X1).length;
assert.equal(handed, 4, "CC_MAX_INTENTOS entregas como máximo si nunca llega un resultado");
const x1 = await cc(X1); assert.equal(x1.cc_estado, "agotado"); assert.equal(x1.cc_resultado, "sin_resultado"); assert.equal(x1.cc_intentos, 4);
ok("sin resultados nunca se llama para siempre: cada entrega sin respuesta cuenta y a la cuarta se detiene");

// 40. The list for the platform: phone format, and texts a spreadsheet could run as a formula
const { formatPhone, exportRow } = await import(`${FN}/lib/llamadas.mjs`);
assert.equal(formatPhone("5512345678"), "+525512345678");
process.env.CC_TEL_FORMATO = "52"; assert.equal(formatPhone("5512345678"), "525512345678");
process.env.CC_TEL_FORMATO = "10"; assert.equal(formatPhone("+52 55 1234 5678"), "5512345678"); delete process.env.CC_TEL_FORMATO;
const unsafe = exportRow({ telefono: "+525512345678", nombre: "=HYPERLINK(\"http://x\")", lead_id: "id", producto: "vexi", motivo_texto: "@algo", intentos: 0 });
assert.equal(unsafe[0], "+525512345678"); assert.equal(unsafe[1][0], "'"); assert.equal(unsafe[6], "'@algo");
assert.equal(normalizeResult("Call declined"), "no_contesta"); assert.equal(normalizeResult("Declined the offer"), "no_interesa");
ok("lista para la plataforma: formato del teléfono configurable; un texto que Excel ejecutaría como fórmula se entrega como texto");

// 41. The company's API hangs: what the person typed is already stored, they continue through the tracking link,
//     and the postback that arrives later still finds the lead
process.env.API_BUDGET_MS = "700"; CONFIG.apiBudgetMs = 700;
r = await call(lead, { body: step1({ email: "lenta@test.mx", celular: "5566660001" }) }); const H1 = r.body.lead_id;
mock.state.delayMs = 1200;
r = await call(solicitud, { body: S({ lead_id: H1, curp: ADULT, cp: "03100", ofertas: "no" }) });
mock.state.delayMs = 0;
assert.equal(r.status, 200); assert.match(r.body.redirect, /vexi\.mx.*codRef=508449/); assert.equal(r.body.api, false);
let h1 = await readLead(H1);
assert.equal(h1.status, "error_api"); assert.equal(h1.error.message, "timeout"); assert.equal(h1.identity.curp, ADULT); assert.equal(h1.consent.marketing, false);
assert.equal(h1.api_intentos, 1);
await new Promise((res) => setTimeout(res, 800)); // the mock answers after we gave up: Vexi did create the application
r = await call(postback, { method: "GET", url: `https://landing.test/api/postback?secret=s3cret&evento=10&trackid=${h1.attribution.clickid}` });
assert.equal(r.body.matched, true, "el postback encuentra el lead aunque nuestra llamada no alcanzó a terminar"); assert.equal((await readLead(H1)).status, "iniciada");
CONFIG.apiBudgetMs = 20000; delete process.env.API_BUDGET_MS;
ok("API de la empresa colgada: los datos del paso 2 ya están guardados, la persona sigue por el enlace de afiliado y el postback posterior encuentra el lead");

// 42. A postback that arrives while we are still waiting for the API answer is not overwritten by our own save
r = await call(lead, { body: step1({ email: "carrera@test.mx", celular: "5566660002" }) }); const H2 = r.body.lead_id;
const h2click = (await readLead(H2)).attribution.clickid;
mock.state.onPost = async () => { await call(postback, { method: "GET", url: `https://landing.test/api/postback?secret=s3cret&evento=10&trackid=${h2click}` }); };
r = await call(solicitud, { body: S({ lead_id: H2, curp: curp("ROSM850505HDFDNR0"), cp: "03100" }) });
mock.state.onPost = null;
let h2 = await readLead(H2);
assert.equal(r.body.api, true); assert.ok(h2.ext.url, "nuestro resultado quedó guardado");
assert.equal(h2.events.length, 1, "el evento del postback sigue ahí"); assert.equal(h2.status, "iniciada", "y el estado no retrocede a «enviado»");
ok("postback que llega antes de que guardemos la respuesta de la API: se conservan su evento y su estado");

// 43. A page that keeps re-sending step 2 after errors: the company's API is called 3 times at most
r = await call(lead, { body: step1({ email: "rechazo@test.mx", celular: "5566660003" }) }); const H3 = r.body.lead_id;
postsBefore = mock.state.posts.length;
for (let i = 0; i < 5; i++) { r = await call(solicitud, { body: S({ lead_id: H3, curp: curp("TORL910909MDFRPS0"), cp: "03100" }) }); assert.equal(r.status, 200); assert.ok(r.body.redirect); }
assert.equal(mock.state.posts.length - postsBefore, 3); assert.equal((await readLead(H3)).status, "error_api");
ok("paso 2 reenviado una y otra vez: la API de la empresa recibe 3 intentos como máximo; la persona siempre recibe un enlace para continuar");

// 44. "Is everything connected?" — the check the person who deploys runs from /admin/llamadas/
const salud = (await import(`${FN}/functions/salud.mjs`)).default;
const SAL = "https://landing.test/api/salud";
assert.equal((await ccCall(salud, { url: SAL, token: "otro" })).status, 403);
out = await ccCall(salud, { url: SAL, token: process.env.CC_TOKEN }); const sal = JSON.parse(out.text);
assert.equal(out.status, 200); assert.equal(sal.ok, true); assert.equal(sal.base.tablas, true); assert.equal(sal.ajustes.vexi_api, true); assert.equal(sal.ajustes.postback_vexi, true);
assert.equal(sal.ajustes.hoja_google, false); assert.ok(sal.tarjetas >= 10); assert.equal(/test-token|s3cret|tok-de-prueba/.test(out.text), false, "nunca devuelve un secreto");
ok("comprobación de salud: base y tablas, qué está configurado (sí/no), sin secretos; solo con el token");

// 45. A database error never carries the person's data into the logs
const { q: rawQ } = await import(`${FN}/lib/db.mjs`);
let dbErr = null; try { await rawQ("SELECT * FROM tabla_que_no_existe WHERE x = $1", ["ana.privada@test.mx"]); } catch (e) { dbErr = e; }
assert.ok(dbErr); assert.match(dbErr.message, /^db: /); assert.equal(String(dbErr.message + dbErr.stack).includes("ana.privada"), false);
ok("errores de base: el mensaje no repite la consulta ni sus valores (datos personales fuera de los registros)");

// 46. The person fills the form again: the earlier unfinished application leaves the queue, the new one carries on
await db.pool.query("UPDATE leads SET cc_estado = 'hecho' WHERE cc_estado IN ('pendiente', 'exportado')");
r = await call(lead, { body: step1({ email: "otra-vez@test.mx", celular: "5577770001" }) }); const O1 = r.body.lead_id;
r = await call(lead, { body: step1({ email: "otra-vez@test.mx", celular: "5577770001" }) }); const O2 = r.body.lead_id;
r = await call(lead, { body: step1({ email: "otro-correo@test.mx", celular: "5577770001" }) }); const O3 = r.body.lead_id;
r = await call(lead, { body: step1({ email: "otra-vez@test.mx", celular: "5577770009", producto: "credmex" }) }); // another product: untouched
assert.equal((await cc(O1)).cc_estado, "hecho"); assert.equal((await cc(O1)).cc_resultado, "reemplazado"); assert.equal((await cc(O2)).cc_estado, "hecho");
assert.equal((await cc(O3)).cc_estado, "pendiente");
batch = await takeQueue({ ahora: later(30), reservar: false });
assert.deepEqual(batch.filter((x) => [O1, O2, O3].includes(x.lead_id)).map((x) => x.lead_id), [O3], "solo la solicitud más reciente espera una llamada");
ok("formulario llenado otra vez (mismo teléfono o correo, mismo producto): las solicitudes anteriores sin terminar salen de la cola");

// 47. Every row of the call list carries the link the caller can send for that reason
process.env.SITIO_URL = "https://fintienda.mx";
const linkOf = async (id, at) => (await takeQueue({ ahora: at, reservar: false })).find((x) => x.lead_id === id)?.enlace;
assert.equal(await linkOf(O3, later(30)), "https://fintienda.mx/emisores/vexi/?utm_source=llamada&utm_medium=asistente#solicitud", "paso 1 sin terminar → nuestro formulario");
r = await call(solicitud, { body: S({ lead_id: O3, curp: curp("LOPA900101HDFPRN0"), cp: "03100", ofertas: "si" }) }); assert.equal(r.body.api, true);
const o3 = await readLead(O3);
assert.equal(await linkOf(O3, later(60 * 5)), o3.ext.url.includes("?") ? `${o3.ext.url}` : o3.ext.url, "solicitud en Vexi → su enlace de continuación");
await upd(O3, (l) => { l.status = "rechazado"; });
assert.match(await linkOf(O3, later(60 * 5)), /^https:\/\/fintienda\.mx\/\?utm_source=llamada&utm_medium=asistente&utm_campaign=otras_opciones#cuentas$/, "rechazada con permiso → nuestro catálogo");
const tok47 = CONFIG.vexiToken; CONFIG.vexiToken = "";
r = await call(lead, { body: step1({ email: "sinapi@test.mx", celular: "5577770005" }) }); const O5 = r.body.lead_id;
r = await call(solicitud, { body: S({ lead_id: O5, curp: curp("MEGA920202MDFNRN0"), cp: "03100" }) }); assert.equal(r.body.api, false);
CONFIG.vexiToken = tok47;
assert.match(await linkOf(O5, later(60 * 5)), /vexi\.mx.*codRef=508449/, "sin enlace de la empresa → el enlace de afiliado");
delete process.env.SITIO_URL;
ok("lista de llamadas: cada fila lleva el enlace que toca (nuestro formulario, la continuación en la empresa, el enlace de afiliado o el catálogo)");

// 48. Google Ads click without a lead: /go/ stores it (only where Sync reports back) and sub1 = c-<click id>
const SYNC_CREDMEX = "https://track.s17y02n20c25.space/click?pid=455&offer_id=1386";
const clickOf = async (loc) => { const m = /sub1=c-([0-9a-f-]{36})/.exec(loc || ""); return m ? (await db.pool.query("SELECT * FROM clicks WHERE id = $1", [m[1]])).rows[0] : null; };
const clicksN = async () => Number((await db.one("SELECT count(*) AS n FROM clicks")).n);
loc = await hop("/go/credmex/?v=d&gclid=Cj0KCQ_test-1");
assert.match(loc, /^https:\/\/track\.s17y02n20c25\.space\/click\?pid=455&offer_id=1386&sub1=c-[0-9a-f-]{36}&sub2=directo$/);
const K1 = await clickOf(loc);
assert.equal(K1.product, "credmex"); assert.equal(K1.gclid, "Cj0KCQ_test-1"); assert.equal(K1.gbraid, null); assert.equal(K1.converted_at, null);
const K2 = await clickOf(await hop("/go/abea/?gbraid=0AAAAA_gb&wbraid=Wb-1"));
assert.equal(K2.gbraid, "0AAAAA_gb"); assert.equal(K2.wbraid, "Wb-1"); assert.equal(K2.gclid, null);
let nClicks = await clicksN();
assert.equal(await hop("/go/credmex/?gclid=mal%3Cscript%3E"), SYNC_CREDMEX, "un gclid con otros caracteres se ignora");
assert.equal(await hop(`/go/credmex/?gclid=${"a".repeat(201)}`), SYNC_CREDMEX);
assert.equal(await hop(`/go/credmex/?l=${GL}&v=f&gclid=Gx`), `${SYNC_CREDMEX}&sub1=${GL}&sub2=form`, "con lead, el lead manda");
assert.equal(await hop("/go/nu/?gclid=Gx"), "https://nubank.com.mx/credito/", "sin enlace Sync no se guarda nada");
assert.doesNotMatch(await hop("/go/vexi/?gclid=Gx&v=d"), /sub1=/);
assert.equal(await clicksN(), nClicks);
await db.pool.query("ALTER TABLE clicks RENAME TO clicks_fuera");
const errLog = console.error; let logged = ""; console.error = (...a) => { logged += a.join(" "); };
loc = await hop("/go/credmex/?gclid=SinBase");
console.error = errLog; await db.pool.query("ALTER TABLE clicks_fuera RENAME TO clicks");
assert.match(loc, /sub1=c-[0-9a-f-]{36}/, "sin base el redirect sale igual"); assert.match(logged, /go_clic_error/); assert.equal(await clicksN(), nClicks);
ok("/go/ con gclid / gbraid / wbraid y sin lead: clic guardado con id propio, Sync recibe sub1 = c-<id>; ids inválidos, leads, ofertas sin Sync y Vexi no crean clic; sin base el redirect no falla");

// 49. Sync postbacks for a click: events, status, the approval dated once; a lead's approval is dated too
const SP = (sub1, st, extra = "") => call(postback, { method: "GET", url: `https://landing.test/api/postback/sync?secret=syncOnly1&sub1=${sub1}&goal=1&status=${st}${extra}` });
r = await SP(`c-${K1.id}`, 2, "&sum=48&currency=MXN"); assert.equal(r.body.matched, true);
let k1 = await clickOf(`sub1=c-${K1.id}`);
assert.equal(k1.status, "convertido"); assert.equal(k1.converted_at, null); assert.equal(k1.events.length, 1);
r = await SP(`c-${K1.id}`, 1, "&sum=48.50&currency=MXN"); k1 = await clickOf(`sub1=c-${K1.id}`);
assert.equal(k1.status, "aprobado"); assert.ok(k1.converted_at); assert.equal(k1.events.at(-1).approved, true);
const firstConv = k1.converted_at.toISOString();
await SP(`c-${K1.id}`, 1, "&sum=48.50"); await SP(`c-${K1.id}`, 3); k1 = await clickOf(`sub1=c-${K1.id}`);
assert.equal(k1.converted_at.toISOString(), firstConv, "la hora de conversión no se mueve"); assert.equal(k1.status, "aprobado"); assert.equal(k1.events.length, 4);
const orphans0 = Number((await db.one("SELECT count(*) AS n FROM orphan_events")).n);
r = await SP("c-00000000-0000-4000-8000-00000000dead", 1); assert.equal(r.body.matched, false);
r = await SP("c-no-es-uuid", 1); assert.equal(r.body.matched, false);
assert.equal(Number((await db.one("SELECT count(*) AS n FROM orphan_events")).n), orphans0 + 2);
r = await call(lead, { body: PG({ producto: "credmex", email: "gclid.lead@test.mx", attribution: { gclid: "LeadGclid_1", gbraid: "LeadGb", wbraid: "LeadWb", utm_source: "google" } }) });
const GQ = r.body.lead_id; assert.equal((await readLead(GQ)).attribution.gbraid, "LeadGb"); assert.equal((await readLead(GQ)).attribution.wbraid, "LeadWb");
await SP(GQ, 2); assert.equal((await readLead(GQ)).status, "convertido"); assert.equal((await readLead(GQ)).aprobado_at, undefined);
await SP(GQ, 1, "&sum=120&currency=MXN"); const gq = await readLead(GQ);
assert.ok(gq.aprobado_at); assert.equal(gq.events.at(-1).approved, true); assert.equal(gq.status, "convertido");
ok("postback de Sync con sub1 = c-<id>: evento en el clic, estatus, conversión fechada una sola vez (solo estatus 1); clic desconocido → huérfano; en un lead queda aprobado_at");

// 50. /api/ads/conversiones.csv: Google Ads offline click conversions, behind ADS_EXPORT_SECRET
const ads = (await import(`${FN}/functions/ads-conversiones.mjs`)).default;
const ADS = "https://landing.test/api/ads/conversiones.csv";
const adsCall = async (url, headers = {}) => { const res = await ads(new Request(url, { headers }), ctx); return { status: res.status, h: res.headers, text: await res.text() }; };
assert.equal((await adsCall(`${ADS}?secret=algo`)).status, 403, "sin ADS_EXPORT_SECRET no se entrega nada");
process.env.ADS_EXPORT_SECRET = "adsSecreto123";
assert.equal((await adsCall(ADS)).status, 403); assert.equal((await adsCall(`${ADS}?secret=adsSecreto12`)).status, 403);
assert.equal((await adsCall(ADS, { authorization: "Basic " + Buffer.from("google:otro").toString("base64") })).status, 403);
// a legacy lead approved by Vexi before aprobado_at existed (wbraid), an old approval and a lead without click id: only the first counts
const mx = (d) => new Date(new Date(d).getTime() - 6 * 3600e3).toISOString().slice(0, 19).replace("T", " "); // Mexico City: UTC-6, no DST
const at5 = new Date(Math.floor(Date.now() / 1000) * 1000 - 5 * 864e5).toISOString();
const legacy = { id: "00000000-0000-4000-8000-00000000a001", created_at: at5, status: "aprobado", product: "vexi", provider: "vexi",
  contact: { nombres: "Leg", ap_paterno: "Acy", celular: "5500002222", email: "legacy@test.mx" }, consent: { accepted: true },
  attribution: { wbraid: "LegacyWb_9" }, events: [{ source: "vexi", code: "40", at: at5, params: {} }] };
await createLead(legacy);
await createLead({ ...legacy, id: "00000000-0000-4000-8000-00000000a002", attribution: { gclid: "Viejo_1" }, aprobado_at: new Date(Date.now() - 70 * 864e5).toISOString() });
await createLead({ ...legacy, id: "00000000-0000-4000-8000-00000000a003", attribution: { utm_source: "google" }, aprobado_at: at5 });
await db.pool.query("UPDATE clicks SET converted_at = $2 WHERE id = $1", [K2.id, new Date(Date.now() - 61 * 864e5).toISOString()]);
let out50 = await adsCall(`${ADS}?secret=adsSecreto123`);
assert.equal(out50.status, 200); assert.match(out50.h.get("content-type"), /^text\/csv/); assert.match(out50.h.get("cache-control"), /no-store/);
assert.match(out50.h.get("x-robots-tag"), /noindex/);
const basic = await adsCall(ADS, { authorization: "Basic " + Buffer.from("google:adsSecreto123").toString("base64") });
assert.equal(basic.status, 200); assert.equal(basic.text, out50.text, "contraseña de autenticación básica = mismo archivo");
const lines = out50.text.trimEnd().split("\r\n");
assert.equal(lines[0], "Parameters:TimeZone=America/Mexico_City");
assert.equal(lines[1], "Google Click ID,GBRAID,WBRAID,Conversion Name,Conversion Time,Conversion Value,Conversion Currency");
const rows50 = lines.slice(2);
assert.ok(rows50.includes(`Cj0KCQ_test-1,,,Tarjeta aprobada,${mx(firstConv)},48.50,MXN`), out50.text);
assert.ok(rows50.includes(`LeadGclid_1,,,Tarjeta aprobada,${mx(gq.aprobado_at)},120,MXN`), "un solo id por fila: gclid antes que gbraid/wbraid");
assert.ok(rows50.includes(`,,LegacyWb_9,Tarjeta aprobada,${mx(at5)},,MXN`), "lead aprobado antes de aprobado_at, sin valor");
assert.equal(rows50.some((x) => /Viejo_1|0AAAAA_gb|LeadGb/.test(x)), false, "más de 60 días o ya contado con gclid: fuera");
assert.equal(rows50.length, 3, out50.text);
process.env.ADS_CONVERSION_NAME = "Aprobada, tarjeta";
out50 = await adsCall(`${ADS}?secret=adsSecreto123`); assert.match(out50.text, /Cj0KCQ_test-1,,,"Aprobada, tarjeta",/);
delete process.env.ADS_CONVERSION_NAME;
const { mxTime } = await import(`${FN}/lib/ads.mjs`);
assert.equal(mxTime("2026-07-01T05:04:03Z"), "2026-06-30 23:04:03"); assert.equal(mxTime("2026-12-01T18:30:05.120Z"), "2026-12-01 12:30:05");
ok("/api/ads/conversiones.csv: plantilla de Google Ads (zona horaria, encabezado), aprobaciones de 60 días de leads y clics, hora de Ciudad de México, valor del postback; secreto por ?secret o autenticación básica, 403 sin él");

// 51. Retention of ad clicks: every click after RETENTION_MONTHS, one that never converted after 90 days
const kid = (n) => `00000000-0000-4000-8000-0000000c000${n}`;
const dAgo = (d) => new Date(Date.now() - d * 864e5).toISOString();
await db.pool.query(`INSERT INTO clicks (id, product, gclid, created_at, converted_at) VALUES
  ($1, 'credmex', 'a', $5, NULL), ($2, 'credmex', 'b', $6, NULL), ($3, 'credmex', 'c', $6, $7), ($4, 'credmex', 'd', $8, $8)`,
  [kid(1), kid(2), kid(3), kid(4), dAgo(30), dAgo(100), dAgo(95), dAgo(400)]);
const pc = await purge({ months: 12 });
const left = (await db.pool.query("SELECT id FROM clicks WHERE id = ANY($1)", [[kid(1), kid(2), kid(3), kid(4)]])).rows.map((x) => x.id).sort();
assert.deepEqual(left, [kid(1), kid(3)]); assert.ok(pc.clics >= 2); assert.ok(await clickOf(`sub1=c-${K1.id}`), "los clics recientes siguen");
ok("retención de clics: sin conversión se borran a los 90 días, todos a los RETENTION_MONTHS; los recientes y convertidos se quedan");

// 52. The page script that keeps the Google Ads click id on the device (every built page; here run without a browser)
const vm = await import("node:vm");
const gclkJs = /<!--ft:gclk--><script>([\s\S]*?)<\/script>/.exec(fs.readFileSync(path.resolve("../public/blog/index.html"), "utf8"))[1];
const gpage = (search, store = {}) => {
  const ls = { m: { ...store }, getItem(k) { return k in this.m ? this.m[k] : null; }, setItem(k, v) { this.m[k] = String(v); }, removeItem(k) { delete this.m[k]; } };
  let onClick; const w = { localStorage: ls };
  vm.runInNewContext(gclkJs, { window: w, document: { addEventListener: (t, f) => { onClick = f; } }, URL, URLSearchParams, JSON, Date,
    location: { search, href: "https://fintienda.mx/blog/" + search, origin: "https://fintienda.mx" } });
  return { m: ls.m, ids: (u) => ({ ...w.ftGclk(u) }), click: (href) => { const a = { href, closest: () => a }; onClick({ target: a }); return a.href; } };
};
let gp = gpage("?gclid=Abc_1-2&utm_source=google");
assert.equal(JSON.parse(gp.m.ft_gclk).gclid, "Abc_1-2"); assert.ok(JSON.parse(gp.m.ft_gclk).t);
assert.equal(gp.click("https://fintienda.mx/go/credmex/?v=d"), "https://fintienda.mx/go/credmex/?v=d&gclid=Abc_1-2");
assert.equal(gp.click("https://fintienda.mx/go/credmex/?gbraid=ZZ"), "https://fintienda.mx/go/credmex/?gbraid=ZZ", "el enlace ya trae un id");
assert.equal(gp.click("https://otro.mx/go/x/"), "https://otro.mx/go/x/");
assert.deepEqual(gp.ids({ gclid: "" }), { gclid: "Abc_1-2" }); assert.deepEqual(gp.ids({ wbraid: "W1" }), { wbraid: "W1" });
gp = gpage("?wbraid=W9", gp.m); assert.deepEqual(Object.keys(JSON.parse(gp.m.ft_gclk)).sort(), ["t", "wbraid"], "el más nuevo gana");
gp = gpage("?gclid=mal%3Cx%3E", { ft_gclk: JSON.stringify({ gclid: "viejo", t: Date.now() - 91 * 864e5 }) });
assert.equal(gp.m.ft_gclk, undefined, "a los 90 días se borra"); assert.deepEqual(gp.ids({}), {});
gp = gpage("?gclid=G2", { ft_medicion: "no", ft_gclk: JSON.stringify({ gclid: "viejo", t: Date.now() }) });
assert.equal(gp.m.ft_gclk, undefined); assert.deepEqual(gp.ids({ gclid: "G2" }), {}); assert.equal(gp.click("https://fintienda.mx/go/credmex/"), "https://fintienda.mx/go/credmex/");
gp = gpage("", { ft_gclk: JSON.stringify({ gclid: "Guardado", t: Date.now() - 10 * 864e5 }) });
assert.deepEqual(gp.ids({}), { gclid: "Guardado" }); gp.m.ft_medicion = "no"; assert.deepEqual(gp.ids({}), {}); assert.equal(gp.m.ft_gclk, undefined);
ok("script de las páginas: gclid / gbraid / wbraid de la URL guardados 90 días (el más nuevo gana), añadidos a los enlaces /go/; con «No medir mi visita» nada se guarda y lo guardado se borra");

// Vexi short form (as shipped): one step, no CURP → no API call even with keys set → tracking link with our lead id
// as trackid → Vexi's postback finds the lead; "other options" only with the optional box ticked.
Object.assign(MANIFEST.vexi, SHIPPED_VEXI);
assert.deepEqual(SHIPPED_VEXI.paso2, []); assert.equal(SHIPPED_VEXI.pregunta_rechazo, false);
const postsShort = mock.state.posts.length;
r = await call(lead, { body: step1({ email: "corta@test.mx", celular: "5566660001", ofertas: true, attribution: { utm_campaign: "vx_corta" } }) });
assert.equal(r.status, 200); assert.equal(r.body.siguiente, "redirigir"); assert.equal(r.body.api, false);
const SC = await readLead(r.body.lead_id);
assert.equal(SC.status, "pendiente_api"); assert.equal(mock.state.posts.length, postsShort, "sin CURP no se llama a la API");
assert.equal(SC.consent.marketing, true); assert.equal(SC.consent.marketing_mode, "casilla_opcional");
assert.match(r.body.redirect, /^https:\/\/www\.vexi\.mx\/\?codRef=508449.*utm_campaign=vx_corta/);
assert.equal(new URL(r.body.redirect).searchParams.get("trackid"), SC.id);
r = await call(lead, { body: step1({ email: "corta2@test.mx", celular: "5566660002" }) });
assert.equal((await readLead(r.body.lead_id)).consent.marketing, false);
assert.equal(new URL(r.body.redirect).searchParams.get("trackid"), (await readLead(r.body.lead_id)).attribution.clickid, "con clickid de red, va ese");
r = await call(postback, { method: "GET", url: `https://landing.test/api/postback?secret=s3cret&trackid=${SC.id}&event=30` });
assert.equal(r.body.matched, true); assert.equal((await readLead(SC.id)).status, "aprobado");
ok("forma corta de Vexi: un paso (nombre, celular, correo) → tracking link con nuestro id en trackid, sin llamar a la API; el postback de Vexi encuentra el lead");

console.log(`\n${n} checks passed · ${mock.state.posts.length} POSTs to mock · 0 schema problems · base: ${db.driver}${db.standIn ? ` (${db.standIn.stats.requests} consultas por HTTP)` : ""}`);
mock.server.close(); await db.stop();

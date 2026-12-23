// The same journey as run-tests.mjs, but through a running Netlify runtime (`netlify dev`): real routing of the
// functions (config.path), the headers and redirects of netlify.toml, and the database that the Netlify tool
// itself starts and migrates.
//   1) node -e "import('./mock-vexi.mjs').then(m => m.startMock({ port: 8898 }))" &
//   2) in the site folder:  netlify database migrations apply
//      VEXI_API_BASE=http://127.0.0.1:8898 VEXI_API_TOKEN=test-token CC_TOKEN=tok-local-123456 \
//      POSTBACK_SECRET=s3cretlocal netlify dev --offline --port 8899
//   3) node netlify-dev-e2e.mjs http://localhost:8899
// Never run it against the published site: it creates test leads.
import assert from "node:assert/strict";
const B = (process.argv[2] || "http://localhost:8899").replace(/\/$/, "");
if (!/^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/.test(B)) { console.error("Solo contra un servidor local."); process.exit(2); }
const TOKEN = process.env.CC_TOKEN || "tok-local-123456", SECRET = process.env.POSTBACK_SECRET || "s3cretlocal";
const tag = Date.now().toString(36);
let n = 0; const ok = (t) => console.log(`  ✓ ${++n}. ${t}`);
const j = async (path, { method = "GET", body, headers = {}, type = "application/json" } = {}) => {
  const res = await fetch(B + path, { method, redirect: "manual", headers: { ...(body ? { "content-type": type } : {}), ...headers },
    body: body === undefined ? undefined : typeof body === "string" ? body : JSON.stringify(body) });
  const text = await res.text(); let data = null; try { data = JSON.parse(text); } catch { /* not json */ }
  return { status: res.status, headers: res.headers, text, data };
};
const cc = (path, opt = {}) => j(path, { ...opt, headers: { authorization: `Bearer ${TOKEN}`, ...(opt.headers || {}) } });
const same = { origin: B };
const stamp = String(Date.now()).slice(-7); const tel = (k) => `55${stamp}${k}`; // two fresh phone numbers per run
const step1 = (o = {}) => ({ nombres: "Prueba Local", ap_paterno: "Gómez", ap_materno: "Ruiz", celular: tel(1), email: `e2e-${tag}@test.mx`,
  consent: true, t_ms: 9000, attribution: { clickid: `CLK-${tag}`, pid: "pub1", utm_campaign: "e2e" }, ...o });

let r = await cc("/api/salud");
assert.equal(r.status, 200, r.text); assert.equal(r.data.base.tablas, true); assert.equal(r.data.ajustes.vexi_api, true);
ok(`salud: base ${r.data.base.ms} ms, tablas creadas por la migración, ${r.data.tarjetas} tarjetas`);

r = await j("/"); assert.equal(r.status, 200); assert.equal(r.headers.get("x-frame-options"), "DENY"); assert.equal(r.headers.get("x-content-type-options"), "nosniff");
r = await j("/admin/"); assert.equal(r.status, 200); assert.match(r.headers.get("x-robots-tag") || "", /noindex/);
r = await j("/tarjetas/vexi"); assert.equal(r.status, 301); assert.match(r.headers.get("location"), /\/emisores\/vexi\/$/);
r = await j("/pagina-que-no-existe/"); assert.equal(r.status, 404);
ok("páginas, cabeceras de seguridad, noindex de la administración, redirección 301 antigua, 404");

r = await j("/api/lead", { method: "POST", body: step1(), headers: { origin: "https://otro-sitio.example" } }); assert.equal(r.status, 403);
r = await j("/api/lead", { method: "GET" }); assert.equal(r.status, 405);
r = await j("/api/lead", { method: "POST", body: step1({ celular: "12", consent: false }), headers: same }); assert.equal(r.status, 400); assert.ok(r.data.fields.celular);
ok("formulario: otro dominio → 403, GET → 405, datos inválidos → errores por campo");

r = await j("/api/lead", { method: "POST", body: step1({ producto: "credmex", email: `cm-${tag}@test.mx`, celular: tel(2), ofertas: true }), headers: same });
assert.equal(r.status, 200, r.text); assert.equal(r.data.siguiente, "redirigir"); const go = r.data.redirect; assert.match(go, /^\/go\/credmex\/\?l=[0-9a-f-]{36}&v=f$/);
r = await j(go); assert.equal(r.status, 302); assert.match(r.headers.get("location"), /offer_id=1386/); assert.match(r.headers.get("location"), new RegExp(`sub1=${go.match(/l=([^&]+)/)[1]}`));
assert.match(r.headers.get("x-robots-tag") || "", /noindex/);
ok("producto de un paso: lead guardado → /go/ lleva a la oferta con nuestro id (sub1) y sub2=form");

r = await j("/api/lead", { method: "POST", body: step1(), headers: same }); assert.equal(r.status, 200, r.text); assert.equal(r.data.siguiente, "paso2"); const L = r.data.lead_id;
r = await j("/api/solicitud", { method: "POST", body: { lead_id: L, curp: "GOMA900215MDFRRN04", cp: "03100", ofertas: "si" }, headers: same });
assert.equal(r.status, 200, r.text); assert.equal(r.data.api, true, r.text); assert.match(r.data.redirect, /intravexi\.mx/);
r = await j("/api/solicitud", { method: "POST", body: { lead_id: L, curp: "GOMA900215MDFRRN04", cp: "03100", ofertas: "si" }, headers: same }); assert.equal(r.data.repeat, true);
ok("Vexi en dos pasos contra la API simulada: pre-solicitud creada, enlace de continuación; segundo clic → el mismo enlace");

r = await j(`/api/postback/vexi?secret=mal&evento=30&trackid=CLK-${tag}`); assert.equal(r.status, 403);
r = await j(`/api/postback/vexi?secret=${SECRET}&evento=30&trackid=CLK-${tag}`); assert.equal(r.status, 200); assert.equal(r.data.matched, true, r.text);
r = await j(`/api/postback?secret=${SECRET}&evento=10&trackid=no-existe-${tag}`); assert.equal(r.data.matched, false);
ok("postback: secreto obligatorio; evento 30 (aprobada) encuentra el lead por trackid; uno desconocido se guarda aparte");

r = await j("/api/cc/cola"); assert.equal(r.status, 403);
r = await cc("/api/cc/cola?formato=resumen"); assert.equal(r.status, 200); assert.ok(r.data.por_estado.some((x) => x.motivo === "activar_tarjeta"), r.text);
// the approved card is due 5 minutes after the approval: nothing to hand out yet, and a result by phone still lands on it
r = await cc("/api/cc/cola?formato=csv&reservar=0"); assert.equal(r.status, 200); assert.match(r.headers.get("content-type"), /text\/csv/); assert.match(r.text, /^phone,name,amount,due_date,lead_id,product,reason,attempts,link/);
const csv = `phone,outcome,summary\r\n+52${tel(1)},Promise to pay,"paga mañana"\r\n+525500000000,No answer,\r\n`;
r = await cc("/api/cc/resultado", { method: "POST", body: csv, type: "text/csv" }); assert.equal(r.status, 200, r.text); assert.equal(r.data.registrados, 1); assert.equal(r.data.sin_lead, 1);
r = await cc("/api/cc/resultado", { method: "POST", body: csv, type: "text/csv" }); assert.equal(r.data.duplicados, 1); assert.equal(r.data.registrados, 0);
ok("colcentro: sin token 403; resumen; lista CSV; archivo de resultados (por teléfono) y su repetición sin efecto");

r = await cc("/api/cc/borrar", { method: "POST", body: { telefono: tel(2), accion: "no_llamar" } }); assert.equal(r.status, 200); assert.equal(r.data.leads, 1);
r = await cc("/api/cc/borrar", { method: "POST", body: { email: `e2e-${tag}@test.mx` } }); assert.equal(r.data.borrados, 1);
r = await cc("/api/cc/borrar", { method: "POST", body: { email: `cm-${tag}@test.mx` } }); assert.equal(r.data.borrados, 1);
ok("derechos de las personas: «no llamar» por teléfono y borrado por correo (las pruebas no dejan datos)");

console.log(`\n${n} comprobaciones sobre ${B} (runtime local de Netlify)`);

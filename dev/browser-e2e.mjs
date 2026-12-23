// Browser end-to-end: real page + real functions (local Netlify-like router) + Vexi mock.
// Fills the form like a user on a phone and checks the redirect to Vexi's continuation URL.
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { chromium } from "playwright";
import { startMock } from "./mock-vexi.mjs";

const PUB = path.resolve("../public");
import { startDb } from "./test-db.mjs";
const db = await startDb();
const mock = await startMock();
Object.assign(process.env, { VEXI_API_BASE: mock.base, VEXI_API_TOKEN: "test-token", POSTBACK_SECRET: "s3cret", RATE_LIMIT_PER_HOUR: "50" });
const fns = {
  "/api/lead": (await import("../netlify/functions/lead.mjs")).default,
  "/api/solicitud": (await import("../netlify/functions/solicitud.mjs")).default,
  "/go/": (await import("../netlify/functions/go.mjs")).default,
};
const types = { ".html": "text/html; charset=utf-8", ".webp": "image/webp", ".js": "text/javascript", ".woff2": "font/woff2", ".css": "text/css" };
const site = http.createServer(async (req, res) => {
  const url = new URL(req.url, "http://localhost");
  const fn = url.pathname.startsWith("/go/") ? fns["/go/"] : fns[url.pathname];
  if (fn) {
    let body = ""; for await (const c of req) body += c;
    const r = await fn(new Request(url, { method: req.method, headers: req.headers, body: body || undefined }), { ip: "200.1.1.1" });
    // never leave the machine: an outbound redirect lands on a local stub that shows where it would have gone
    if (r.status === 302) { const loc = r.headers.get("location"); res.writeHead(302, { location: /^https?:/.test(loc) ? "/__externo?u=" + encodeURIComponent(loc) : loc }); return res.end(); }
    res.writeHead(r.status, { "content-type": "application/json" }); return res.end(await r.text());
  }
  if (url.pathname === "/__externo") { res.writeHead(200, { "content-type": "text/html; charset=utf-8" }); return res.end("<h1>sitio externo (simulado)</h1>"); }
  const f = path.join(PUB, url.pathname.endsWith("/") ? url.pathname + "index.html" : url.pathname);
  if (!f.startsWith(PUB) || !fs.existsSync(f)) { res.writeHead(404); return res.end("nf"); }
  res.writeHead(200, { "content-type": types[path.extname(f)] || "application/octet-stream" }); fs.createReadStream(f).pipe(res);
});
await new Promise((r) => site.listen(0, "127.0.0.1", r));
const BASE = `http://127.0.0.1:${site.address().port}`;
process.env.URL = BASE;

const shots = path.resolve("./shots"); fs.mkdirSync(shots, { recursive: true });
const browser = await chromium.launch({ ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : {}) });
const page = await browser.newPage({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true });
const consoleErrors = []; page.on("pageerror", (e) => consoleErrors.push(String(e))); page.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text()));
let landedOn = null;
await page.route("https://solicitud-qa.intravexi.mx/**", (route) => { landedOn = route.request().url(); route.fulfill({ status: 200, contentType: "text/html", body: "<h1>Vexi (mock)</h1>" }); });
await page.route("https://www.vexi.mx/**", (route) => { landedOn = route.request().url(); route.fulfill({ status: 200, contentType: "text/html", body: "<h1>vexi.mx (mock)</h1>" }); });

// home (catalog from content/): loan cards, and links to offers keep the campaign parameters
await page.goto(`${BASE}/?clickid=SYNCCLICK777&pid=pub9&utm_campaign=vx_dic&utm_content=vx_b_anualidad_1080x1350_v1`);
const homeLoans = await page.$$eval('#prestamos a[data-cta="home"]', (els) => els.length);
const cardHref = await page.getAttribute('#prestamos a[data-cta="home"][href^="/emisores/credmex/"]', "href");
await page.screenshot({ path: `${shots}/home_mobile.png`, fullPage: true });
const offerHref = await page.getAttribute('a[data-cta="home_card"]', "href");
await page.click('a[data-cta="home_card"]');
await page.waitForURL(/\/emisores\/vexi\//);
const h1 = await page.textContent("#h1");
await page.click("#hero-cta");
await page.waitForTimeout(700);
await page.screenshot({ path: `${shots}/form_step1_empty.png` });

// try submitting empty → client errors
await page.click("#b1");
const errs = await page.$$eval("#lf .err", (els) => els.map((e) => e.textContent).filter(Boolean));
await page.fill("#nombres", "Luis Alberto");
await page.fill("#ap_paterno", "Hernández");
await page.fill("#ap_materno", "Soto");
await page.fill("#celular", "55 1234 9876");
await page.fill("#email", "luis.hs@test.mx");
await page.check("#consent");
await page.waitForTimeout(1300); // humans take longer than the anti-bot threshold
await page.screenshot({ path: `${shots}/form_step1_filled.png` });
await page.click("#b1");
await page.waitForSelector("#f2:not([hidden])");
await page.screenshot({ path: `${shots}/form_step2_empty.png` });

// wrong CURP first
const { checkDigit } = await import("../netlify/lib/curp.mjs");
const good = "HESL910412HDFRTS0" + checkDigit("HESL910412HDFRTS0");
await page.fill("#curp", good.slice(0, 17) + ((Number(good[17]) + 3) % 10));
await page.fill("#cp", "03100");
await page.click("#b2");
const curpErr = await page.textContent("#e-curp");
const askErr = await page.textContent("#e-ofertas");
const postsBeforeAnswer = mock.state.posts.length;
await page.screenshot({ path: `${shots}/form_step2_error.png` });
await page.fill("#curp", good.toLowerCase());
await page.click("#b2"); // CURP fixed, question still unanswered → stays on step 2
await page.waitForTimeout(300);
const stillStep2 = await page.isVisible("#f2");
await page.check("#ofr-si");
const askErrCleared = (await page.textContent("#e-ofertas")) === "";
await page.screenshot({ path: `${shots}/form_step2_answered.png` });
await page.click("#b2");
await page.waitForSelector("#done:not([hidden])");
await page.screenshot({ path: `${shots}/form_done.png` });
await page.waitForURL(/intravexi|vexi\.mx/, { timeout: 5000 }).catch(() => {});

const post = mock.state.posts.at(-1);
const stored = (await db.one("SELECT data FROM leads ORDER BY created_at LIMIT 1")).data;
console.log(JSON.stringify({
  home_loan_cards: homeLoans, home_card_link_keeps_params: /^\/emisores\/credmex\/\?.*clickid=SYNCCLICK777/.test(cardHref || ""), home_offer_link_keeps_params: /\/emisores\/vexi\/\?clickid=SYNCCLICK777/.test(offerHref), hero_h1: h1, client_errors_on_empty_submit: errs.length, curp_error_shown: curpErr, question_error_shown: askErr, blocked_until_answered: stillStep2 && postsBeforeAnswer === mock.state.posts.length - 1, question_error_cleared_on_choice: askErrCleared,
  vexi_post: { email: post?.email, cod_ref: post?.cod_ref, id_afiliado_env: post?.id_afiliado_env, CURP: post?.prospecto?.CURP, genero: post?.prospecto?.genero, entidad: post?.prospecto?.id_entidad_nac, cp: post?.direccion?.cp, tel: post?.telefono },
  schema_problems: mock.state.problems.length,
  stored_lead: { status: stored.status, celular: stored.contact.celular, consent_marketing: stored.consent.marketing, consent_marketing_mode: stored.consent.marketing_mode, consent_marketing_scope: stored.consent.marketing_scope, consent_version: stored.consent.version, attribution: stored.attribution.clickid + "/" + stored.attribution.pid + "/" + stored.attribution.utm_content, consent: stored.consent.accepted },
  landed_on: landedOn, console_errors: consoleErrors,
}, null, 1));

// product pages (no CURP): Credmex has a Sync offer → /go/credmex/?l=<lead> → Sync link with sub1 and sub2; Nu has none → its site
import assert from "node:assert/strict";
const EXTERNAL = /\/__externo\?u=/;
const wentTo = (pg) => new URL(pg.url()).searchParams.get("u");
const leads = async () => (await db.pool.query("SELECT data FROM leads ORDER BY created_at")).rows.map((r) => r.data);
async function productPage(slug, { ab } = {}) {
  const pg = await browser.newPage({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true });
  // script errors and missing files fail the test; a request cut short by leaving the page (700 ms after the form) does not
  pg.on("pageerror", (e) => consoleErrors.push(String(e)));
  pg.on("console", (m) => m.type() === "error" && !/Failed to load resource|net::ERR_/.test(m.text()) && consoleErrors.push(m.text()));
  pg.on("response", (r) => r.status() >= 400 && r.url().startsWith(BASE) && consoleErrors.push(`${r.status()} ${r.url()}`));
  if (ab) { // the card has «Форма перед переходом» = A/B in the admin; the arm is fixed for the test
    await pg.route(`**/emisores/${slug}/**`, async (route) => { const r = await route.fetch(); route.fulfill({ response: r, body: (await r.text()).replace('data-ab="0"', 'data-ab="1"') }); });
    await pg.addInitScript(([k, v]) => localStorage.setItem(k, v), ["ft_ab_" + slug, ab]);
  }
  await pg.goto(`${BASE}/emisores/${slug}/?utm_source=google&utm_campaign=ft_${slug}`);
  return pg;
}
async function productFlow(slug, { ofertas, ab }) {
  const pg = await productPage(slug, { ab });
  assert.equal(await pg.getAttribute("#hero-cta", "href"), "#solicitud");
  await pg.waitForTimeout(400);
  assert.ok(await pg.$eval("#sticky", (e) => e.classList.contains("on")), "teléfono: botón fijo visible desde la primera pantalla");
  if (slug === "credmex" && !ab) await pg.screenshot({ path: `${shots}/producto_primera_pantalla.png` });
  await pg.click("#sticky a"); await pg.waitForTimeout(700);
  assert.equal(await pg.evaluate(() => document.activeElement.id), "nombres", "el botón lleva al formulario");
  await pg.click("#b1");
  const errs = await pg.$$eval("#lf .err", (els) => els.map((e) => e.textContent).filter(Boolean));
  assert.equal(errs.length, 5, "empty submit: 4 fields + consent");
  if (slug === "credmex" && !ab) await pg.screenshot({ path: `${shots}/producto_form_errors.png` });
  await pg.fill("#nombres", "Rosa"); await pg.fill("#ap_paterno", "Martínez"); await pg.fill("#celular", "5598761234"); await pg.fill("#email", `rosa.${slug}${ab || ""}@gmial.com`);
  await pg.locator("#email").blur();
  const hint = await pg.textContent("#s-email"); await pg.click("#s-email button");
  await pg.check("#consent"); if (ofertas) await pg.check("#ofertas");
  await pg.waitForTimeout(1300);
  if (slug === "credmex" && !ab) await pg.screenshot({ path: `${shots}/producto_form_filled.png` });
  await pg.click("#b1");
  await pg.waitForURL(EXTERNAL, { timeout: 5000 });
  const lead = (await leads()).find((l) => l.contact.email === `rosa.${slug}${ab || ""}@gmail.com`);
  const went = wentTo(pg); await pg.close();
  return { went, hint, lead };
}
const cm = await productFlow("credmex", { ofertas: true });
assert.equal(cm.went, `https://track.s17y02n20c25.space/click?pid=455&offer_id=1386&sub1=${cm.lead.id}&sub2=form`);
assert.equal(cm.lead.status, "redirigido"); assert.equal(cm.lead.consent.marketing, true); assert.equal(cm.lead.product, "credmex");
assert.equal(cm.lead.attribution.utm_source, "google"); assert.equal(cm.lead.identity, undefined);

// Page of a company we do not work with (Nu): its data and the link to its site stay; the form, the buttons and
// the short legend are Vexi's and say so; the lead remembers which page it came from and the answer to the question
const st = await productPage("nu");
let stLanded = "";
for (const host of ["https://solicitud-qa.intravexi.mx/**", "https://www.vexi.mx/**"]) await st.route(host, (route) => { stLanded = route.request().url(); route.fulfill({ status: 200, contentType: "text/html", body: "<h1>Vexi (mock)</h1>" }); });
assert.match(await st.textContent("#h1"), /Tarjeta de Crédito Nu/);
assert.equal((await st.textContent("#hero-cta")).trim(), "Solicitar Vexi en línea");
assert.equal((await st.textContent("#sticky a")).trim(), "Solicitar Vexi en línea"); assert.match(await st.textContent("#sticky small"), /CAT PROMEDIO 95\.60%/);
assert.match((await st.textContent(".notice")).replace(/\s+/g, " "), /Esta solicitud es para Tarjeta Vexi American Express®, de Vexi\. No es una solicitud de Tarjeta de Crédito Nu\./);
assert.match(await st.textContent(".aviso-com"), /puede recibir una comisión de Vexi/);
assert.match(await st.textContent(".legal-notes"), /un producto distinto, de otra empresa\. Nu no participa en esa solicitud/);
await st.click('[data-quiz][data-v="no"]'); assert.match(await st.textContent("#gancho"), /Para empezar tu historial/);
const official = st.locator("a[data-salida]").first(); await official.scrollIntoViewIfNeeded(); await official.click();
assert.equal(await st.isVisible("#salida"), true, "primer clic al sitio oficial: aviso «antes de irte»"); assert.match(await st.getAttribute("#salida-go", "href"), /nubank\.com\.mx/);
await st.screenshot({ path: `${shots}/marca_ajena_antes_de_irte.png` });
await st.click("#salida-x"); assert.equal(await st.isVisible("#salida"), false);
assert.equal(await st.evaluate(() => { const a = document.querySelector("a[data-salida]"); let stopped = false; a.addEventListener("click", (e) => { stopped = e.defaultPrevented; e.preventDefault(); }); a.click(); return stopped; }), false, "segundo clic: pasa directo al sitio oficial");
await st.click("#hero-cta"); await st.waitForTimeout(700);
await st.fill("#nombres", "Marta"); await st.fill("#ap_paterno", "Ruiz"); await st.fill("#celular", "5544332211"); await st.fill("#email", "marta.ruiz@test.mx"); await st.check("#consent");
await st.waitForTimeout(1300); await st.screenshot({ path: `${shots}/marca_ajena_form.png` });
await st.click("#b1"); await st.waitForSelector("#f2:not([hidden])");
const stCurp = "RUMM930520MDFZRR0" + checkDigit("RUMM930520MDFZRR0");
await st.fill("#curp", stCurp); await st.fill("#cp", "03100"); await st.check("#ofr-no"); await st.click("#b2");
await st.waitForURL(/intravexi|vexi\.mx/, { timeout: 5000 });
const stLead = (await leads()).find((l) => l.contact.email === "marta.ruiz@test.mx"); await st.close();
assert.equal(stLead.product, "vexi"); assert.equal(stLead.status, "enviado"); assert.deepEqual(stLead.origen, { pagina: "nu" }); assert.equal(stLead.perfil.historial, "no");
const nu = { went: stLanded, lead: stLead };

// A/B «форма / без формы»: arm "d" goes straight to the offer with sub2=directo, arm "f" through the form with sub2=form
const abD = await productPage("credmex", { ab: "d" });
assert.equal(await abD.isVisible("#lf"), false, "brazo directo: sin formulario");
assert.match(await abD.getAttribute("#hero-cta", "href"), /^\/go\/credmex\/\?v=d&utm_campaign=ft_credmex$/);
const before = (await leads()).length;
await abD.click("#sticky a"); await abD.waitForURL(EXTERNAL, { timeout: 5000 });
assert.equal(wentTo(abD), "https://track.s17y02n20c25.space/click?pid=455&offer_id=1386&sub2=directo"); assert.equal((await leads()).length, before);
await abD.close();
const abF = await productFlow("credmex", { ofertas: false, ab: "f" });
assert.match(abF.went, /sub1=[0-9a-f-]{36}&sub2=form$/); assert.equal(abF.lead.attribution.ab, "f");

console.log(JSON.stringify({ product_pages: {
  credmex: { went: cm.went, email_fix_hint: cm.hint, status: cm.lead.status, ofertas: cm.lead.consent.marketing, utm: cm.lead.attribution.utm_campaign },
  nu_lleva_a_vexi: { went: nu.went.slice(0, 60), producto: nu.lead.product, origen: nu.lead.origen.pagina, perfil: nu.lead.perfil }, ab: { directo: "sub2=directo, sin lead", form: "sub2=form, ab=f en el lead" } }, console_errors: consoleErrors }, null, 1));
assert.deepEqual(consoleErrors, []);

// redirect-mode arm (?mode=redirect): no form, the buttons go through /go/vexi/ to Vexi's affiliate link
const p2 = await browser.newPage({ viewport: { width: 390, height: 844 } });
await p2.goto(`${BASE}/emisores/vexi/?mode=redirect&clickid=ABC&pid=p1`);
const href2 = await p2.getAttribute("#hero-cta", "href");
assert.equal(await p2.isVisible("#solicitud"), false); assert.equal(href2, "/go/vexi/?v=d&clickid=ABC&pid=p1");
const loc2 = decodeURIComponent((await fetch(BASE + href2, { redirect: "manual" })).headers.get("location").split("u=")[1]);
assert.match(loc2, /^https:\/\/www\.vexi\.mx\/\?codRef=508449.*trackid=ABC&pub_id=p1$/);
console.log("redirect mode: form hidden = true | CTA →", href2, "→", loc2.slice(0, 80) + "…");
// Google Ads click id: kept on the device from any page, used by product pages and every /go/ link, never with measurement off
const gk = await browser.newPage({ viewport: { width: 390, height: 844 } });
await gk.goto(`${BASE}/blog/?gclid=BrowserGclid_1`);
assert.equal(JSON.parse(await gk.evaluate(() => localStorage.getItem("ft_gclk"))).gclid, "BrowserGclid_1");
const staticGo = await gk.evaluate(() => { const a = document.createElement("a"); a.href = "/go/credmex/"; document.body.appendChild(a);
  a.addEventListener("click", (e) => e.preventDefault()); a.click(); return a.getAttribute("href"); });
assert.match(staticGo, /\/go\/credmex\/\?gclid=BrowserGclid_1$/, "enlace fijo a /go/: el id se añade al hacer clic");
await gk.goto(`${BASE}/emisores/credmex/?mode=redirect`);
assert.match(await gk.getAttribute("#hero-cta", "href"), /^\/go\/credmex\/\?v=d.*&gclid=BrowserGclid_1$/);
await gk.click("#hero-cta"); await gk.waitForURL(EXTERNAL, { timeout: 5000 });
const gkWent = wentTo(gk); assert.match(gkWent, /&sub1=c-[0-9a-f-]{36}&sub2=directo$/);
assert.equal((await db.pool.query("SELECT gclid FROM clicks WHERE id = $1", [/sub1=c-([0-9a-f-]{36})/.exec(gkWent)[1]])).rows[0]?.gclid, "BrowserGclid_1");
await gk.goto(`${BASE}/blog/`); await gk.evaluate(() => localStorage.setItem("ft_medicion", "no")); await gk.reload();
assert.equal(await gk.evaluate(() => localStorage.getItem("ft_gclk")), null, "«No medir mi visita» borra el id guardado");
await gk.goto(`${BASE}/emisores/credmex/?mode=redirect&gclid=OtroG`);
assert.doesNotMatch(await gk.getAttribute("#hero-cta", "href"), /gclid/); await gk.close();
console.log("google ads: gclid guardado en el dispositivo → /go/ →", gkWent.slice(0, 90) + "…");
await browser.close(); site.close(); mock.server.close(); await db.stop();

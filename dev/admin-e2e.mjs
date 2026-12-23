// Admin end-to-end: the real Decap CMS (same version as /admin/) on a copy of the site, with decap-server
// writing files the way Git Gateway commits them to GitHub. Then the real build runs on what the admin saved.
//   node admin-e2e.mjs      (needs: npm i, npx playwright install chromium, Python 3.12+)
import http from "node:http";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawn, execFileSync } from "node:child_process";
import { createRequire } from "node:module";
import assert from "node:assert/strict";
import { chromium } from "playwright";

const require = createRequire(import.meta.url);
const SRC = path.resolve("..");
const SITE = fs.mkdtempSync(path.join(os.tmpdir(), "fintienda-admin-")); // the copy lives outside the project
const SHOTS = path.resolve("./shots");
const DIST = path.join(path.dirname(require.resolve("decap-cms/package.json")), "dist");
const SERVER = require.resolve("decap-server/dist/index.js");
const CMS_VERSION = require("decap-cms/package.json").version;

const adminHtml = fs.readFileSync(path.join(SRC, "public/admin/index.html"), "utf8");
assert.ok(adminHtml.includes(`decap-cms@${CMS_VERSION}/`), `admin/index.html грузит не ту версию Decap, что в тесте (${CMS_VERSION})`);

fs.cpSync(SRC, SITE, { recursive: true, filter: (p) => !p.startsWith(path.join(SRC, "dev")) && !/node_modules|__pycache__|\.build-articulos|\.lighthouseci|[\\/]\.git([\\/]|$)/.test(p) });
fs.mkdirSync(SHOTS, { recursive: true });

// decap-server: local stand-in for Git Gateway — the same API for the CMS, but it writes files into SITE.
// It gets its own free port (the copy's config.yml points the CMS there), so a leftover server can never answer instead.
const PORT = await new Promise((r) => { const t = http.createServer().listen(0, "localhost", () => { const p = t.address().port; t.close(() => r(p)); }); });
const cfgF = path.join(SITE, "public/admin/config.yml");
fs.writeFileSync(cfgF, fs.readFileSync(cfgF, "utf8").replace(/^local_backend: true$/m, `local_backend:\n  url: http://localhost:${PORT}/api/v1`));
const proxy = spawn(process.execPath, [SERVER], { cwd: SITE, env: { ...process.env, PORT: String(PORT), MODE: "fs", GIT_REPO_DIRECTORY: SITE, LOG_LEVEL: "warn" }, stdio: ["ignore", "pipe", "pipe"] });
process.on("exit", () => proxy.kill());
let proxyLog = ""; proxy.stdout.on("data", (d) => (proxyLog += d)); proxy.stderr.on("data", (d) => (proxyLog += d));
let info = null;
for (let i = 0; i < 80 && !info; i++) {
  try { info = await (await fetch(`http://localhost:${PORT}/api/v1`, { method: "POST", headers: { "content-type": "application/json" }, body: '{"action":"info"}' })).json(); }
  catch { await new Promise((r) => setTimeout(r, 250)); }
}
assert.equal(info?.repo, path.basename(SITE), `локальный сервер админки не запустился\n${proxyLog}`);

const types = { ".html": "text/html; charset=utf-8", ".yml": "text/yaml", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml", ".png": "image/png", ".webp": "image/webp", ".woff2": "font/woff2" };
const web = http.createServer((req, res) => {
  const u = new URL(req.url, "http://localhost");
  let f = path.join(SITE, "public", decodeURIComponent(u.pathname));
  if (u.pathname.endsWith("/")) f = path.join(f, "index.html");
  if (!f.startsWith(path.join(SITE, "public")) || !fs.existsSync(f) || fs.statSync(f).isDirectory()) { res.writeHead(404); return res.end("nf"); }
  res.writeHead(200, { "content-type": types[path.extname(f)] || "application/octet-stream" });
  fs.createReadStream(f).pipe(res);
});
await new Promise((r) => web.listen(0, "localhost", r));
const BASE = `http://localhost:${web.address().port}`;

const browser = await chromium.launch({ ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : {}) });
async function openAdmin(viewport) {
  const ctx = await browser.newContext(viewport.width < 600 ? { viewport, deviceScaleFactor: 2, isMobile: true, hasTouch: true } : { viewport });
  const page = await ctx.newPage();
  page.errors = [];
  page.on("pageerror", (e) => page.errors.push(String(e)));
  page.on("console", (m) => m.type() === "error" && page.errors.push(m.text()));
  // the CMS from the npm package of the same version instead of the CDN; Netlify Identity is not used locally
  await page.route(/cdn\.jsdelivr\.net\/npm\/decap-cms@[^/]+\/dist\/(.+)$/, (route) => {
    const f = path.join(DIST, route.request().url().match(/\/dist\/([^?#]+)/)[1]);
    route.fulfill(fs.existsSync(f) ? { status: 200, contentType: "text/javascript", body: fs.readFileSync(f) } : { status: 404, body: "" });
  });
  await page.route("https://identity.netlify.com/**", (route) => route.fulfill({ status: 200, contentType: "text/javascript", body: "" }));
  await page.goto(`${BASE}/admin/`);
  await page.getByRole("button", { name: /войти|login/i }).click({ timeout: 30000 });
  await page.getByText("Компании и продукты").first().waitFor({ timeout: 30000 });
  globalThis.__adminPage = page;
  return page;
}
async function publish(page) {
  await page.getByRole("button", { name: "Опубликовать", exact: true }).click();
  await page.getByText("Опубликовать сейчас", { exact: true }).click();
}
async function waitFile(f, test = () => true, ms = 20000) {
  for (const t0 = Date.now(); Date.now() - t0 < ms; await new Promise((r) => setTimeout(r, 200))) {
    if (fs.existsSync(f)) { const s = fs.readFileSync(f, "utf8"); if (test(s)) return s; }
  }
  // what the editor shows when a save does not happen: validation messages under the fields
  const shown = globalThis.__adminPage ? await globalThis.__adminPage.locator('[class*="ControlErrorsList"] li, [class*="Toast"]').allInnerTexts().catch(() => []) : [];
  if (globalThis.__adminPage) await globalThis.__adminPage.screenshot({ path: path.join(os.tmpdir(), "admin_fail.png"), fullPage: true }).catch(() => {});
  throw new Error(`не дождались записи ${path.relative(SITE, f)}\nСообщения в админке: ${JSON.stringify(shown)}\n${proxyLog}`);
}
const field = (page, label) => page.getByLabel(label, { exact: true }).filter({ visible: true });
// Decap is a single-page app: after Publish the previous form can stay in the page for a moment — wait for the new one
async function openForm(page, hash, idPrefix, value = "") {
  await page.goto(`${BASE}/admin/${hash}`);
  try {
    await page.waitForFunction(([pre, val]) => [...document.querySelectorAll(`input[id^="${pre}"], textarea[id^="${pre}"]`)]
      .some((el) => el.offsetParent !== null && el.value === val), [idPrefix, value], { timeout: 20000 });
  } catch (err) { // show what the admin displays instead of the form (an error screen names the broken field)
    await page.screenshot({ path: path.join(os.tmpdir(), "admin_open_fail.png") }).catch(() => {});
    throw new Error(`форма ${hash} не открылась. На экране: ${(await page.locator("body").innerText().catch(() => "")).replace(/\s+/g, " ").slice(0, 600)}`);
  }
}

let n = 0; const ok = (m) => console.log(`  ✓ ${++n}. ${m}`);
console.log(`Админка (Decap CMS ${CMS_VERSION}) — e2e на копии сайта\n`);
const page = await openAdmin({ width: 1280, height: 860 });
await page.screenshot({ path: `${SHOTS}/admin_list_desktop.png` });
const listed = await page.locator("body").innerText();
for (const b of ["Abea", "Credmex", "Mi Clip", "Vexi", "BanCoppel", "Nu", "Klar", "BBVA — tarjeta (скрыта)"]) assert.ok(listed.includes(b), `в списке нет «${b}»`);
ok("вход, русский интерфейс, компании и карты в списке; скрытые помечены «(скрыта)»");

// 1. edit an existing card: paste the Sync tracking link, nothing else in the file changes
const credF = path.join(SITE, "content/empresas/credmex.json");
const before = JSON.parse(fs.readFileSync(credF, "utf8"));
await openForm(page, "#/collections/empresas/entries/credmex", "marca-field", "Credmex");
await field(page, "Трекинг-ссылка Sync (необязательный)").fill("https://track.example.test/c/credmex?sub=1");
await page.screenshot({ path: `${SHOTS}/admin_edit_desktop.png` });
await publish(page);
const after = JSON.parse(await waitFile(credF, (s) => s.includes("track.example.test")));
const changed = [...new Set([...Object.keys(before), ...Object.keys(after)])].filter((k) => JSON.stringify(before[k]) !== JSON.stringify(after[k]));
assert.deepEqual(changed, ["tracking_url"], `админка поменяла не только ссылку: ${changed.map((k) => `${k}: ${JSON.stringify(before[k])} → ${JSON.stringify(after[k])}`).join("; ")}`);
ok("правка карточки: вставили трекинг-ссылку → в файле изменилось только это поле (цифры, списки, вложенные данные целы)");

// 1b. the Vexi page is built from its card too: change the headline and the CAT legend in the admin
const vxF = path.join(SITE, "content/empresas/vexi.json");
await openForm(page, "#/collections/empresas/entries/vexi", "marca-field", "Vexi");
await field(page, "Заголовок страницы (H1) (необязательный)").fill("Tu primera tarjeta de crédito, sin historial");
await field(page, "Юридический текст (CAT и условия) (необязательный)").fill("CAT PROMEDIO 97.1% Sin IVA. Para fines informativos y de comparación. Vigente al 31 de diciembre de 2027.");
await publish(page);
await waitFile(vxF, (t) => t.includes("97.1%"));
const vx = JSON.parse(fs.readFileSync(vxF, "utf8"));
assert.equal(vx.variantes.length, 4); assert.equal(vx.opiniones.length, 2); assert.equal(vx.faq.length, 8); assert.equal(vx.formulario.titulo, "Solicita tu Tarjeta Vexi");
ok("страница Vexi правится в админке: заголовок и текст CAT изменены, заголовки под баннеры, отзывы и FAQ на месте");

// 2. a new card from scratch, with a logo uploaded through the admin
const logo = path.join(os.tmpdir(), "logo-banco-prueba.png");
fs.copyFileSync(path.join(SRC, "public/apple-touch-icon.png"), logo);
await openForm(page, "#/collections/empresas/new", "marca-field");
await field(page, "Бренд").fill("Banco Prueba");
await field(page, "Адрес страницы").fill("banco-prueba");
await field(page, "Тип продукта").fill("Счёт");
await page.keyboard.press("Enter");
await page.getByRole("switch", { name: "Показывать на сайте" }).click();
await field(page, "Порядок в каталоге").fill("5");
await field(page, "Сайт компании").fill("https://banco-prueba.example.test/");
await field(page, "Сайт, как подписать").fill("banco-prueba.example.test");
await page.getByRole("button", { name: "Выберите изображение" }).first().click();
await page.locator('input[type="file"]').setInputFiles(logo);
await page.getByRole("button", { name: /Выбрать/ }).last().click();
await field(page, "Текст кнопки").fill("Abrir cuenta en Banco Prueba");
await field(page, "Razón social").fill("Banco Prueba, S.A., Institución de Banca Múltiple");
await field(page, "SEO: заголовок вкладки (title) (необязательный)").fill("Cuenta Banco Prueba: costos y requisitos · FinTienda");
await field(page, "SEO: описание (description) (необязательный)").fill("Cuenta digital de Banco Prueba sin comisión por apertura. Requisitos, costos y quién la ofrece.");
await field(page, "Заголовок страницы (H1) (необязательный)").fill("Cuenta Banco Prueba");
await field(page, "Первый абзац (необязательный)").fill("La cuenta de Banco Prueba se abre desde el celular y no cobra apertura según su sitio.");
await page.getByRole("button", { name: "Добавить главные цифры" }).click();
await field(page, "Подпись").first().fill("Apertura");
await field(page, "Значение").first().fill("$0");
await page.screenshot({ path: `${SHOTS}/admin_new_card.png`, fullPage: true });
await publish(page);
const newF = path.join(SITE, "content/empresas/banco-prueba.json");
const nc = JSON.parse(await waitFile(newF));
assert.equal(nc.tipo, "cuenta"); assert.equal(nc.publicar, true); assert.equal(nc.orden, 5);
assert.equal(nc.logo, "/uploads/logo-banco-prueba.png");
assert.ok(fs.existsSync(path.join(SITE, "public/uploads/logo-banco-prueba.png")), "логотип не сохранился в public/uploads/");
assert.equal(nc.datos[0].dt, "Apertura"); assert.equal(nc.datos[0].dd, "$0");
ok("новая карточка с нуля + загрузка логотипа: файл content/empresas/banco-prueba.json, логотип в /uploads/");

// 2b. a credit card page from scratch, like the card pages on the site (no tracking: a small card on the home page)
await openForm(page, "#/collections/empresas/new", "marca-field");
await field(page, "Бренд").fill("Tarjeta Prueba");
await field(page, "Адрес страницы").fill("tarjeta-prueba");
await field(page, "Тип продукта").fill("Кредитная");
await page.keyboard.press("Enter");
await page.getByRole("switch", { name: "Показывать на сайте" }).click();
await field(page, "Порядок в каталоге").fill("90");
await field(page, "Сайт компании").fill("https://tarjeta-prueba.example.test/");
await field(page, "Сайт, как подписать").fill("tarjeta-prueba.example.test");
await field(page, "Название продукта (необязательный)").fill("Tarjeta de Crédito Prueba");
await field(page, "Текст кнопки").fill("Solicitar en Tarjeta Prueba");
await field(page, "Razón social").fill("Banco Tarjeta Prueba, S.A., Institución de Banca Múltiple");
await field(page, "SEO: заголовок вкладки (title) (необязательный)").fill("Tarjeta de Crédito Prueba: CAT y requisitos · FinTienda");
await field(page, "SEO: описание (description) (необязательный)").fill("Tarjeta de Crédito Prueba sin anualidad: CAT promedio 99.9% sin IVA. Requisitos y quién la emite.");
await field(page, "Заголовок страницы (H1) (необязательный)").fill("Tarjeta de Crédito Prueba");
await field(page, "Первый абзац (необязательный)").fill("La Tarjeta de Crédito Prueba no cobra anualidad y tiene un CAT promedio de 99.9% sin IVA, según su sitio.");
await page.getByRole("button", { name: "Добавить главные цифры" }).click();
await field(page, "Подпись").first().fill("CAT promedio");
await field(page, "Значение").first().fill("99.9%");
await field(page, "Юридический текст (CAT и условия) (необязательный)").fill("CAT PROMEDIO 99.9% sin IVA. Para fines informativos y de comparación. Calculado al 1 de diciembre de 2026.");
await publish(page);
const tarjF = path.join(SITE, "content/empresas/tarjeta-prueba.json");
const tj = JSON.parse(await waitFile(tarjF));
assert.equal(tj.tipo, "tarjeta"); assert.equal(tj.publicar, true); assert.equal(tj.producto, "Tarjeta de Crédito Prueba");
assert.equal(tj.datos[0].dt, "CAT promedio"); assert.match(tj.leyenda, /CAT PROMEDIO 99\.9% sin IVA/);
ok("новая кредитная карта из админки: тип «Кредитная карта», цифры и юридический текст CAT сохраняются в content/empresas/tarjeta-prueba.json");

// 3. an article: long title and description with a colon (folded YAML), body in Markdown, draft off
await openForm(page, "#/collections/articulos/new", "title-field");
const T = "¿Qué es el CAT y por qué cambia tanto entre un préstamo y otro?";
const D = "El CAT (costo anual total) suma intereses, comisiones y seguros: sirve para comparar préstamos y tarjetas con una sola cifra, en porcentaje anual.";
await field(page, "Заголовок").fill(T);
await field(page, "Описание").fill(D);
await field(page, "Адрес").fill("que-es-el-cat-prueba");
assert.match(await field(page, "Дата публикации").inputValue(), /^\d{4}-\d{2}-\d{2}$/, "дата публикации не подставилась сама");
await page.getByRole("switch", { name: "Черновик" }).click();
assert.ok(await page.getByText("Форматированный текст", { exact: true }).isVisible(), "нет переключателя визуального режима");
const editor = page.locator('[data-slate-editor="true"]').last();
await editor.click();
for (const line of ["El CAT es el costo anual total de un crédito, en porcentaje. Compara el CAT de [Credmex](/emisores/credmex/) y el de otras empresas en la [metodología](/metodologia/).", "", "## ¿Qué incluye el CAT?", "", "Intereses, comisiones y seguros obligatorios.", "", "## Preguntas frecuentes", "", "### ¿El CAT incluye IVA?", "", "Depende de la empresa: revisa la leyenda junto al CAT."]) {
  if (line) await page.keyboard.type(line);
  await page.keyboard.press("Enter");
}
await page.waitForTimeout(400);
await page.screenshot({ path: `${SHOTS}/admin_article.png` });
await publish(page);
const artF = path.join(SITE, "content/articulos/que-es-el-cat-prueba.md");
const art = await waitFile(artF);
const fm = JSON.parse(execFileSync("python3", ["-c", `import sys, json
import importlib.util as u; s = u.spec_from_file_location("b", "seo/build_site.py"); b = u.module_from_spec(s); s.loader.exec_module(b)
m, body = b.yaml_frontmatter(open(${JSON.stringify(artF)}, encoding="utf-8").read()); m["_body"] = body; print(json.dumps(m))`], { cwd: SITE, encoding: "utf8" }));
assert.equal(fm.title, T); assert.equal(fm.description, D); assert.equal(String(fm.draft), "false");
assert.ok(fm._body.includes("## Preguntas frecuentes") && fm._body.includes("(/emisores/credmex/)"), fm._body);
ok(`статья: заголовок и описание с двоеточием читаются сборкой без потерь (файл:\n${art.split("\n").slice(0, 12).map((l) => "        " + l).join("\n")}\n        …)`);

// 4. home page text
const poF = path.join(SITE, "content/portada.json");
await openForm(page, "#/collections/sitio/entries/portada", "seo_titulo-field", JSON.parse(fs.readFileSync(poF, "utf8")).seo_titulo);
await field(page, "Главный заголовок").fill("Tarjetas, préstamos y cuentas: los costos, a la vista");
await publish(page);
await waitFile(poF, (s) => s.includes("los costos, a la vista"));
ok("главная: заголовок поменяли в админке");

// 4b. service pages: the privacy notice is edited in the admin too (after the lawyer's review)
const pvF = path.join(SITE, "content/paginas/privacidad.md");
await openForm(page, "#/collections/paginas/entries/privacidad", "title-field", "Aviso de Privacidad Integral");
await field(page, "Заголовок страницы").fill("Aviso de Privacidad Integral de FinTienda");
await page.getByRole("switch", { name: "Черновик для юриста" }).click();
await publish(page);
const pv = await waitFile(pvF, (t) => t.includes("Integral de FinTienda"));
assert.ok(/borrador: false/.test(pv) && pv.includes("## 1. Responsable") && pv.includes("rastreo") && pv.includes("](mailto:privacidad@fintienda.mx)"), pv.slice(0, 600));
ok("Aviso de Privacidad: заголовок и «черновик» поменяли в админке, текст с разделами и ссылками цел");
assert.deepEqual(page.errors.filter((e) => !/favicon|404 \(Not Found\)/.test(e)), [], page.errors.join("\n"));
ok("ни одной ошибки в консоли админки");

// 5. the real build on what the admin saved
const out = execFileSync("python3", ["seo/build_site.py"], { cwd: SITE, encoding: "utf8" });
const pub = (p) => fs.readFileSync(path.join(SITE, "public", p), "utf8");
assert.ok(pub("emisores/banco-prueba/index.html").includes("Cuenta Banco Prueba"));
const home = pub("index.html");
assert.ok(home.includes('href="/emisores/banco-prueba/"') && home.includes('src="/uploads/logo-banco-prueba.png"'), "карточки или логотипа нет на главной");
assert.ok(home.includes("Tarjetas, préstamos y cuentas: los costos, a la vista"), "заголовок главной не обновился");
const ofertas = fs.readFileSync(path.join(SITE, "netlify/lib/ofertas.gen.mjs"), "utf8");
assert.ok(ofertas.includes('"tracking": "https://track.example.test/c/credmex?sub=1"') && ofertas.includes('"banco-prueba"'), "ofertas.gen.mjs не обновился: /go/ вёл бы по старой ссылке");
assert.ok(!/\/go\//.test(pub("_redirects")), "в _redirects остались старые правила /go/");
const vxp = pub("emisores/vexi/index.html");
assert.ok(vxp.includes("Tu primera tarjeta de crédito, sin historial") && vxp.includes("CAT PROMEDIO 97.1% Sin IVA") && vxp.includes('id="f2"') && vxp.includes('id="curp"')
  && vxp.includes("window.FT_VARIANTES") && vxp.includes("Lo que dicen clientes de Vexi"), "страница Vexi не пересобралась из карточки");
const g = pub("blog/que-es-el-cat-prueba/index.html");
assert.ok(g.includes("por qué cambia tanto"), "статья не собралась");
assert.ok(g.includes('<a href="/emisores/credmex/">Credmex</a>'), "ссылка из Markdown не стала ссылкой");
assert.ok(pub("sitemap.xml").includes("/emisores/banco-prueba/"));
const pvp = pub("privacidad/index.html");
assert.ok(pvp.includes("<h1>Aviso de Privacidad Integral de FinTienda</h1>") && !pvp.includes("BORRADOR") && (pvp.match(/<h2/g) || []).length === 8
  && pvp.includes("<!--ft:rastreo-->") && pvp.includes("No usamos cookies publicitarias") && (pvp.match(/<blockquote/g) || []).length === 2, "Aviso de Privacidad не пересобрался из админки");
const tp = pub("emisores/tarjeta-prueba/index.html");
assert.ok(tp.includes("Tarjeta de Crédito Prueba") && tp.includes("Quién emite la tarjeta") && tp.includes("CAT PROMEDIO 99.9% sin IVA"), "страница карты собралась не полностью");
assert.ok(home.includes('href="/emisores/tarjeta-prueba/"') && pub("sitemap.xml").includes("/emisores/tarjeta-prueba/"), "карты нет на главной или в sitemap");
// a new card of a company without a Sync link or API is "another brand": by the site settings its page leads to Vexi, and says so
assert.ok(tp.includes('id="lf"') && tp.includes('data-producto="vexi"') && tp.includes('data-origen="tarjeta-prueba"') && tp.includes('href="#solicitud"')
  && tp.includes("Esta solicitud es para <b>Tarjeta Vexi American Express") && tp.includes("Solicitar Vexi en línea") && tp.includes("Otra opción: Tarjeta Vexi"), "страница новой карты (не клиента) не ведёт на Vexi");
const bp = pub("emisores/banco-prueba/index.html");
assert.ok(!bp.includes("data-origen="), "страница займа не должна никуда вести: в настройках для займов клиент не задан");
ok("сборка: страницы /emisores/banco-prueba/ и /emisores/tarjeta-prueba/, карточки на главной, новый заголовок, новая карта не-клиента ведёт на Vexi, страница Vexi из карточки (2 шага, CURP), трекинг для /go/ в ofertas.gen.mjs, статья /blog/…/, sitemap");
console.log(out.split("\n").filter((l) => /статья|карточек|Готово/.test(l)).map((l) => "      " + l.trim()).join("\n"));

// 6. «Статус сайта»: the admin's feedback after a build
const st = pub("admin/estado/index.html");
assert.ok(st.includes("que-es-el-cat-prueba.md") && st.includes("noindex") && st.includes("Что исправить"), "в статусе нет статьи и подсказок");
assert.ok(st.includes('href="/emisores/banco-prueba/"') && st.includes("Скрытые карточки (2)"), "в статусе нет карточек");
assert.ok(!st.includes("нет трекинг-ссылки"), "предупреждения о трекинге неверны: у всех офферов Sync есть ссылка, а у карт без оффера предупреждения быть не должно");
await page.goto(`${BASE}/admin/`);
assert.equal(await page.getByRole("link", { name: "Статус сайта" }).getAttribute("href"), "/admin/estado/");
const stPage = await (await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true })).newPage();
await stPage.goto(`${BASE}/admin/estado/`);
await stPage.locator("details").first().click();
await stPage.screenshot({ path: `${SHOTS}/admin_estado_phone.png`, fullPage: true });
ok("«Статус сайта» (/admin/estado/): статья с оценкой и что исправить, карточки, скрытые, предупреждения; ссылка в админке");

// 7. phone
const phone = await openAdmin({ width: 390, height: 844 });
await phone.screenshot({ path: `${SHOTS}/admin_list_phone.png` });
await phone.goto(`${BASE}/admin/#/collections/empresas/entries/credmex`);
await field(phone, "Бренд").waitFor();
await phone.waitForTimeout(800);
await phone.screenshot({ path: `${SHOTS}/admin_edit_phone.png` });
const overflow = await phone.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
const input = await field(phone, "Бренд").boundingBox();
const pubBtn = await phone.getByText(/^Опубликовано$|^Опубликовать$/).first().boundingBox();
assert.ok(overflow <= 0 && input.x + input.width <= 390, `форма шире экрана телефона: ${JSON.stringify(input)}`);
assert.ok(pubBtn && pubBtn.x + pubBtn.width <= 390, `кнопка публикации за краем экрана: ${JSON.stringify(pubBtn)}`);
ok("телефон: список и форма по ширине экрана, кнопка «Опубликовать» видна без прокрутки вбок");

if (process.env.KEEP) { console.log(`\nкопия сайта оставлена: ${SITE}`); await new Promise(() => {}); }
await browser.close(); proxy.kill(); web.close();
fs.rmSync(SITE, { recursive: true, force: true }); fs.rmSync(logo, { force: true });
console.log(`\nВсе ${n} проверок админки пройдены.`);

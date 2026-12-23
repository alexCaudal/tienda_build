// Google Sheets mirror test with a fake Google API (token endpoint + values API), real RS256 signing.
import crypto from "node:crypto";
import assert from "node:assert/strict";

const { privateKey, publicKey } = crypto.generateKeyPairSync("rsa", { modulusLength: 2048 });
Object.assign(process.env, {
  GSHEET_ID: "SHEET123", GSHEET_TAB: "Leads", GOOGLE_SA_EMAIL: "bot@caudal.iam.gserviceaccount.com",
  GOOGLE_SA_PRIVATE_KEY: privateKey.export({ type: "pkcs8", format: "pem" }).replace(/\n/g, "\\n"), // as pasted in Netlify UI
});
const grid = []; // fake sheet rows
const calls = [];
globalThis.fetch = async (url, init = {}) => {
  url = String(url); calls.push(`${init.method || "GET"} ${url.replace(/^https:\/\/[^/]+/, "")}`);
  const ok = (j) => new Response(JSON.stringify(j), { status: 200 });
  if (url.startsWith("https://oauth2.googleapis.com/token")) {
    const jwt = new URLSearchParams(init.body).get("assertion");
    const [h, c, s] = jwt.split(".");
    const valid = crypto.createVerify("RSA-SHA256").update(`${h}.${c}`).verify(publicKey, Buffer.from(s, "base64url"));
    assert.ok(valid, "JWT signature must verify");
    assert.equal(JSON.parse(Buffer.from(c, "base64url")).scope, "https://www.googleapis.com/auth/spreadsheets");
    return ok({ access_token: "ya29.fake", expires_in: 3600 });
  }
  assert.equal(init.headers.authorization, "Bearer ya29.fake");
  const u = new URL(url); const range = decodeURIComponent(u.pathname.split("/values/")[1] || "");
  if (range === "Leads!A1:AA1" && !init.method) return ok({ values: grid[0] ? [grid[0]] : undefined });
  if (range === "Leads!A1:AA1" && init.method === "PUT") { grid[0] = JSON.parse(init.body).values[0]; return ok({}); }
  if (range === "Leads!A:A") return ok({ values: grid.map((r) => [r[0]]) });
  if (range.startsWith("Leads!A:AA:append")) { grid.push(JSON.parse(init.body).values[0]); return ok({ updates: {} }); }
  const m = range.match(/^Leads!A(\d+):AA\1$/);
  // like the real API: only A–AA are written, cells to the right (call-center notes) stay
  if (m && init.method === "PUT") { const i = Number(m[1]) - 1, v = JSON.parse(init.body).values[0]; grid[i] = [...v, ...(grid[i] || []).slice(v.length)]; return ok({}); }
  return new Response("unexpected " + range, { status: 500 });
};

const { upsertLeadRow, HEADERS } = await import("../netlify/lib/sheets.mjs");
const lead = { id: "L-1", created_at: new Date().toISOString(), updated_at: new Date().toISOString(), status: "paso1",
  contact: { nombres: "Ana María", ap_paterno: "Gómez", celular: "5512345678", email: "ana@test.mx" },
  consent: { accepted: true, at: new Date().toISOString() }, attribution: { clickid: "CLK-1", utm_content: "vx_a_primera_1080x1080_v1" }, events: [] };

let r = await upsertLeadRow(lead);
assert.deepEqual(grid[0], HEADERS); assert.equal(grid.length, 2); assert.equal(r.appended, true);
grid[1][27] = "llamar mañana"; // call center note in column AB
lead.status = "enviado"; lead.ext = { id: "abc", url: "https://solicitud.intravexi.mx?email=ana@test.mx" };
grid.splice(1, 0, ["L-0", "otro lead"]);  // agent inserted/sorted rows above
r = await upsertLeadRow(lead);
assert.equal(r.updated, 3); assert.equal(grid[2][2], "vexi"); assert.equal(grid[2][3], "enviado"); assert.equal(grid[2][16], lead.ext.url);
assert.equal(grid[2][4], "esperar 2 h; si no hay avance en Vexi, llamar para ayudar"); assert.equal(grid[2][25], "");
assert.equal(grid[2][27], "llamar mañana"); assert.equal(HEADERS.length, 27);
console.log("  ✓ header escrito una vez, fila nueva por lead, actualización encuentra la fila por lead_id aunque se movió");
lead.status = "rechazado"; lead.consent = { ...lead.consent, marketing: true, marketing_scope: "solo_si_rechazo" };
r = await upsertLeadRow(lead);
assert.equal(grid[2][4], "llamar: ofrecer otras opciones"); assert.equal(grid[2][25], "sí, si Vexi rechaza"); assert.equal(grid[2][27], "llamar mañana");
console.log("  ✓ rechazo con «Sí»: accion = «llamar: ofrecer otras opciones»; la nota del agente en AB sigue intacta");

globalThis.fetch = async () => { throw new Error("network down"); };
r = await upsertLeadRow({ ...lead, status: "activado" });
assert.equal(r.error, true);
console.log("  ✓ si Google falla, no lanza error (el usuario no se entera, el lead ya está en la base)");
console.log(`\nsheets: ${calls.length} llamadas simuladas, firma JWT verificada`);

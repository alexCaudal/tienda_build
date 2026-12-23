// Google Sheets mirror for the call center: one row per lead, found by lead_id (column A),
// so sorting/filtering by agents is safe. Columns after AA are left for the call center's own notes.
import crypto from "node:crypto";
import { CONFIG, sheetsConfigured } from "./config.mjs";
import { actionHint } from "./providers/index.mjs";
import { OFERTAS } from "./ofertas.gen.mjs";

export const HEADERS = [
  "lead_id", "fecha_alta", "producto", "estado", "accion", "nombre", "ap_paterno", "ap_materno", "celular", "email",
  "curp", "cp", "fecha_nac", "sexo", "entidad_nac", "id_externo", "url_continuacion", "ultimo_evento",
  "error", "creativo", "utm_campaign", "utm_source", "clickid", "pid", "consentimiento", "ofertas_otros", "actualizado",
];
const LAST_COL = "AA"; // 27 columns; the call center writes from AB onwards

const product = (l) => l.product || "vexi";
const brand = (l) => OFERTAS[product(l)]?.marca || product(l);

/** What the call center should do with this lead now. Other products are offered only when the person said yes:
 *  the optional box (one-step forms) or the explicit question in step 2 (only after a decline). */
export function nextAction(l) {
  const okOffers = l.consent?.marketing === true;
  const M = brand(l);
  const hint = actionHint(l.provider || product(l), l.status);
  if (hint) return hint;
  switch (l.status) {
    case "activado": return `no llamar: ya es cliente de ${M}`;
    case "convertido": return okOffers ? `no llamar por ${M}: meta alcanzada; puede ofrecer otras opciones` : `no llamar: meta alcanzada en ${M}`;
    case "aprobado": return `llamar: ayudar a terminar el trámite en ${M}`;
    case "rechazado": return okOffers ? "llamar: ofrecer otras opciones" : "no llamar: no autorizó otras ofertas";
    case "completada": return "esperar 24 h; si no hay aprobación, llamar para conocer la respuesta";
    case "iniciada": return `llamar: ayudar a terminar en ${M}`;
    case "paso1": return "llamar: ayudar a terminar la solicitud";
    case "error_api": return `llamar: ayudar a terminar en ${M}`;
    case "pendiente_api": return `llamar: confirmar si terminó en ${M}`;
    case "enviado": return `esperar 2 h; si no hay avance en ${M}, llamar para ayudar`;
    case "duplicado": return "no llamar: ver la solicitud original";
    // went on to the company's own site; we only know they left their details
    case "redirigido": return okOffers ? `llamar en 24 h: ¿terminó en ${M}? si no lo aprobaron, ofrecer otras opciones`
      : `llamar en 24 h: ¿terminó en ${M}? ayudar si se atoró (no ofrecer otros productos)`;
    default: return `revisar el evento de ${M}`;
  }
}

export function offersLabel(l) {
  if (l.consent?.marketing === true) return l.consent.marketing_scope === "solo_si_rechazo" ? `sí, si ${brand(l)} rechaza` : "sí";
  if (l.consent?.marketing === false) return "no";
  return ""; // not asked yet (left at step 1)
}

export function leadToRow(l) {
  const a = l.attribution || {}, c = l.contact || {}, i = l.identity || {};
  const lastEvt = (l.events || []).at(-1);
  const fmt = (iso) => (iso ? new Date(iso).toLocaleString("es-MX", { timeZone: "America/Mexico_City" }) : "");
  const evt = lastEvt ? `${lastEvt.label ? (/^\d+$/.test(lastEvt.code) ? `${lastEvt.code} (${lastEvt.label})` : lastEvt.label) : lastEvt.code || "evento"}, ${fmt(lastEvt.at)}` : "";
  return [
    l.id, fmt(l.created_at), product(l), l.status, nextAction(l), c.nombres || "", c.ap_paterno || "", c.ap_materno || "", c.celular || "", c.email || "",
    i.curp || "", i.cp || "", i.fecha_nac || "", i.sexo || "", i.entidad || "", l.ext?.id || "", l.ext?.url || "", evt,
    l.error ? `${l.error.status || ""} ${l.error.message || ""}`.trim() : "",
    a.utm_content || a.ang || "", a.utm_campaign || "", a.utm_source || "", a.clickid || "", a.pid || "",
    l.consent?.accepted ? `sí, ${fmt(l.consent.at)}` : "no", offersLabel(l), fmt(l.updated_at),
  ];
}

const b64url = (b) => Buffer.from(b).toString("base64").replace(/=+$/, "").replace(/\+/g, "-").replace(/\//g, "_");
let tokenCache = { token: null, exp: 0 };

async function accessToken() {
  const now = Math.floor(Date.now() / 1000);
  if (tokenCache.token && tokenCache.exp - 60 > now) return tokenCache.token;
  const head = b64url(JSON.stringify({ alg: "RS256", typ: "JWT" }));
  const claim = b64url(JSON.stringify({
    iss: CONFIG.sheets.saEmail, scope: "https://www.googleapis.com/auth/spreadsheets",
    aud: "https://oauth2.googleapis.com/token", iat: now, exp: now + 3600,
  }));
  const sig = crypto.createSign("RSA-SHA256").update(`${head}.${claim}`).sign(CONFIG.sheets.saKey);
  const res = await fetch("https://oauth2.googleapis.com/token", {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ grant_type: "urn:ietf:params:oauth:grant-type:jwt-bearer", assertion: `${head}.${claim}.${b64url(sig)}` }),
  });
  if (!res.ok) throw new Error(`google token ${res.status}`);
  const j = await res.json();
  tokenCache = { token: j.access_token, exp: now + (j.expires_in || 3600) };
  return tokenCache.token;
}

async function api(pathAndQuery, init = {}) {
  const res = await fetch(`https://sheets.googleapis.com/v4/spreadsheets/${CONFIG.sheets.id}${pathAndQuery}`, {
    ...init,
    headers: { authorization: `Bearer ${await accessToken()}`, "content-type": "application/json", ...(init.headers || {}) },
  });
  if (!res.ok) throw new Error(`sheets ${res.status}: ${(await res.text()).slice(0, 200)}`);
  return res.json();
}

const tab = () => encodeURIComponent(CONFIG.sheets.tab);
let headerChecked = false;

async function ensureHeader() {
  if (headerChecked) return;
  const r = await api(`/values/${tab()}!A1:${LAST_COL}1`);
  if (!r.values || !r.values[0] || r.values[0].join("|") !== HEADERS.join("|")) {
    await api(`/values/${tab()}!A1:${LAST_COL}1?valueInputOption=RAW`, { method: "PUT", body: JSON.stringify({ values: [HEADERS] }) });
  }
  headerChecked = true;
}

/** Insert or update the lead's row. Never throws: the user flow must not depend on Sheets. */
export async function upsertLeadRow(lead) {
  if (!sheetsConfigured()) return { skipped: true };
  try {
    await ensureHeader();
    const col = await api(`/values/${tab()}!A:A`);
    const idx = (col.values || []).findIndex((r) => r[0] === lead.id);
    const row = leadToRow(lead);
    if (idx >= 0) {
      const n = idx + 1;
      await api(`/values/${tab()}!A${n}:${LAST_COL}${n}?valueInputOption=RAW`, { method: "PUT", body: JSON.stringify({ values: [row] }) });
      return { updated: n };
    }
    await api(`/values/${tab()}!A:${LAST_COL}:append?valueInputOption=RAW&insertDataOption=INSERT_ROWS`, { method: "POST", body: JSON.stringify({ values: [row] }) });
    return { appended: true };
  } catch (e) {
    console.error("sheets_error", lead.id, String(e.message || e).slice(0, 200));
    return { error: true };
  }
}

/** Retention: blank the system columns of a deleted lead (the agents' own columns are theirs to clean). Never throws. */
export async function clearLeadRow(leadId) {
  if (!sheetsConfigured()) return { skipped: true };
  try {
    const col = await api(`/values/${tab()}!A:A`);
    const idx = (col.values || []).findIndex((r) => r[0] === leadId);
    if (idx < 0) return { missing: true };
    await api(`/values/${tab()}!A${idx + 1}:${LAST_COL}${idx + 1}:clear`, { method: "POST", body: "{}" });
    return { cleared: idx + 1 };
  } catch (e) {
    console.error("sheets_error", leadId, String(e.message || e).slice(0, 200));
    return { error: true };
  }
}

// Vexi APISOL-AFILIADOS client (spec: documentacion (1).yaml, OpenAPI 3.1, v1.0).
import { CONFIG } from "./config.mjs";
import { STATES, foldText } from "./curp.mjs";

async function vexiFetch(path, { method = "GET", body } = {}) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), CONFIG.timeoutMs);
  try {
    const res = await fetch(`${CONFIG.vexiBase}${path}`, {
      method,
      signal: ctrl.signal,
      headers: { authorization: `Bearer ${CONFIG.vexiToken}`, accept: "application/json", ...(body ? { "content-type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch { data = { raw: text.slice(0, 500) }; }
    return { ok: res.ok, status: res.status, data };
  } catch (e) {
    return { ok: false, status: 0, data: { message: e.name === "AbortError" ? "timeout" : String(e.message || e) } };
  } finally {
    clearTimeout(timer);
  }
}

// ---- catalogs (cached per warm function instance) -------------------------------------------
let catalogCache = { at: 0, data: null };
export async function getCatalogs() {
  if (catalogCache.data && Date.now() - catalogCache.at < 6 * 3600e3) return catalogCache.data;
  const [g, e, n, p] = await Promise.all([
    vexiFetch("/v1/pre-solicitudes/catalogo/genero/"),
    vexiFetch("/v1/pre-solicitudes/catalogo/estados-mexico/"),
    vexiFetch("/v1/pre-solicitudes/catalogo/nacionalidades/"),
    vexiFetch("/v1/pre-solicitudes/catalogo/paises/"),
  ]);
  const data = {
    generos: (g.ok && g.data?.generos) || [],
    estados: (e.ok && e.data?.estados_mexico) || [],
    nacionalidades: (n.ok && n.data?.nacionalidades) || [],
    paises: (p.ok && p.data?.paises) || [],
  };
  if (data.generos.length || data.estados.length) catalogCache = { at: Date.now(), data };
  return data;
}

function matchGenero(sex, generos) {
  const want = sex === "H" ? /hombre|masc/ : sex === "M" ? /mujer|fem/ : /no binari|otro|x/;
  const hit = generos.find((g) => want.test(foldText(g.descripcion)));
  if (!hit) return null;
  return CONFIG.generoFormat === "clave" ? String(hit.clave).slice(0, 5) : String(hit.id).slice(0, 5);
}

function matchEstado(code, estados) {
  if (!code || code === "NE") return null;
  const byClave = estados.find((e) => String(e.clave).toUpperCase() === code);
  if (byClave) return byClave.id_estado;
  const names = STATES[code] || [];
  const byName = estados.find((e) => names.includes(foldText(e.nombre_estado).replace(/^estado de /, "")) || names.includes(foldText(e.nombre_estado)));
  return byName ? byName.id_estado : null;
}

const isMexico = (s) => /^mex/.test(foldText(s));
const matchNacionalidadMx = (list) => list.find((n) => ["MX", "MEX"].includes(String(n.clave).toUpperCase()) || /mexican/.test(foldText(n.nacionalidad)))?.id_nacionalidad ?? null;
const matchPaisMx = (list) => list.find((p) => ["MX", "MEX", "484"].includes(String(p.clave).toUpperCase()) || isMexico(p.pais))?.id_pais ?? null;

// ---- payload --------------------------------------------------------------------------------
const compact = (o) => {
  const out = {};
  for (const [k, v] of Object.entries(o)) {
    if (v === null || v === undefined || v === "") continue;
    if (typeof v === "object" && !Array.isArray(v)) { const c = compact(v); if (Object.keys(c).length) out[k] = c; }
    else out[k] = v;
  }
  return out;
};

function nowMx() {
  // ISO 8601 with Mexico City offset (UTC-6, no DST since 2022)
  const d = new Date(Date.now() - 6 * 3600e3);
  return d.toISOString().replace(/\.\d{3}Z$/, "-06:00");
}

export function affiliateId(lead) {
  const v = CONFIG.affiliateIdMode === "lead_id" ? lead.id : lead.attribution?.clickid || lead.id;
  return String(v).slice(0, 120);
}

export function buildPresolicitud(lead, cat = {}) {
  const c = lead.contact, i = lead.identity || {};
  const bornInMexico = i.state && i.state !== "NE";
  return compact({
    email: c.email,
    fecha_hora_envio: nowMx(),
    cod_ref: CONFIG.codRef,
    id_afiliado_env: affiliateId(lead),
    // "visible" is Vexi-only per spec: never sent.
    prospecto: {
      primer_nombre: c.primer_nombre,
      segundo_nombre: c.segundo_nombre,
      ap_paterno: c.ap_paterno,
      ap_materno: c.ap_materno,
      fecha_nac: i.fecha_nac,
      genero: i.sex ? matchGenero(i.sex, cat.generos || []) : null,
      CURP: i.curp,
      RFC: CONFIG.sendRfc10 && i.curp ? i.curp.slice(0, 10) : null,
      id_entidad_nac: matchEstado(i.state, cat.estados || []),
      id_nacionalidad: bornInMexico ? matchNacionalidadMx(cat.nacionalidades || []) : null,
      id_pais_nacimiento: bornInMexico ? matchPaisMx(cat.paises || []) : null,
    },
    direccion: { cp: i.cp },
    telefono: { celular: c.celular, lada: "52" },
  });
}

export async function createPresolicitud(payload) {
  return vexiFetch("/v1/pre-solicitudes/", { method: "POST", body: payload });
}

// ---- URLs -----------------------------------------------------------------------------------
export function trackingUrl(attr = {}) {
  const u = new URL(CONFIG.trackingBase);
  for (const [k, v] of Object.entries(CONFIG.trackingFixed)) u.searchParams.set(k, v);
  u.searchParams.set("utm_campaign", attr.utm_campaign || "caudal_lp");
  u.searchParams.set("utm_content", attr.utm_content || "lp_form");
  u.searchParams.set("trackid", attr.clickid || "");
  u.searchParams.set("pub_id", attr.pid || "");
  return u.toString();
}

export function continuationUrl(vexiUrl, lead) {
  if (!vexiUrl) return trackingUrl(lead.attribution);
  if (!CONFIG.appendAttributionToUrl) return vexiUrl;
  const u = new URL(vexiUrl);
  u.searchParams.set("codRef", String(CONFIG.codRef));
  if (lead.attribution?.clickid) u.searchParams.set("trackid", lead.attribution.clickid);
  if (lead.attribution?.pid) u.searchParams.set("pub_id", lead.attribution.pid);
  return u.toString();
}

import { staging, international } from "./phone.mjs";
// Input normalization + validation for the two form steps. Error texts are shown to the user.
const NAME_RE = /^[A-Za-zÁÉÍÓÚÜÑáéíóúüñ' .-]+$/;
const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;

const clean = (v, max = 200) => String(v ?? "").replace(/\s+/g, " ").trim().slice(0, max);

export function normalizePhone(v) {
  if (staging()) return international(v);
  let d = String(v ?? "").replace(/\D/g, "");
  if (d.length === 13 && d.startsWith("521")) d = d.slice(3);
  else if (d.length === 12 && d.startsWith("52")) d = d.slice(2);
  return d;
}

export function validateStep1(body) {
  const errors = {};
  const nombres = clean(body.nombres, 100);
  const ap_paterno = clean(body.ap_paterno, 50);
  const ap_materno = clean(body.ap_materno, 50);
  const celular = normalizePhone(body.celular);
  const email = clean(body.email, 150).toLowerCase();

  if (nombres.length < 2 || !NAME_RE.test(nombres)) errors.nombres = "Escribe tu nombre.";
  if (ap_paterno.length < 2 || !NAME_RE.test(ap_paterno)) errors.ap_paterno = "Escribe tu apellido paterno.";
  if (ap_materno && !NAME_RE.test(ap_materno)) errors.ap_materno = "Revisa tu apellido materno.";
  if (staging()) {
    if (!celular) errors.celular = "Incluye + y el código de país (8 a 15 dígitos).";
  } else if (!/^\d{10}$/.test(celular) || /^(\d)\1{9}$/.test(celular)) errors.celular = "Escribe tu celular a 10 dígitos.";
  if (email.length < 6 || !EMAIL_RE.test(email)) errors.email = "Escribe un correo válido.";
  if (body.consent !== true) errors.consent = "Necesitamos tu autorización para continuar.";

  const [primer_nombre, ...resto] = nombres.split(" ");
  return {
    ok: Object.keys(errors).length === 0,
    errors,
    value: {
      nombres, primer_nombre: (primer_nombre || "").slice(0, 50), segundo_nombre: resto.join(" ").slice(0, 100) || null,
      ap_paterno, ap_materno: ap_materno || null, celular, email,
    },
  };
}

export function validateCp(v) {
  const cp = String(v ?? "").replace(/\D/g, "");
  return /^\d{5}$/.test(cp) && !cp.startsWith("00") ? cp : null;
}

const ATTR_KEYS = ["clickid", "pid", "utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term",
  "ang", "ab", "fbclid", "gclid", "gbraid", "wbraid", "ttclid", "landing", "referrer", "mode"];

export function pickAttribution(a = {}) {
  const out = {};
  for (const k of ATTR_KEYS) if (a[k]) out[k] = clean(a[k], k === "landing" || k === "referrer" ? 500 : 200);
  return out;
}

// Answers given before the form (card finder, the question on another brand's page): short codes only.
export function pickProfile(p) {
  if (!p || typeof p !== "object" || Array.isArray(p)) return null;
  const out = {};
  for (const [k, val] of Object.entries(p).slice(0, 8)) {
    if (/^[a-z_]{2,20}$/.test(k) && /^[a-z0-9_]{1,24}$/.test(String(val))) out[k] = String(val);
  }
  return Object.keys(out).length ? out : null;
}

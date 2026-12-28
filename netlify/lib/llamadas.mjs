import { staging, international } from "./phone.mjs";
// Call-center rules, with no storage in them: who should be called and why, what a reported result means,
// and the CSV formats used to exchange lists with a call platform (FlameReach takes a CSV/Excel upload and
// gives back a file of outcomes per contact).
import crypto from "node:crypto";
import { OFERTAS } from "./ofertas.gen.mjs";

const env = (k, d = "") => String(process.env[k] ?? d).trim();
export const CC = {
  token: () => env("CC_TOKEN"),
  maxIntentos: () => parseInt(env("CC_MAX_INTENTOS", "4"), 10),
  bloqueoHoras: () => parseInt(env("CC_BLOQUEO_HORAS", "24"), 10),
  // also follow up people who went to a company's site without an API (we cannot see what happened there)
  incluirRedirigidos: () => env("CC_INCLUIR_REDIRIGIDOS", "false") === "true",
  // a person with two applications: after a call about one of them, the other waits this many hours
  pausaHoras: () => parseInt(env("CC_PAUSA_HORAS", "12"), 10),
  // how the phone is written in the list for the platform: +52XXXXXXXXXX (default) | 52XXXXXXXXXX | XXXXXXXXXX
  telFormato: () => env("CC_TEL_FORMATO", "+52"),
};
export function formatPhone(celular) {
  if (staging()) return international(celular);
  const d = String(celular ?? "").replace(/\D/g, "").slice(-10);
  if (d.length !== 10) return "";
  const f = CC.telFormato();
  return f === "10" ? d : f === "52" ? `52${d}` : `+52${d}`;
}

// status → why to call and how long to wait first (minutes). A status missing here needs no call.
const PLAN = {
  paso1:         { motivo: "terminar_solicitud", espera_min: 20 },
  // the application did not reach the company through its API: the person went on through the tracking link,
  // so the call is the same as for an application that is already there — help to finish it at the company
  error_api:     { motivo: "ayudar_a_avanzar", espera_min: 10 },
  pendiente_api: { motivo: "ayudar_a_avanzar", espera_min: 60 },
  enviado:       { motivo: "ayudar_a_avanzar", espera_min: 120 },
  iniciada:      { motivo: "ayudar_a_avanzar", espera_min: 60 },
  completada:    { motivo: "conocer_respuesta", espera_min: 24 * 60 },
  aprobado:      { motivo: "activar_tarjeta", espera_min: 5 },
  rechazado:     { motivo: "otras_opciones", espera_min: 30, requiere_marketing: true },
};
const REDIRIGIDO = { motivo: "seguimiento", espera_min: 24 * 60 };

/** → { motivo, espera_min } or null (no call) */
export function callPlan(lead) {
  if (!lead || lead.consent?.accepted !== true) return null;
  if (lead.ft_followup) {
    return ["paso1", "redirigido", "pendiente_api", "error_api", "enviado", "iniciada"].includes(lead.status)
      ? { motivo: "ft_followup", espera_min: 5 } : null;
  }
  if (lead.status === "redirigido") return CC.incluirRedirigidos() ? REDIRIGIDO : null;
  if (!lead.provider || lead.provider === "redirect") return null; // products without an API: nothing to help with
  const p = PLAN[lead.status];
  if (!p) return null;
  if (p.requiere_marketing && lead.consent?.marketing !== true) return null;
  return p;
}

const brand = (lead) => OFERTAS[lead.product]?.marca || lead.product || "";
export function motivoLabel(motivo, lead) {
  const M = brand(lead);
  return {
    terminar_solicitud: `Ayudar a terminar la solicitud de ${M} en FinTienda`,
    ayudar_a_avanzar: `Ayudar a terminar el trámite en ${M}`,
    conocer_respuesta: `Conocer la respuesta de ${M}`,
    activar_tarjeta: `Ayudar a activar la tarjeta ${M} (pago de apertura)`,
    otras_opciones: `Ofrecer otras opciones: ${M} no aprobó y la persona autorizó`,
    seguimiento: `Preguntar si terminó el trámite en ${M}`,
  }[motivo] || motivo || "";
}

// ---- results ---------------------------------------------------------------------------------------
export const RESULTADOS = ["contactado", "promesa", "pagado", "no_contesta", "buzon", "reagendar", "no_interesa",
  "numero_equivocado", "no_llamar", "humano", "otro"];

const plain = (s) => String(s ?? "").toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "").trim();
// first match wins: the order matters ("unanswered" before "answered", "not paid" before "paid")
const SYNONYMS = [
  ["no_llamar", /no[ _-]?llamar|do[ _-]?not[ _-]?call|\bdnc\b|opt[ _-]?out|dar de baja|\bbaja\b/],
  ["numero_equivocado", /wrong|equivocad|not the (right )?person|no es la persona|invalid number|numero invalido/],
  ["buzon", /voice ?mail|buzon|answering machine|contestadora/],
  // the person rejected or cut the call: that is "did not pick up", not "not interested"
  ["no_contesta", /(call|llamada) (was )?(declined|rejected|rechazada)|hung ?up|colgo|cuelga/],
  ["no_contesta", /no[ _-]?answer|unanswered|not answered|sin respuesta|no[ _-]?contest|busy|ocupad|fail|no[ _-]?connect|unreachable|no localizado|fuera de servicio/],
  ["humano", /passed to|transfer|escal|humano|human|dispute|disputa|hardship|aclaracion/],
  ["contactado", /unpaid|not paid|sin pago|no ha pagado/],
  ["promesa", /promise|\bptp\b|promesa|compromiso/],
  ["pagado", /reported as paid|\bpaid\b|pagad|pago realizado|ya pago/],
  ["reagendar", /call ?back|reagend|later|mas tarde|volver a llamar|reschedul/],
  ["no_interesa", /not interested|no (le )?interes|declin|rechaz/],
  ["contactado", /answered|contact|complet|success|exito|\bok\b|atendid/],
];
export function normalizeResult(raw) {
  const s = plain(raw).replace(/_/g, " ");
  if (!s) return "otro";
  if (RESULTADOS.includes(s.replace(/ /g, "_"))) return s.replace(/ /g, "_");
  for (const [name, re] of SYNONYMS) if (re.test(s)) return name;
  return "otro";
}

const BACKOFF_MIN = [240, 1440, 2880]; // 4 h, next day, two days later
const addMin = (d, m) => new Date(d.getTime() + m * 60000);

/** What the queue does after a call. → { estado, intentos, proximo: Date|null } */
export function afterCall({ resultado, intentos = 0, proximo = null, fecha_promesa = null, ahora = new Date() }) {
  const n = intentos + 1;
  const retry = () => (n >= CC.maxIntentos()
    ? { estado: "agotado", intentos: n, proximo: null }
    : { estado: "pendiente", intentos: n, proximo: addMin(ahora, BACKOFF_MIN[Math.min(n - 1, BACKOFF_MIN.length - 1)]) });
  switch (resultado) {
    case "no_contesta": case "buzon": return retry();
    case "reagendar": return n >= CC.maxIntentos() ? retry() : { estado: "pendiente", intentos: n, proximo: proximo || addMin(ahora, 1440) };
    case "promesa": {
      // call again the day after the promised date (16:00 UTC = 10:00 in Mexico City) to confirm
      const d = fecha_promesa ? new Date(`${fecha_promesa}T16:00:00Z`) : null;
      const next = d && !Number.isNaN(d.getTime()) ? addMin(d, 1440) : addMin(ahora, 2880);
      return { estado: "pendiente", intentos: n, proximo: next < ahora ? addMin(ahora, 1440) : next };
    }
    case "no_llamar": return { estado: "no_llamar", intentos: n, proximo: null };
    case "humano": case "otro": return { estado: "humano", intentos: n, proximo: null };
    default: return { estado: "hecho", intentos: n, proximo: null }; // contactado, pagado, no_interesa, numero_equivocado
  }
}

// ---- CSV -------------------------------------------------------------------------------------------
const cell = (v) => { const s = String(v ?? ""); return /[",\n\r;]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
// A text that a spreadsheet would run as a formula (=, +, -, @ at the start) is written as plain text.
const safeText = (v) => { const s = String(v ?? ""); return /^[=+\-@\t\r]/.test(s) ? `'${s}` : s; };
export const toCsv = (rows) => rows.map((r) => r.map(cell).join(",")).join("\r\n") + "\r\n";

export function parseCsv(text) {
  const src = String(text ?? "").replace(/^﻿/, "");
  const first = src.split(/\r?\n/, 1)[0] || "";
  const sep = (first.match(/;/g) || []).length > (first.match(/,/g) || []).length ? ";" : (first.includes("\t") && !first.includes(",") ? "\t" : ",");
  const rows = []; let row = [], cur = "", inQ = false;
  for (let i = 0; i < src.length; i++) {
    const ch = src[i];
    if (inQ) {
      if (ch === '"') { if (src[i + 1] === '"') { cur += '"'; i++; } else inQ = false; } else cur += ch;
    } else if (ch === '"') inQ = true;
    else if (ch === sep) { row.push(cur); cur = ""; }
    else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && src[i + 1] === "\n") i++;
      row.push(cur); cur = "";
      if (row.some((c) => c.trim() !== "")) rows.push(row);
      row = [];
    } else cur += ch;
  }
  row.push(cur);
  if (row.some((c) => c.trim() !== "")) rows.push(row);
  return rows;
}

// Column names of the list we hand to the platform. CC_CSV_ENCABEZADOS renames them, same order, comma separated.
const EXPORT_KEYS = ["phone", "name", "amount", "due_date", "lead_id", "product", "reason", "attempts", "link"];
export function exportHeaders() {
  const custom = env("CC_CSV_ENCABEZADOS").split(",").map((s) => s.trim()).filter(Boolean);
  return custom.length === EXPORT_KEYS.length ? custom : EXPORT_KEYS;
}
export function exportRow(item) {
  // the phone goes as it is (it may start with "+"); every other text is made safe for spreadsheets
  return [item.telefono, safeText(item.nombre), item.importe ?? "", item.fecha_limite ?? "", item.lead_id, safeText(item.producto),
    safeText(item.motivo_texto), item.intentos, item.enlace ?? ""];
}

// Outcome file → our fields. Any of these header names is understood (case, accents and spaces do not matter).
const IMPORT_COLUMNS = {
  lead_id: ["lead_id", "leadid", "id_lead", "external_id", "externalid", "reference", "referencia", "customer_id"],
  telefono: ["phone", "phone_number", "telefono", "celular", "number", "msisdn", "to"],
  resultado: ["outcome", "result", "resultado", "status", "estado", "disposition", "call_outcome", "call_status"],
  fecha_promesa: ["promise_date", "ptp_date", "promised_date", "fecha_promesa", "payment_date", "fecha_pago"],
  duracion_s: ["duration", "duration_s", "duracion", "call_duration", "seconds"],
  notas: ["summary", "notes", "notas", "comment", "comentario", "resumen", "transcript_summary"],
  grabacion: ["recording", "recording_url", "grabacion", "audio"],
  proximo: ["callback_at", "next_call", "proximo", "proximo_intento", "reagendar_para"],
  // the platform's own id of the call and when it happened (both optional)
  clave: ["call_id", "callid", "id_llamada", "call_sid", "sid", "call_uuid", "conversation_id", "id"],
  fecha: ["call_date", "called_at", "call_time", "started_at", "start_time", "timestamp", "date", "fecha", "fecha_llamada", "created_at"],
};
const keyOf = (h) => plain(h).replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "");
export function importRows(text) {
  const rows = parseCsv(text);
  if (rows.length < 2) return [];
  const head = rows[0].map(keyOf);
  const at = {};
  for (const [field, names] of Object.entries(IMPORT_COLUMNS)) {
    const i = names.map((nm) => head.indexOf(nm)).find((x) => x >= 0);
    if (i !== undefined) at[field] = i;
  }
  return rows.slice(1).map((r) => {
    const o = {};
    for (const [field, i] of Object.entries(at)) if ((r[i] ?? "").trim() !== "") o[field] = r[i].trim();
    o.fila = Object.fromEntries(head.map((h, i) => [h || `col${i + 1}`, String(r[i] ?? "").slice(0, 500)]).slice(0, 40));
    // No call id in the file → the row itself is the fingerprint: uploading the same file twice changes nothing.
    o.clave = o.clave ? `id:${o.clave}` : `fila:${crypto.createHash("sha256").update(r.map((c) => String(c ?? "").trim()).join("\u241f")).digest("hex").slice(0, 40)}`;
    return o;
  });
}

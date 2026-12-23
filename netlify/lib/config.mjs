// All settings come from Netlify environment variables (Project configuration → Environment variables).
const env = (k, d = "") => String(process.env[k] ?? d).trim();

export const CONFIG = {
  // Vexi APISOL-AFILIADOS. Base URL and JWT are issued by Vexi (QA first, then production).
  vexiBase: env("VEXI_API_BASE").replace(/\/+$/, ""),
  vexiToken: env("VEXI_API_TOKEN"),
  codRef: parseInt(env("VEXI_COD_REF", "508449"), 10),
  timeoutMs: parseInt(env("VEXI_TIMEOUT_MS", "8000"), 10), // each request to Vexi
  // everything a company's API may take for one application; after that the person goes on through the tracking link
  apiBudgetMs: parseInt(env("API_BUDGET_MS", "20000"), 10),
  // Spec types prospecto.genero as string(5) while its example shows an id: confirm in QA.
  generoFormat: env("VEXI_GENERO_FORMAT", "id"), // "id" | "clave"
  sendRfc10: env("VEXI_SEND_RFC10", "true") === "true", // RFC without homoclave = first 10 chars of CURP
  appendAttributionToUrl: env("VEXI_APPEND_ATTRIBUTION", "false") === "true",
  // What we send as id_afiliado_env: Sync clickid (keeps Vexi→Sync postbacks working if Vexi maps it to {trackid})
  // or our own lead_id (always unique). Confirm with Vexi which field their postback returns.
  affiliateIdMode: env("VEXI_AFFILIATE_ID", "clickid"), // "clickid" | "lead_id"

  // Affiliate tracking link: used whenever the API is not configured or fails, so nobody gets stuck.
  trackingBase: env("VEXI_TRACKING_BASE", "https://www.vexi.mx/"),
  trackingFixed: {
    codRef: env("VEXI_COD_REF", "508449"),
    utm_source: "affiliates",
    utm_medium: "paid_affiliate",
    utm_term: env("VEXI_UTM_TERM", "caudalmedia_508449"),
  },

  // Status postbacks → /api/postback/<origen>?secret=…  (see postbackSecret() below)
  postbackSecret: env("POSTBACK_SECRET"),
  // Optional: forward payable events to Sync for API leads, e.g.
  // https://admin.sync.deals/postback?clickid={clickid}&pid={pid}&secure=<SECRET>&goal=loan
  syncPostbackTemplate: env("SYNC_POSTBACK_URL"),
  payableEvents: env("VEXI_PAYABLE_EVENTS", "70,80,90,100").split(",").map((s) => s.trim()).filter(Boolean),
  // Event codes meaning "Vexi declined the application" (besides names matching /rechaz|declin|reject|denied|negad/).
  // Vexi's Sep 2026 catalog has no decline event (lib/providers/vexi.mjs); never put a catalog code (1-100) here.
  // A decline is what allows the "other options" call when the person said yes.
  rejectEvents: env("VEXI_REJECT_EVENTS").split(",").map((s) => s.trim()).filter(Boolean),

  // Google Sheets mirror for the call center (service account with editor access to that one sheet).
  sheets: {
    id: env("GSHEET_ID"),
    tab: env("GSHEET_TAB", "Leads"),
    saEmail: env("GOOGLE_SA_EMAIL"),
    saKey: env("GOOGLE_SA_PRIVATE_KEY").replace(/\\n/g, "\n"),
  },

  retentionMonths: parseInt(env("RETENTION_MONTHS", "12"), 10), // privacy notice: 12 months after the last contact
  rateLimitPerHour: parseInt(env("RATE_LIMIT_PER_HOUR", "10"), 10),
  consentVersion: env("CONSENT_VERSION", "2026-12-v5"), // bump when the consent texts change
};

export const vexiConfigured = () => Boolean(CONFIG.vexiBase && CONFIG.vexiToken);
export const sheetsConfigured = () => Boolean(CONFIG.sheets.id && CONFIG.sheets.saEmail && CONFIG.sheets.saKey);
// Each sender can have its own secret (POSTBACK_SECRET_VEXI, POSTBACK_SECRET_SYNC…): if one leaks, the others
// stay safe. POSTBACK_SECRET is the shared default.
export const postbackSecret = (origen) => env(`POSTBACK_SECRET_${String(origen).toUpperCase().replace(/[^A-Z0-9]/g, "_")}`) || env("POSTBACK_SECRET");

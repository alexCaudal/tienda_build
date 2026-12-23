// "Is everything connected?" for the person who deploys the site (shown on /admin/llamadas/).
//   GET /api/salud      Authorization: Bearer <CC_TOKEN>
// Says whether the database answers and has its tables, and which optional parts are configured.
// It never returns a secret, only yes / no. It needs the token because every call wakes the database up.
import { json } from "../lib/http.mjs";
import { CONFIG, vexiConfigured, sheetsConfigured, postbackSecret } from "../lib/config.mjs";
import { ping } from "../lib/db.mjs";
import { OFERTAS } from "../lib/ofertas.gen.mjs";
import { authorized } from "./cc-cola.mjs";

export default async (req) => {
  if (req.method !== "GET") return json({ error: "method_not_allowed" }, 405);
  const auth = authorized(req);
  if (auth === null) return json({ error: "no_configurado", message: "Falta CC_TOKEN en las variables de entorno." }, 503);
  if (!auth) return json({ error: "forbidden" }, 403);

  let base;
  try { base = { ok: true, ...(await ping()) }; } catch (e) { base = { ok: false, tablas: false, error: String(e?.message || e).slice(0, 200) }; }
  const out = {
    ok: base.ok && base.tablas,
    base,
    ajustes: {
      vexi_api: vexiConfigured(),
      postback_vexi: Boolean(postbackSecret("vexi")),
      postback_sync: Boolean(postbackSecret("sync")),
      google_ads_export: Boolean(String(process.env.ADS_EXPORT_SECRET || "").trim()),
      hoja_google: sheetsConfigured(),
      base_externa: Boolean(String(process.env.DATABASE_URL || "").trim()),
    },
    tarjetas: Object.keys(OFERTAS).length,
    consentimiento: CONFIG.consentVersion,
    contexto: process.env.CONTEXT || "local",
    node: process.version,
  };
  return json(out, out.ok ? 200 : 503);
};

export const config = { path: "/api/salud" };

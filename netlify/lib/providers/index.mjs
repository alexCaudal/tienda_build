// Registry of integrations. To connect a new company's API:
//   1. copy _plantilla.mjs to <id>.mjs and fill in submit() (and parseEvent() if the company sends postbacks);
//   2. add it to ADAPTERS below and to manifest.mjs (products it serves, fields of step 2);
//   3. set its environment variables in Netlify and run dev/run-tests.mjs.
// Nothing else changes: /api/lead, /api/solicitud, /api/postback/<id>, /go/<slug>/, the sheet and the product
// page form all work from the adapter and the manifest.
import { MANIFEST } from "./manifest.mjs";
import vexi from "./vexi.mjs";
import redirect from "./redirect.mjs";
import sync from "./sync.mjs";

const ADAPTERS = { vexi };
// Who may send status postbacks to /api/postback/<origen>: every integration plus the affiliate network.
const SOURCES = { sync };
const NONE = { productos: [], paso2: [], pregunta_rechazo: false };

/** Add an integration at runtime (tests use it; production adapters are listed in ADAPTERS). */
export function registerProvider(id, def, adapter) {
  MANIFEST[id] = { ...NONE, ...def };
  ADAPTERS[id] = adapter;
}

/** The integration that serves a product page; "redirect" when the product has no API. */
export function providerFor(slug) {
  for (const [id, def] of Object.entries(MANIFEST)) {
    if (ADAPTERS[id] && (def.productos || []).includes(slug)) return { id, def: { ...NONE, ...def }, adapter: ADAPTERS[id] };
  }
  return { id: "redirect", def: NONE, adapter: redirect };
}

/** Who is behind /api/postback/<origen>. */
export function sourceFor(origen) {
  if (SOURCES[origen]) return { id: origen, adapter: SOURCES[origen], def: NONE };
  if (ADAPTERS[origen]?.parseEvent) return { id: origen, adapter: ADAPTERS[origen], def: { ...NONE, ...MANIFEST[origen] } };
  return null;
}

export const twoSteps = (p) => (p.def.paso2 || []).length > 0 || Boolean(p.def.pregunta_rechazo);
export const actionHint = (providerId, status) => MANIFEST[providerId]?.acciones?.[status] || "";

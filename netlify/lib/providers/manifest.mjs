// Integrations with companies' APIs: which products they serve and what the form asks in step 2.
// A product that is not listed here has no API: the person leaves name, phone and e-mail and goes to the
// company's site through /go/<slug>/ (adapter "redirect").
//
// Read by the functions (import) and by seo/build_site.py, which builds the form of each product page from it.
// The block between the two markers must stay strict JSON (double quotes, no comments, no trailing commas).
//
//   productos         slugs of the cards (content/empresas/<slug>.json) served by this integration
//   paso2             extra fields asked in step 2, from netlify/lib/fields.mjs ("curp", "cp")
//   pregunta_rechazo  true: step 2 asks "if <company> declines, may we call you with other options?"
//   acciones          optional texts for the call-center column «accion», by lead status
//
// Vexi, December 2026: short form at Vexi's request until its API keys arrive (name, phone, e-mail → Vexi's
// tracking link). To bring back the full form when the API is on: "paso2": ["curp", "cp"], "pregunta_rechazo": true.
export const MANIFEST = /*json:inicio*/ {
  "vexi": {
    "productos": ["vexi"],
    "paso2": [],
    "pregunta_rechazo": false,
    "acciones": {
      "aprobado": "llamar: ayudar a activar la tarjeta (pago de apertura)"
    }
  }
} /*json:fin*/;

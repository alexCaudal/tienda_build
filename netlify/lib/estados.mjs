// Lead statuses, the same for every company:
//   paso1          left name, phone and e-mail; step 2 not finished (products with an API)
//   redirigido     left their details and went to the company's site (products without an API)
//   pendiente_api  the integration is not configured yet: sent through the tracking link
//   enviado        application created through the company's API
//   error_api      the API answered with an error (see «error»); the person was sent through the tracking link
//   duplicado      same e-mail already sent to this company: the earlier link was reused
//   iniciada · completada · aprobado · rechazado     progress reported by the company's postbacks
//   convertido     the affiliate network reported the paid goal for this lead
//   activado       the company reported the final, payable event (a later event never undoes it)
const RANK = {
  paso1: 0, redirigido: 1, pendiente_api: 1, error_api: 1, duplicado: 1, enviado: 2,
  iniciada: 3, completada: 4, aprobado: 5, rechazado: 5, convertido: 8, activado: 9,
};
export const rank = (status) => RANK[status] ?? 2;

/** Move the lead forward only: a late or repeated event never moves it backwards. → true if the status changed */
export function advance(lead, next) {
  if (!next || lead.status === "activado" || rank(next) < rank(lead.status) || next === lead.status) return false;
  lead.status = next;
  return true;
}

// "The company approved the application": what Google Ads learns as a conversion (lib/ads.mjs). An adapter can say it
// itself with approved: true | false in parseEvent() (Sync: only a conversion with Affise status 1, approved — a
// pending or held one makes the lead «convertido» but is not an approval yet); otherwise the status decides.
export const APROBADO = ["aprobado", "activado"];
export const isApproval = (e) => (typeof e?.approved === "boolean" ? e.approved : APROBADO.includes(e?.status));

// Fields a company's API may need in step 2 of the form. An integration lists the ones it needs in
// providers/manifest.mjs ("paso2"); the product page shows them and /api/solicitud validates them here.
// To add a field: add it here, to FIELD_HTML in seo/build_site.py (markup) and to FIELD_CHECKS in the page script.
import { parseCurp } from "./curp.mjs";
import { validateCp } from "./validate.mjs";

export const FIELDS = {
  curp(v) {
    const c = parseCurp(v);
    if (!c.ok) return { error: c.error };
    if (c.age < 18) return { error: "Debes ser mayor de 18 años para solicitar." };
    return { identity: { curp: c.curp, fecha_nac: c.birthDate, sex: c.sex, state: c.state,
      sexo: { H: "Hombre", M: "Mujer", X: "No binario" }[c.sex], entidad: c.state } };
  },
  cp(v) {
    const cp = validateCp(v);
    return cp ? { identity: { cp } } : { error: "Escribe un código postal de 5 dígitos." };
  },
};

/** → { errors: {field: text}, identity: {...} } for the fields the integration asks. */
export function readStep2(names, body) {
  const errors = {}, identity = {};
  for (const name of names || []) {
    const r = FIELDS[name] ? FIELDS[name](body[name]) : { error: "Campo no disponible." };
    if (r.error) errors[name] = r.error; else Object.assign(identity, r.identity);
  }
  return { errors, identity };
}

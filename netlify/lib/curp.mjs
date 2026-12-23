// CURP parsing and validation (RENAPO structure + check digit).
const CURP_RE =
  /^[A-Z][AEIOUX][A-Z]{2}\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])[HMX](AS|BC|BS|CC|CL|CM|CS|CH|DF|DG|GT|GR|HG|JC|MC|MN|MS|NT|NL|OC|PL|QT|QR|SP|SL|SR|TC|TS|TL|VZ|YN|ZS|NE)[B-DF-HJ-NP-TV-Z]{3}[0-9A-Z]\d$/;
const DICT = "0123456789ABCDEFGHIJKLMNÑOPQRSTUVWXYZ";

export const STATES = {
  AS: ["aguascalientes"], BC: ["baja california"], BS: ["baja california sur"], CC: ["campeche"],
  CL: ["coahuila", "coahuila de zaragoza"], CM: ["colima"], CS: ["chiapas"], CH: ["chihuahua"],
  DF: ["ciudad de mexico", "cdmx", "distrito federal"], DG: ["durango"], GT: ["guanajuato"],
  GR: ["guerrero"], HG: ["hidalgo"], JC: ["jalisco"], MC: ["mexico", "estado de mexico", "edo de mexico", "edomex"],
  MN: ["michoacan", "michoacan de ocampo"], MS: ["morelos"], NT: ["nayarit"], NL: ["nuevo leon"],
  OC: ["oaxaca"], PL: ["puebla"], QT: ["queretaro", "queretaro de arteaga"], QR: ["quintana roo"],
  SP: ["san luis potosi"], SL: ["sinaloa"], SR: ["sonora"], TC: ["tabasco"], TS: ["tamaulipas"],
  TL: ["tlaxcala"], VZ: ["veracruz", "veracruz de ignacio de la llave"], YN: ["yucatan"], ZS: ["zacatecas"],
  NE: ["nacido en el extranjero", "extranjero"],
};

export function checkDigit(curp17) {
  let sum = 0;
  for (let i = 0; i < 17; i++) sum += DICT.indexOf(curp17[i]) * (18 - i);
  const d = 10 - (sum % 10);
  return d === 10 ? 0 : d;
}

export function normalizeCurp(v) {
  return String(v || "").toUpperCase().replace(/\s+/g, "");
}

/** @returns {{ok:true, curp, birthDate:string, age:number, sex:"H"|"M"|"X", state:string, rfc10:string} | {ok:false, error:string}} */
export function parseCurp(raw, today = new Date()) {
  const curp = normalizeCurp(raw);
  if (curp.length !== 18) return { ok: false, error: "La CURP tiene 18 caracteres." };
  if (!CURP_RE.test(curp)) return { ok: false, error: "Revisa tu CURP: el formato no es válido." };
  if (checkDigit(curp.slice(0, 17)) !== Number(curp[17])) return { ok: false, error: "Revisa tu CURP: parece tener un error de captura." };
  const yy = Number(curp.slice(4, 6)), mm = Number(curp.slice(6, 8)), dd = Number(curp.slice(8, 10));
  const year = (/\d/.test(curp[16]) ? 1900 : 2000) + yy;
  const d = new Date(Date.UTC(year, mm - 1, dd));
  if (d.getUTCMonth() !== mm - 1 || d.getUTCDate() !== dd) return { ok: false, error: "Revisa tu CURP: la fecha de nacimiento no es válida." };
  let age = today.getUTCFullYear() - year;
  const beforeBirthday = today.getUTCMonth() + 1 < mm || (today.getUTCMonth() + 1 === mm && today.getUTCDate() < dd);
  if (beforeBirthday) age--;
  const birthDate = `${year}-${String(mm).padStart(2, "0")}-${String(dd).padStart(2, "0")}`;
  return { ok: true, curp, birthDate, age, sex: curp[10], state: curp.slice(11, 13), rfc10: curp.slice(0, 10) };
}

export const foldText = (s) =>
  String(s || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z ]/g, " ").replace(/\s+/g, " ").trim();

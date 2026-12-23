// Mock of Vexi APISOL-AFILIADOS built from their OpenAPI file: validates every POST body against
// components.schemas.PresolicitudRequest (+ flags keys the schema does not define).
import http from "node:http";
import fs from "node:fs";
import yaml from "js-yaml";
import Ajv2020 from "ajv/dist/2020.js";
import addFormats from "ajv-formats";

const spec = yaml.load(fs.readFileSync(new URL("./spec/vexi-api.yaml", import.meta.url), "utf8"));
const ajv = new Ajv2020({ strict: false, allErrors: true });
addFormats(ajv);
ajv.addSchema(spec, "spec");
const validateReq = ajv.getSchema("spec#/components/schemas/PresolicitudRequest");

const S = spec.components.schemas;
const resolve = (s) => (s?.$ref ? S[s.$ref.split("/").pop()] : s);
function unknownKeys(obj, schema, path = "") {
  const out = [];
  schema = resolve(schema);
  if (schema?.anyOf) schema = resolve(schema.anyOf.find((x) => x.$ref || x.type === "object") || schema.anyOf[0]);
  if (!schema?.properties || typeof obj !== "object" || obj === null) return out;
  for (const k of Object.keys(obj)) {
    if (!(k in schema.properties)) out.push(path + k);
    else out.push(...unknownKeys(obj[k], schema.properties[k], `${path}${k}.`));
  }
  return out;
}

export const CATALOGS = {
  genero: { status: 200, generos: [{ id: 1, clave: "H", descripcion: "Hombre" }, { id: 2, clave: "M", descripcion: "Mujer" }] },
  "estados-mexico": { status: 200, estados_mexico: [
    { id_estado: 7, nombre_estado: "Ciudad de México", clave: "CDMX" },
    { id_estado: 15, nombre_estado: "Estado de México", clave: "MEX" },
    { id_estado: 14, nombre_estado: "Jalisco", clave: "JAL" },
  ] },
  nacionalidades: { status: 200, nacionalidades: [{ id_nacionalidad: 1, nacionalidad: "Mexicana", clave: "MEX" }] },
  paises: { status: 200, paises: [{ id_pais: 1, pais: "México", clave: "MX" }] },
};

export function startMock({ token = "test-token", port = 0 } = {}) {
  // delayMs: answer the POST late (a hanging API); onPost: runs while the POST is being answered (a postback that arrives first)
  const state = { posts: [], problems: [], catalogsDown: false, delayMs: 0, onPost: null };
  const server = http.createServer(async (req, res) => {
    const send = (code, body) => { res.writeHead(code, { "content-type": "application/json" }); res.end(JSON.stringify(body)); };
    const auth = req.headers.authorization || "";
    if (req.url === "/v1/liveness/") return send(200, { ok: true });
    if (!auth) return send(414, { message: "Missing Token Error", details: "Authorization header missing", status: 414 });
    if (auth !== `Bearer ${token}`) return send(412, { message: "JWT Decode Error", details: "bad token", status: 412 });

    const cat = req.url.match(/^\/v1\/pre-solicitudes\/catalogo\/([\w-]+)\/$/);
    if (req.method === "GET" && cat) return state.catalogsDown ? send(500, { message: "down", details: "" }) : send(200, CATALOGS[cat[1]] || { status: 404 });

    if (req.method === "POST" && req.url === "/v1/pre-solicitudes/") {
      let raw = ""; for await (const c of req) raw += c;
      const body = JSON.parse(raw);
      const valid = validateReq(body);
      const unknown = unknownKeys(body, S.PresolicitudRequest);
      state.posts.push(body);
      if (!valid || unknown.length || "visible" in body) {
        state.problems.push({ errors: validateReq.errors, unknown, visible: "visible" in body });
        return send(422, { message: "Validation Error", details: JSON.stringify(validateReq.errors || unknown), status: 422 });
      }
      if (body.email === "rechazo@test.mx") return send(422, { message: "Validation Error", details: "email ya registrado", status: 422 });
      const _id = Math.random().toString(16).slice(2, 14).padEnd(24, "0");
      if (state.onPost) await state.onPost(body, _id);
      if (state.delayMs) await new Promise((r) => setTimeout(r, state.delayMs));
      return send(201, { ...body, _id, url: `https://solicitud-qa.intravexi.mx?email=${body.email}` });
    }
    send(404, { message: "not found", details: req.url });
  });
  return new Promise((r) => server.listen(port, "127.0.0.1", () => r({ server, state, base: `http://127.0.0.1:${server.address().port}` })));
}

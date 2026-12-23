// A real Postgres for the tests: the same local engine `netlify dev` uses, with the project's own migration
// files applied exactly as Netlify applies them at deploy. The functions reach it the way they do in production,
// through @netlify/database (lib/db.mjs).
//
//   node run-tests.mjs                      ordinary connections (what a build or a long-running server uses)
//   FT_DRIVER=neon-http node run-tests.mjs  the path Netlify Functions use: one HTTPS request per statement.
//       The requests go to a small stand-in for the SQL-over-HTTP endpoint (same request and answer shape as
//       the @neondatabase/serverless client expects), backed by the same local engine. It checks our
//       statements, parameters and result types on that client; it is not the real service.
import http from "node:http";
import path from "node:path";
import pg from "pg";
import { NetlifyDB } from "@netlify/database-dev";

async function httpStandIn(url) {
  const raw = new pg.Pool({ connectionString: url, max: 6, types: { getTypeParser: () => (v) => v } }); // values as text, like the endpoint
  const stats = { requests: 0 };
  const server = http.createServer(async (req, res) => {
    let body = ""; for await (const c of req) body += c;
    const send = (code, o) => { res.writeHead(code, { "content-type": "application/json" }); res.end(JSON.stringify(o)); };
    if (req.method !== "POST" || !req.headers["neon-connection-string"]) return send(404, { message: "not found" });
    stats.requests++;
    try {
      const { query, params } = JSON.parse(body);
      const r = await raw.query({ text: query, values: params || [], rowMode: "array" });
      send(200, { command: r.command, rowCount: r.rowCount, rowAsArray: true, rows: r.rows,
        fields: r.fields.map((f) => ({ name: f.name, dataTypeID: f.dataTypeID })) });
    } catch (e) { send(400, { message: e.message, code: e.code, severity: e.severity, detail: e.detail }); }
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  return { stats, endpoint: `http://127.0.0.1:${server.address().port}/sql`, stop: async () => { server.close(); await raw.end(); } };
}

export async function startDb(migrations = path.resolve("../netlify/database/migrations")) {
  const dev = new NetlifyDB({ logger: () => {} });
  const url = await dev.start();
  const applied = await dev.applyMigrations(migrations);
  const driver = process.env.FT_DRIVER === "neon-http" ? "neon-http" : "pg";
  let standIn = null;
  if (driver === "neon-http") {
    standIn = await httpStandIn(url);
    // the very client instance @netlify/database uses
    const { neonConfig } = await import(path.resolve("../node_modules/@neondatabase/serverless/index.mjs"));
    neonConfig.fetchEndpoint = () => standIn.endpoint;
    process.env.NETLIFY_DB_DRIVER = "serverless";
    process.env.NETLIFY_DB_URL = "postgres://prueba:prueba@db.fintienda.test/main";
    delete process.env.DATABASE_URL;
  } else {
    process.env.DATABASE_URL = url;
    delete process.env.NETLIFY_DB_DRIVER; // outside Netlify Functions: ordinary connections
  }
  const pool = new pg.Pool({ connectionString: url, max: 4 }); // the tests' own window into the database
  return {
    pool, applied, url, driver, standIn,
    one: async (text, params = []) => (await pool.query(text, params)).rows[0],
    lead: async (id) => (await pool.query("SELECT data FROM leads WHERE id = $1", [id])).rows[0]?.data,
    stop: async () => { await pool.end(); if (standIn) await standIn.stop(); await dev.stop(); },
  };
}

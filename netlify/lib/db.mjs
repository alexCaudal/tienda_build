// The one place that knows how to reach Postgres.
//   On Netlify: Netlify Database. Nothing to configure: the database is created by the deploy because
//               @netlify/database is installed, and the tables come from netlify/database/migrations/.
//   Another Postgres (Neon, your own server): set DATABASE_URL=postgres://… and run the migration file there.
//
// Every statement goes through db.sql.unsafe(text, params). Inside Netlify Functions that is a plain HTTPS
// request per statement, made with the connection string read at that moment: nothing to keep open between
// invocations, nothing that breaks if the credentials are rotated. For the same reason there are no
// multi-statement transactions in this project: each statement is atomic by itself (see store.mjs).
let db = null;

async function sql() {
  if (!db) {
    const { getDatabase } = await import("@netlify/database");
    const url = String(process.env.DATABASE_URL || "").trim();
    db = url ? getDatabase({ connectionString: url }) : getDatabase();
    // outside Netlify Functions the statements run on a connection pool: an idle connection that drops
    // must not take the process down
    try { db.pool?.on?.("error", (e) => console.error("db_pool", String(e?.message || e))); } catch { /* no pool */ }
  }
  return db.sql;
}

/** Run one statement. → rows (use RETURNING to learn what an INSERT / UPDATE / DELETE did) */
export async function q(text, params = []) {
  try {
    return await (await sql()).unsafe(text, params);
  } catch (e) {
    // the driver's own message repeats the statement and its values (personal data): keep only the cause
    const cause = e?.cause || e;
    const err = new Error(`db: ${String(cause?.message || cause).slice(0, 300)}`);
    err.code = cause?.code;
    throw err;
  }
}

/** Is the database reachable and are the tables there? Used by /api/salud. */
export async function ping() {
  const t0 = Date.now();
  const rows = await q("SELECT to_regclass('public.leads') IS NOT NULL AS leads, to_regclass('public.calls') IS NOT NULL AS calls, to_regclass('public.no_llamar') IS NOT NULL AS no_llamar, to_regclass('public.clicks') IS NOT NULL AS clicks");
  return { ms: Date.now() - t0, tablas: Boolean(rows[0]?.leads && rows[0]?.calls && rows[0]?.no_llamar && rows[0]?.clicks) };
}

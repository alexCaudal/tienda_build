// Run from dev/. Uses only the disposable database and a mock voice transport.
import assert from "node:assert/strict";
import { startDb } from "./test-db.mjs";
import { dispatch } from "../netlify/lib/flametree.mjs";
const db = await startDb();
try {
  const sql = async (s,params) => (await db.pool.query(s,params)).rows;
  const env = { FT_CALLS_ENABLED:"true", FT_VOICE_TOKEN:"mock" };
  const sent = [];
  const run = () => dispatch({ env, now:new Date("2026-12-25T16:00Z"), db:sql,
    request:async (_,opts) => {
      sent.push(JSON.parse(opts.body).phone);
      return Response.json({bot_id:"007708c5-10a4-4906-8e35-665c14d963e3"});
    } });
  for (const [id,phone,minutes,status] of [
    ["old","5500000001",10],["latest","5500000001",6],["early","5500000002",4],
    ["blocked","5500000003",8],["done","5500000004",9,"completada"]
  ]) {
    await sql(`INSERT INTO leads(id,celular,created_at,updated_at,product,status,data,cc_estado,cc_motivo,cc_proximo)
      VALUES ($1,$2,now()-make_interval(mins=>$3::int),now(),'vexi',$4,
      '{"contact":{"nombres":"Ana"},"consent":{"accepted":true}}','pendiente','ft_followup',now())`,
      [id,phone,minutes,status || "pendiente_api"]);
  }
  await sql("INSERT INTO no_llamar(tel_hash) VALUES (encode(sha256(convert_to('5500000003','UTF8')),'hex'))");
  await Promise.all([run(),run()]);
  await run();
  assert.deepEqual(sent,["525500000001"]);
  assert.deepEqual(await sql("SELECT lead_id,resultado FROM calls"),[{lead_id:"latest",resultado:"ft_accepted"}]);
  console.log("OK: timing, concurrent workers, duplicates, exclusions and terminal status");
} finally { await db.stop(); }

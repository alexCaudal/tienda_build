// Run in dev/. Exercise the real handler with disposable Postgres and a fake HTTP transport.
import assert from "node:assert/strict";
import { startDb } from "./test-db.mjs";
import { sha } from "../netlify/lib/store.mjs";
import submit from "../netlify/functions/lead.mjs";

const db = await startDb();
const originalFetch = globalThis.fetch;
const base = "https://tienda-build-valeria-staging.netlify.app";
const form = {producto:"vexi",nombres:"Ana",ap_paterno:"Prueba",email:"sample@example.org",
  celular:"+70000000000",consent:true,ofertas:false,t_ms:4000};
const requests = [];
const submitForm = async (change={}) => {
  const req = new Request(base+"/api/lead",{method:"POST",headers:{origin:base,"content-type":"application/json"},
    body:JSON.stringify({...form,...change})});
  const response = await submit(req,{});
  return {status:response.status,...await response.json()};
};
const allow = email => {
  process.env.FT_REACH_PILOT = JSON.stringify({flow:"12345678-0000-4000-8000-0123456789ab",
    contact:sha(form.celular+"\n"+email), expires:new Date(Date.now()+900000).toISOString()});
};
try {
  process.env.SITE_ID="d0792aa5-e7d7-41e4-b3ff-c9c304809985";
  process.env.CONTEXT="production";
  process.env.FT_API_KEY="mock";
  allow(form.email);
  globalThis.fetch=async (url,options)=>{
    if (db.standIn && String(url)===db.standIn.endpoint) return originalFetch(url,options);
    requests.push({url,body:JSON.parse(options.body)});
    if (requests.length===2) throw Error("simulated connection loss");
    return Response.json({total_records:1,uploaded_records:1,error_records:0,created:1,updated:0});
  };
  assert.equal((await submitForm({consent:false})).status,400);
  assert.equal((await submitForm({website:"bot"})).status,400);
  assert.equal((await submitForm({t_ms:50})).status,400);
  assert.equal((await submitForm({celular:"+123"})).status,400);
  assert.equal((await submitForm({email:"other@example.org"})).flow,"disabled");
  assert.equal(requests.length,0);
  const two=await Promise.all([submitForm(),submitForm()]);
  assert.deepEqual(two.map(r=>r.flow).sort(),["created","skipped"]);
  const accepted=two.find(r=>r.flow==="created");
  assert.equal(accepted.staging,true);
  assert.equal(requests[0].body.items[0].object_id,accepted.lead_id);
  assert.equal((await submitForm()).flow,"skipped");
  const row=await db.one("SELECT cc_estado,cc_proximo,cc_resultado,celular FROM leads WHERE id=$1",[accepted.lead_id]);
  assert.deepEqual(row,{cc_estado:null,cc_proximo:null,cc_resultado:"ft_created",celular:form.celular});
  const email="lost@example.org";
  allow(email);
  assert.equal((await submitForm({email})).flow,"unknown");
  assert.equal((await submitForm({email})).flow,"skipped");
  await db.pool.query("INSERT INTO no_llamar(tel_hash) VALUES ($1)",[sha(form.celular)]);
  allow("optout@example.org");
  assert.equal((await submitForm({email:"optout@example.org"})).flow,"skipped");
  assert.equal(requests.length,2);
  assert.equal((await db.one("SELECT count(*)::int AS n FROM calls")).n,0);
  console.log("OK",db.driver,"consent, bot, international, concurrent submits, opt-out, uncertain outcome, no calls");
} finally { globalThis.fetch=originalFetch; await db.stop(); }

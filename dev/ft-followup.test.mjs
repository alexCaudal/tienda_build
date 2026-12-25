import test from "node:test";
import assert from "node:assert/strict";
import { dispatch, enroll, withinHours } from "../netlify/lib/flametree.mjs";
import { callPlan } from "../netlify/lib/llamadas.mjs";
import { normalizePhone } from "../netlify/lib/validate.mjs";

const env = { FT_CALLS_ENABLED: "true", FT_VOICE_TOKEN: "mock", CONTEXT: "production" };
const now = new Date("2026-12-25T16:00:00Z");
const agent = "007708c5-10a4-4906-8e35-665c14d963e3";
const row = { id: "test", producto: "vexi", product: "vexi", nombre: "María Elena", celular: "5500000000" };

test("explicit production activation and product list", async () => {
  assert.equal(enroll("vexi", env), true);
  assert.equal(enroll("nu", env), false);
  assert.equal(enroll("nu", { ...env, FT_PRODUCTS: "*" }), true);
  assert.equal(enroll("nu", { ...env, FT_PRODUCTS: "nu, vexi" }), true);
  for (const config of [{}, {...env, CONTEXT:"deploy-preview"}, {...env, FT_VOICE_TOKEN:""}]) {
    assert.deepEqual(await dispatch({env:config, now, db:assert.fail}), []);
  }
});
test("consented open forms only, including redirects", () => {
  const lead = { ft_followup:true, consent:{accepted:true}, provider:"vexi" };
  for (const status of ["paso1","redirigido","pendiente_api","iniciada","enviado","error_api"])
    assert.deepEqual(callPlan({...lead,status}), {motivo:"ft_followup",espera_min:5});
  for (const status of ["completada","rechazado","aprobado","activado","duplicado","convertido"])
    assert.equal(callPlan({...lead,status}), null);
  assert.equal(callPlan({...lead,status:"paso1", consent:{accepted:false}}),null);
  assert.equal(callPlan({...lead,status:"pendiente_api",ft_followup:false}).espera_min,60);
});
test("Mexico City 10:00 inclusive to 20:00 exclusive", async () => {
  for (const [iso,allowed] of [["15:59",false],["16:00",true],["01:59",true],["02:00",false]]) {
    const date = new Date("2026-12-25T"+iso+":00Z");
    assert.equal(withinHours(date),allowed);
    if (!allowed) assert.deepEqual(await dispatch({env,now:date,db:assert.fail}),[]);
  }
});
test("one direct call with minimal payload and matching agent response", async () => {
  const writes = [], requests = [];
  const db = async (sql,args) => { writes.push(args); return [row]; };
  const request = async (url,opts) => {
    requests.push([url,JSON.parse(opts.body)]);
    return Response.json({bot_id:agent});
  };
  assert.deepEqual(await dispatch({env,now,db,request}),["accepted"]);
  assert.equal(requests.length,1);
  const [[url,body]]=requests;
  assert.equal(url,"https://portal.flametree.ai/api/v1/bots/"+agent+"/voice-call");
  assert.equal(body.name,"María");
  assert.equal(body.phone,"52"+row.celular);
  assert.equal(body.email,undefined);
  assert.deepEqual(writes[1],[row.id,"ft_accepted"]);
});
test("timeouts and rejected calls are not retried",async()=>{
  for(const status of [0,401,409,500,200]){
    let attempts=0;
    const request=async()=>{attempts++; if (!status) throw Error("timeout"); return Response.json({}, {status});};
    assert.deepEqual(await dispatch({env,now,db:async()=>[row],request}),[status===401||status===409?"rejected":"unknown"]);
    assert.equal(attempts,1);
  }
});
test("non-Mexican input cannot be sent to the direct dial API",async()=>{
  const celular=normalizePhone("+7 938 411 77 12");
  assert.deepEqual(await dispatch({env,now,db:async()=>[{...row,celular}],request:assert.fail}),["invalid"]);
});

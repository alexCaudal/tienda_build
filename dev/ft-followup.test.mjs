import test from "node:test";
import assert from "node:assert/strict";
import { handoff, pilotFor } from "../netlify/lib/flametree.mjs";
import { callPlan, formatPhone } from "../netlify/lib/llamadas.mjs";
import { validateStep1, normalizePhone } from "../netlify/lib/validate.mjs";
import { tel10, sha } from "../netlify/lib/store.mjs";

const site = "d0792aa5-e7d7-41e4-b3ff-c9c304809985";
const flow = "12345678-0000-4000-8000-0123456789ab";
const email = "qa@example.org";
const lead = { id:"qa-id", product:"vexi", status:"paso1", consent:{accepted:true},
  contact:{celular:"+70000000000",email,primer_nombre:"Ana"} };
const config = (phone, expires = Date.now()+600000) => JSON.stringify({
  flow, expires:new Date(expires).toISOString(), contact:sha(phone+"\n"+email)
});
const env = { SITE_ID:site, FT_API_KEY:"fake-key", FT_REACH_PILOT:config(lead.contact.celular) };
const success = {total_records:1, uploaded_records:1, error_records:0, created:1, updated:0};
const db = async () => [{id:lead.id}];

test("closed by default, Vexi only, requires matching consented test contact", async () => {
  for (const change of [{product:"other"},{origen:{pagina:"another"}},{status:"enviado"},{consent:{accepted:false}},
    {contact:{...lead.contact,email:"other@example.org"}},{contact:{...lead.contact,celular:"+70000000001"}}]) {
    assert.equal(pilotFor({...lead,...change},env),null);
  }
  for (const change of [{SITE_ID:"other"},{CONTEXT:"deploy-preview"},{FT_REACH_PILOT:""},
    {FT_REACH_PILOT:"{"},{FT_REACH_PILOT:config(lead.contact.celular,Date.now()-1)},
    {FT_REACH_PILOT:config(lead.contact.celular,Date.now()+7200000)},
    {FT_REACH_PILOT:env.FT_REACH_PILOT.replace(flow,"../sessions")}]) {
    assert.equal(await handoff(lead,{env:{...env,...change},db:assert.fail,request:assert.fail}),"disabled");
  }
  assert.equal(await handoff(lead,{env:{...env,FT_API_KEY:"",FT_VOICE_TOKEN:"fake"},db:assert.fail}),"no_key");
  assert.equal(await handoff(lead,{env,db:async()=>[],request:assert.fail}),"skipped");
});

test("international phone is unchanged from validation to Flow, no forced call or marketing", async t => {
  const before = process.env.SITE_ID;
  t.after(()=>{ if(before==null) delete process.env.SITE_ID; else process.env.SITE_ID=before; });
  const body = {nombres:"Ana Maria",ap_paterno:"Prueba",consent:true,email};
  process.env.SITE_ID="other";
  assert.equal(normalizePhone("+52 55 1234 5678"),"5512345678");
  assert.equal(validateStep1({...body,celular:"+44 20 7946 0123"}).ok,false);
  process.env.SITE_ID=site;
  assert.equal(callPlan({...lead,provider:"vexi"}),null);
  for (const celular of ["+123","1234567890","+0123456789","+1234567890123456","+12+34567890","+12345678x"])
    assert.ok(validateStep1({...body,celular}).errors.celular);
  for(const raw of ["+7 (000) 000-00-00","+52 55 1234 5678","+44 20 7946 0123","+123456789012345"]) {
    const phone = raw.replace(/[^+0-9]/g,"");
    const contact = validateStep1({...body,celular:raw}).value;
    assert.equal(tel10(contact.celular),phone);
    assert.equal(formatPhone(contact.celular),phone);
    const sent=[];
    const request = async (url,opts) => { sent.push({url,opts}); return Response.json(success); };
    assert.equal(await handoff({...lead,contact},{env:{...env,FT_REACH_PILOT:config(phone)},db,request}),"created");
    assert.equal(sent.length,1);
    const [{url,opts}] = sent;
    assert.equal(url,"https://portal.flametree.ai/api/v1/private/campaigns_v2/"+flow+"/participants");
    assert.equal(opts.headers["X-API-Key"],env.FT_API_KEY);
    assert.equal(opts.method,"POST");
    assert.equal(opts.redirect,"error");
    assert.deepEqual(JSON.parse(opts.body),{items:[{object_id:lead.id,attributes:{phone,client_name:"Ana",is_test:true}}]});
  }
});

test("explicit counts required, no resend after errors, timeout or ambiguous result",async()=>{
  for (const [status,payload,expected] of [
    [200,{...success,created:0,updated:1},"updated"],[200,{},"unknown"],
    [200,{total_records:1,error_records:1},"rejected"],[401,{},"auth_401"],[403,{},"auth_403"],
    [422,{},"rejected"],[500,{},"unknown"],[0,null,"unknown"]
  ]) {
    let count=0;
    const request=async()=>{ count++; if(!status) throw Error("timeout"); return Response.json(payload,{status}); };
    assert.equal(await handoff(lead,{env,db,request}),expected);
    assert.equal(count,1);
  }
});

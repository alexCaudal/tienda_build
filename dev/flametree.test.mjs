import test from 'node:test';
import assert from 'node:assert/strict';
import { dispatch } from '../netlify/lib/flametree.mjs';

const env = { FT_MODE:'live', FT_START_AT:'2026-12-23T18:00:00Z', FT_FLOW_ID:'demo', FT_API_KEY:'test' };
const row = { id:'demo-id', celular:'0000000000', nombre:'Ana Maria', email:'private' };
const fail = () => { throw Error('unexpected operation'); };
test('off or missing settings do not touch leads', async () => {
  assert.equal(await dispatch(fail, {}, fail), 'disabled');
  for (const bad of [{FT_API_KEY:''},{FT_FLOW_ID:'../other'},{FT_START_AT:''}])
    assert.equal(await dispatch(fail,{...env,...bad},fail),'invalid_config');
});
test('preview only counts rows', async () => {
  const q = sql => { assert.match(sql,/^SELECT count/); return [{n:3}]; };
  assert.equal(await dispatch(q,{...env,FT_MODE:'preview'},fail),'eligible_rows=3');
});
test('no reserved lead means no HTTP call', async () => {
  assert.equal(await dispatch(() => [],env,fail),'idle');
});
test('only send approved attributes once and check per-record results', async () => {
  for (const [response, expected] of [
    [Response.json({total_records:1, uploaded_records:1,error_records:0}), 'ft_enrolled'],
    [Response.json({error_records:1}), 'ft_rejected'],
    [new Response(null,{status:401}), 'ft_rejected'],
    [new Response(null,{status:503}), 'ft_unknown'],
    [null,'ft_unknown']
  ]) {
    let calls = 0, saved, request;
    const q = (sql, params) => {
      if (sql.includes('RETURNING l.id')) return [row];
      saved = params;
      return [{id:row.id}];
    };
    const status = await dispatch(q,env,(url,opts) => {
      calls++; request = {url,opts};
      if (!response) throw Error('timeout');
      return response;
    });
    assert.equal(calls,1);
    assert.equal(request.url,'https://portal.flametree.ai/api/v1/private/campaigns_v2/demo/participants');
    assert.equal(request.opts.headers['X-API-Key'],'test');
    assert.deepEqual(JSON.parse(request.opts.body),{items:[{object_id:'demo-id',timezone:'America/Mexico_City',
      attributes:{name:'Ana',phone:'+520000000000',product:'vexi',reason:'ayudar_a_avanzar',lead_id:'demo-id'}}]});
    assert.equal(status,expected);
    assert.deepEqual(saved,[row.id,expected]);
  }
});

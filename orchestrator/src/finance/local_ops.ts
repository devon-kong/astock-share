import {registerLocalOp} from '../local_caps.ts';
import {listEndpoints,ledgerInsertOnce} from '../service.ts';
import {catalogInput,fetchInput,publicFetch} from '../endpoint_contract.ts';
import {chinaDay} from './legacy/db.ts';
import {holdingsView} from './holdings_view.ts';
import {replayTrades,tradeOf,tradeProblem} from './holdings.ts';
import {agentSnapshot} from './legacy/agent_snapshot.ts';
import {finishBrief,prepareBrief} from './local_brief.ts';

registerLocalOp('market','market',async(ctx,b,signal)=>{
  const scope=String(b.scope??'daily_review');
  if(!['daily_review','trends','money_flow','calendar'].includes(scope)) throw Error('invalid scope');
  const q:Record<string,string>={scope};for(const k of ['date','index','from','to','month']) if(typeof b[k]==='string') q[k]=b[k];
  return agentSnapshot(ctx,q,signal);
});
registerLocalOp('catalog','market',async(ctx,b)=>listEndpoints(ctx,catalogInput.strict().parse(b)));
registerLocalOp('fetch','market',async(ctx,b,signal)=>{
  const {refresh,...params}=b;
  if(refresh!==undefined && (typeof refresh!=='boolean'||params.consistency!==undefined)) throw Error('invalid refresh');
  const req=fetchInput.strict().parse(params), {endpoint}=req;
  const r=await publicFetch(ctx,{...req,session:req.session??'personal-agent-market',consistency:req.consistency??(refresh===false?'prefer_cache':'fresh')},signal);
  return {endpoint,envelope:r.envelope,cached:r.cached,fetched_at:r.fetched_at,exit_code:r.exit_code};
});
registerLocalOp('holdings','holdings',async(ctx,_b,signal)=>{
  const h=await holdingsView(ctx,{},signal);return {method:h.method,holdings:h.holdings.map(({symbol,shares,unit_cost})=>({symbol,shares,unit_cost})),issues:h.issues.length+h.legacy.filter(l=>l.state==='conflict'||l.state==='skipped').length,migration_pending:h.migration_pending};
});
registerLocalOp('trade','trade',async(ctx,b)=>{
  const {request_key,...fields}=b;if(typeof request_key!=='string'||!['buy','sell'].includes(String(fields.type))||Object.keys(fields).some(k=>!['symbol','type','date','shares','price','fee'].includes(k))) throw Error('invalid trade');
  return ledgerInsertOnce(ctx,'trade',request_key,fields,(rows,next)=>{
    const t=tradeOf(next);if(tradeProblem(t)||t.date>chinaDay()) throw Error('invalid trade');
    const prev=rows.filter(r=>r.symbol===t.symbol).map(tradeOf),existing=new Set(replayTrades(prev,'fifo').issues.map(i=>i.id));
    if(replayTrades([...prev,t],'fifo').issues.some(i=>!existing.has(i.id)))throw Error('invalid replay');
  });
});
registerLocalOp('brief','brief',async(ctx,b)=>prepareBrief(ctx,b));
registerLocalOp('interpret','brief',async(ctx,b)=>finishBrief(ctx,b));

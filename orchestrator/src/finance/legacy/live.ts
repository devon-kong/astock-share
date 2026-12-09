import path from "node:path";
import { fetchEnv, SCRIPTS_REL } from "../../config.ts";
import { endpointDef, type ServiceContext } from "../../service.ts";
import { cachedRead, obj, runProcess } from "./db.ts";

// Registered public sources only. No --out-dir, fetch cache, or raw snapshots on this GET path.
export async function connectEndpoint(ctx: ServiceContext, id: "ths_hsgt_realtime" | "em_southbound_flow", args: object, signal?:AbortSignal) {
  return cachedRead(`connect-live:${ctx.repoRoot}:${ctx.python}:${id}:${JSON.stringify(args)}`,async()=>{
    try {
      endpointDef(ctx,id);
      const r=await runProcess(ctx.python,[path.join(ctx.repoRoot,SCRIPTS_REL,"fetch_endpoint.py"),"--endpoint",id,"--args",JSON.stringify(args),"--timeout","4"],{cwd:ctx.repoRoot,env:fetchEnv(),timeout:4500,max:600_000,signal});
      const a=obj(JSON.parse(r.stdout));
      return r.code===0 && Array.isArray(a.evidence) ? a.evidence.map(obj) : [];
    } catch { return []; }
  },signal,40_000);
}
const klineCode=`
import json,sys
sys.path.insert(0,sys.argv[1])
from sources.astock_ported import tencent_kline
frame=tencent_kline(sys.argv[2],period='day',adjust='',start=sys.argv[3],end=sys.argv[4])
print(frame[['date','open','high','low','close']].to_json(orient='values',force_ascii=False))
`;
export async function indexEndpoint(ctx: ServiceContext, symbol: string, from: string, to: string, signal?:AbortSignal) {
  return cachedRead(`index-live:${ctx.repoRoot}:${ctx.python}:${symbol}:${from}:${to}`,async()=>{
    try {
      // fetch_endpoint's registered mapper intentionally emits only last3. Its source adapter supplies the full server-side series.
      endpointDef(ctx,"tx_kline");
      const r = await runProcess(ctx.python,["-c",klineCode,path.join(ctx.repoRoot,SCRIPTS_REL),symbol,from,to],{cwd:ctx.repoRoot,env:fetchEnv(),timeout:6000,max:2_000_000,signal});
      const a:unknown=JSON.parse(r.stdout);
      return r.code===0 && Array.isArray(a) ? a.filter(Array.isArray) as unknown[][] : [];
    } catch { return []; }
  },signal,60_000);
}

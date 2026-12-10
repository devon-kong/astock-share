import { LegacyData, change, choice, dayParam, mean, num, pitRows, shiftDay, sum, validDay } from "./db.ts";
import { INDEX, INDEX_CODES, SCOPE, connectData, connectDay, fundamentals, key, largeNet, marketFlows, marketParam, marketScopes, pearson, sqliteQuotes, totalNet, type Quote } from "./market.ts";
import { indexEndpoint } from "./live.ts";
import { flowQualityRange } from "./flow_quality.ts";
import { ServiceError, type ServiceContext } from "../../service.ts";

const indexFrom = { "000300":"2005-01-04", "000905":"2007-01-15", "000852":"2014-10-17", "399006":"2010-06-01", "000688":"2020-07-23" };
const weekOf=(date:string)=>shiftDay(date,-((new Date(`${date}T00:00:00Z`).getUTCDay()+6)%7));
export async function marketTrends(ctx: ServiceContext,q: Record<string,string>,signal?:AbortSignal) {
  signal?.throwIfAborted();
  const code=choice(q.index,INDEX_CODES,"399317"), info=INDEX[code], market=marketParam(q.market);
  const requested_interval=choice(q.interval,["auto","day","week","month"] as const,"auto");
  const turnover_scope=choice(q.turnover_scope,["ALL_A","HS_A","EXCHANGE_TOTAL","EXCHANGE_A"] as const,"ALL_A");
  const from=dayParam(q.from), to=dayParam(q.to);
  const range = choice(q.range, ["recent","all"] as const, "recent");
  if (from && to && from>to) throw new ServiceError("bad_request","起始日期不能晚于结束日期");
  const selected=new Set((q.overlays ?? "").split(",").map(s=>s.trim()));
  const d=new LegacyData(ctx);
  try {
    const days=d.days();
    const fromDate=from ?? days[range === "all" ? 0 : Math.max(0,days.length-250)] ?? "";
    const end=days.filter(x=>!to || x<=to).at(-1) ?? "";
    const startIndex=days.findIndex(x=>x>=fromDate);
    const warm=days[Math.max(0,startIndex-105)] ?? "";
    let date_bounds:{min_date:string|null;max_date:string|null}={min_date:null,max_date:null};
    let quotes:Quote[]=[];
    if ("live" in info) {
      if (d.available && end && startIndex>=0 && fromDate<=end) {
        const local=info.pit ? await pitRows(d,"index",info.pit,warm,end,signal) : [];
        const last=local.at(-1)?.[0];
        const liveFrom=validDay(last) ? shiftDay(last,1) : warm;
        const live=liveFrom<=end ? await indexEndpoint(ctx,info.live,liveFrom,end,signal) : [];
        quotes=local.filter(r=>validDay(r[0])).map(([date,open,high,low,close,prev])=>({date:String(date),open:num(open),high:num(high),low:num(low),close:num(close),prev_close:num(prev)}));
        for (const [date,open,high,low,close] of live) if (validDay(date) && date>=liveFrom && date<=end) quotes.push({date,open:num(open),high:num(high),low:num(low),close:num(close),prev_close:null});
        quotes.sort((a,b)=>a.date.localeCompare(b.date));
        const firstEligible = days.find(day => day >= indexFrom[code as keyof typeof indexFrom]);
        date_bounds={min_date:quotes.length ? firstEligible ?? null : null,max_date:quotes.at(-1)?.date ?? null};
        if (liveFrom<=end && !live.length) d.gap(`${info.name}的注册行情源未补齐所选区间，保留可用的历史收盘`);
      }
    } else if (d.available) {
      const b=code === "399317" ? d.all("SELECT min(trade_date) min_date,max(trade_date) max_date FROM benchmark_close_daily WHERE benchmark_code=?",[code],info.name)[0] :
        d.all("SELECT min(trade_date) min_date,max(trade_date) max_date FROM index_daily WHERE index_id=?",[code],info.name)[0];
      date_bounds={min_date:validDay(b?.min_date) ? b.min_date : null,max_date:validDay(b?.max_date) ? b.max_date : null};
      quotes=sqliteQuotes(d,code,warm,end);
    }
    const quoteBy=new Map(quotes.map(r=>[r.date,r]));
    const grid=days.filter(x=>x>=warm && x<=end && (!date_bounds.min_date || x>=date_bounds.min_date));
    for (let i=1;i<grid.length;i++) {
      const r=quoteBy.get(grid[i]!);
      if (r && r.prev_close===null) r.prev_close=quoteBy.get(grid[i-1]!)?.close ?? null;
    }
    const count=grid.filter(x=>x>=fromDate).length;
    const resolved_interval=requested_interval === "auto" ? count>1200 ? "month" : count>260 ? "week" : "day" : requested_interval;
    const bucket=(date:string)=>resolved_interval === "month" ? date.slice(0,7) : resolved_interval === "week" ? weekOf(date) : date;
    const f=fundamentals(d,warm,end);
    const turnover=(day:string)=>f.measure(day,turnover_scope === "ALL_A" ? marketScopes(day,"ALL") : turnover_scope === "HS_A" ? ["SSE_A","SZSE_A"] : marketScopes(day,market,turnover_scope === "EXCHANGE_TOTAL" ? "total" : "a"),"turnover");
    const regular=(day:string)=>f.upRatio(day,market);
    const marketCap=(day:string)=>f.measure(day,marketScopes(day,market),"total_cap");
    const moving=(days:string[],at:number,n:number,fn:(day:string)=>number|null)=>at>=n-1 ? mean(days.slice(at-n+1,at+1).map(fn)) : null;
    const atBy=new Map(grid.map((x,i)=>[x,i]));
    const groups=new Map<string,string[]>();
    // Clip the first/last requested bars instead of leaking earlier dates into drilldown.
    for (const day of grid) if (day>=fromDate) { const k=bucket(day), a=groups.get(k) ?? []; a.push(day); groups.set(k,a); }
    const grouped=[...groups.values()];
    const close=(date:string)=>quoteBy.get(date)?.close ?? null;
    const extrema=(g:string[],k:"high"|"low")=>{
      const a=g.map(date=>quoteBy.get(date)?.[k] ?? null);
      return a.every(v=>v!==null) ? (k === "high" ? Math.max(...a as number[]) : Math.min(...a as number[])) : null;
    };
    const bars=grouped.map(g=>{
      const start_date=g[0]!,date=g.at(-1)!,i=atBy.get(date)!;
      const first=quoteBy.get(start_date), c=close(date),prev_close=first?.prev_close ?? null;
      return {date,start_date,end_date:date,open:first?.open ?? null,high:extrema(g,"high"),low:extrema(g,"low"),close:c,prev_close,change_pct:change(c,prev_close),
        ma5:moving(grid,i,5,close),ma10:moving(grid,i,10,close),ma20:moving(grid,i,20,close),ma60:moving(grid,i,60,close),turnover:sum(g.map(turnover)),
        turnover_ma20:moving(grid,i-1,20,turnover),up_ratio_pct:regular(date),up_ratio_ma5:moving(grid,i,5,regular)};
    });
    if (bars.some(b=>b.close===null || b.open===null)) d.gap("图表部分交易日没有完整的指数开高低收");
    if (bars.some(b=>b.turnover===null)) d.gap("图表部分周期的成交额口径不完整");
    if (bars.some(b=>b.up_ratio_pct===null)) d.gap("部分交易日没有完整的上涨家数统计");
    const dates=bars.map(r=>r.date);
    let connect,flow,mcap,events;
    if (selected.has("connect")) {
      const load=connectData(d,fromDate,end);
      const a=grouped.map(g=>g.map(date=>connectDay(load(date))));
      connect={dates,north_turnover:a.map(g=>sum(g.map(r=>r.north_turnover))),north_net:a.map(g=>sum(g.map(r=>r.north_net))),south_turnover:a.map(g=>sum(g.map(r=>r.south_turnover))),south_net:a.map(g=>sum(g.map(r=>r.south_net)))};
      if (dates.some(date=>date>="2024-08-19")) d.gap("北向买卖额及净额按新规不披露");
    }
    if (selected.has("flow")) {
      const rows=marketFlows(d,fromDate,end), r=(date:string)=>rows.get(key(date,SCOPE[market]));
      const audits=flowQualityRange(d,fromDate,end,SCOPE[market]);
      const quoteDifferences=(date:string)=>num((audits.get(date) ?? (r(date)?.supplemental ? r(date) : undefined))?.price_differences);
      const quality=grouped.map(g=>({days_compared:g.filter(date=>quoteDifferences(date)!==null).length,
        days_different:g.filter(date=>(quoteDifferences(date) ?? 0)>0).length,days_total:g.length}));
      flow={dates,quality,large_net:grouped.map(g=>sum(g.map(date=>largeNet(r(date))))),total_net:grouped.map(g=>sum(g.map(date=>totalNet(r(date)))))};
      const different=quality.reduce((n,r)=>n+r.days_different,0);
      const compared=quality.reduce((n,r)=>n+r.days_compared,0);
      d.gap(`资金为新浪口径，金额未独立核实。所选区间 ${compared}/${count} 个交易日有新浪报价与独立日行情对照，其中 ${different} 日有差异，原因未确定；指数不使用新浪资金报价。`);
      if (flow.large_net.some(v=>v===null)) d.gap("资金流叠加缺少部分历史交易日的四档归档");
    }
    if (selected.has("mcap")) {
      const total_cap=dates.map(marketCap);
      const b=bars.findIndex((r,i)=>r.close!==null && total_cap[i]!=null), indexBase=bars[b]?.close ?? null, capBase=total_cap[b] ?? null;
      const base100=(n:number|null,base:number|null)=>n!==null && base ? 100*(n/base) : null;
      const corr_60d=dates.map(date=>{
        const i=atBy.get(date)!;
        if(i<59) return null;
        const pairs=grid.slice(i-59,i+1).map(x=>[close(x),marketCap(x)] as const);
        return pairs.every(p=>p[0]!==null && p[1]!==null) ? pearson(pairs as [number,number][]) : null;
      });
      mcap={dates,total_cap,index_base100:bars.map((r,i)=>i>=b ? base100(r.close,indexBase) : null),mcap_base100:total_cap.map((r,i)=>i>=b ? base100(r,capBase) : null),corr_60d};
      if (total_cap.some(v=>v===null)) d.gap("部分交易日缺少所选市场的完整总市值");
    }
    if (selected.has("events")) {
      const dateBar=new Map(grouped.flatMap((g,i)=>g.map(date=>[date,dates[i]!] as const)));
      const rows=d.all(`SELECT r.reaction_date,e.title,e.category FROM event_market r JOIN market_event e USING(event_id) WHERE r.calendar_code=?
        AND r.reaction_phase IN ('open','intraday') AND r.reaction_date BETWEEN ? AND ? ORDER BY r.reaction_date,e.published_at_utc,e.event_id`,[market==="ALL"?"SSE":market,fromDate,end],"指数事件标记");
      const marks=new Map<string,{date:string;reaction_date:string;count:number;titles:string[];categories:string[]}>();
      for (const r of rows) {
        const reaction_date=String(r.reaction_date),date=dateBar.get(reaction_date);
        if(!date) continue;
        const m=marks.get(reaction_date) ?? {date,reaction_date,count:0,titles:[],categories:[]};
        m.count++; if(r.title) m.titles.push(String(r.title)); if(r.category && !m.categories.includes(String(r.category))) m.categories.push(String(r.category));
        marks.set(reaction_date,m);
      }
      events=[...marks.values()];
    }
    return {meta:d.meta(to,end || null,days),index:{code,name:info.name,source:"live" in info ? "live_endpoint" as const : "sqlite" as const},market,requested_interval,resolved_interval,turnover_scope,date_bounds,bars,
      overlays:{...(connect ? {connect}:{}),...(flow ? {flow}:{}),...(mcap ? {mcap}:{}),...(events ? {events}:{})}};
  } finally { d.close(); }
}

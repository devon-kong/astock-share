import path from "node:path";
import { LegacyData, change, dayParam, diff, div, mean, num, obj, pct, pitRows, readJson, sum, text, validDay } from "./db.ts";
import { INDEX, INDEX_CODES, LABEL, MARKETS, REVIEW_REP, SCOPE, closeSupplements, connectData, fundamentals, key, largeNet, marketFlows, marketParam, marketScopes, returnPct, safeUrl, sqliteQuotes, totalNet } from "./market.ts";
import { calendarPreview } from "./calendar.ts";
import { flowQuality, flowQualityNote, flowRetryPending } from "./flow_quality.ts";
import type { ServiceContext } from "../../service.ts";

const dayLabel = { SSE:LABEL.SSE,SZSE:LABEL.SZSE,HS_ALL:"沪深合计" };
type Sector = [string,number,number,number];
async function structure(d: LegacyData, days: string[], at: number, signal?:AbortSignal) {
  const day=days[at];
  const dates=day ? days.slice(Math.max(0,at-5),at+1) : [];
  let raw: ReturnType<typeof obj> = {};
  if (day) try { raw=obj(readJson(path.join(d.paths.structure,`${day}.json`))); } catch { /* try PIT */ }
  const windows=obj(raw.windows);
  const archivedBreadth=obj(obj(windows[day ?? ""]).breadth);
  const breadth = day && !(archivedBreadth.SSE && archivedBreadth.SZSE)
    ? closeSupplements(d,day,day,"breadth")[0]?.payload ?? archivedBreadth : archivedBreadth;
  const sectors=new Map<string,Sector[]>();
  for (const date of dates) {
    const s=obj(windows[date]).sectors;
    if (Array.isArray(s)) sectors.set(date,s.filter((r):r is Sector=>Array.isArray(r) && typeof r[0] === "string" && r.slice(1,4).length === 3 && r.slice(1,4).every(x=>num(x)!==null)));
  }
  if (day && (!breadth.SSE || !breadth.SZSE)) {
    const data=await pitRows(d,"structure",dates[0]!,day,"",signal);
    const refs=fundamentals(d,dates[0]!,day);
    const good=new Set<string>();
    for (const [kind,date,scope,covered,median,above3,below3,up,down,flat,amount] of data) if (kind === "breadth" && typeof date === "string") {
      if (scope !== "SSE" && scope !== "SZSE") continue;
      const r=refs.breadth(date,SCOPE[scope]), listed=num(r?.listed_count), turnover=refs.measure(date,[SCOPE[scope]],"turnover");
      const matched=r?.up_count === up && r?.down_count === down && r?.flat_count === flat;
      const cov=div(num(covered),listed), amt=div(num(amount),turnover);
      if (!matched && !(r?.up_count == null && cov !== null && cov>=.99 && cov<=1.01 && amt !== null && amt>=.995 && amt<=1.005)) continue;
      good.add(key(date,scope));
      if (date === day) breadth[scope]={covered,median,above3,below3};
    }
    const both=(v: unknown)=>good.has(key(v,"SSE")) && good.has(key(v,"SZSE"));
    for (const [kind,date,scope,count,ret,amount] of data) if (both(date) && typeof date === "string") {
      if (kind === "breadth" && scope === "HS_ALL" && date === day) breadth.combinedMedian=ret;
      if (kind === "industry" && typeof scope === "string" && typeof count === "number" && num(ret)!==null && num(amount)!==null) {
        const a=sectors.get(date) ?? []; a.push([scope,count,Number(ret),Number(amount)]); sectors.set(date,a);
      }
    }
  }
  const sse=obj(breadth.SSE), szse=obj(breadth.SZSE);
  const stock_dist={rows:(["SSE","SZSE","HS_ALL"] as const).map(scope=>{
    const r=obj(breadth[scope]);
    const combined = (k:string)=>sum([num(sse[k]),num(szse[k])]);
    const covered=scope === "HS_ALL" ? combined("covered") : num(r.covered);
    const above=scope === "HS_ALL" ? combined("above3") : num(r.above3);
    const below=scope === "HS_ALL" ? combined("below3") : num(r.below3);
    return {scope,label:dayLabel[scope],covered,median_pct:num(scope === "HS_ALL" ? breadth.combinedMedian : r.median),above3_count:above,above3_pct:pct(above,covered),below3_count:below,below3_pct:pct(below,covered)};
  }),note:breadth.SSE && breadth.SZSE ? "沪深可核验的个股涨跌统计，不含北交所。" : "所选日期缺少已核验的沪深个股涨跌分布。"};
  if (day && (!breadth.SSE || !breadth.SZSE)) d.gap(stock_dist.note);
  let style=Array.isArray(raw.style) ? raw.style : [];
  if (day && style.length < 4) {
    const values = closeSupplements(d,day,day,"style")[0]?.payload.values;
    if (Array.isArray(values) && values.length === 4 && values.every(v => num(v) !== null)) style = values;
  }
  if (day && style.length < 4 && dates.length>=2) {
    const p=await Promise.all(["sh.000300","sh.000852"].map(code=>pitRows(d,"index",code,dates[0]!,day,signal)));
    style=p.flatMap(rows=>{
      const r=rows.find(r=>r[0]===day), prev=dates.length === 6 ? rows.find(r=>r[0]===dates[0]) : undefined;
      return [change(num(r?.[4]),num(r?.[5])),change(num(r?.[4]),num(prev?.[4]))];
    });
  }
  const spread1=diff(num(style[0]),num(style[2])), spread5=diff(num(style[1]),num(style[3]));
  const style_compare={rows:[{key:"HS300" as const,label:"沪深300",day_pct:num(style[0]),cum_5d_pct:num(style[1])},{key:"CSI1000" as const,label:"中证1000",day_pct:num(style[2]),cum_5d_pct:num(style[3])},
    {key:"SPREAD" as const,label:"300 减 1000（百分点）",day_pct:spread1,cum_5d_pct:spread5}],note:spread1 === null || spread5 === null ? "部分风格指数缺少所需的当日或前五日收盘。" : null};
  if(day && style_compare.note) d.gap(style_compare.note);
  const eligible=(rows: Sector[] = [])=>{
    const total=rows.reduce((a,r)=>a+r[1],0), known=rows.reduce((a,r)=>a+(r[0]?r[1]:0),0);
    const turnover=rows.reduce((a,r)=>a+r[3],0);
    return new Map(known/total>=.9 && turnover>0 ? rows.filter(r=>r[0] && r[1]>=5).map(([n,count,ret,amt])=>[n,{count,ret,share:pct(amt,turnover)}]) : []);
  };
  const groups=dates.map(date=>eligible(sectors.get(date)));
  const current=groups.at(-1) ?? eligible(), prior=groups.at(-2);
  const national=day && dates.length === 6 ? sqliteQuotes(d,"399317",dates[0]!,day,false) : [];
  const base=change(national.find(r=>r.date===day)?.close ?? null,national.find(r=>r.date===dates[0])?.close ?? null);
  const items=[...current].map(([industry,r])=>{
    const returns=groups.slice(-5).map(g=>g.get(industry)?.ret ?? null);
    const cum=returns.length===5 && returns.every(v=>v!==null) ? 100*(returns.reduce<number>((s,v)=>s*(1+v!/100),1)-1) : null;
    return {industry,stock_count:r.count,ew_day_pct:r.ret,ew_5d_pct:cum,excess_5d_pct:diff(cum,base),turnover_share_pct:r.share,turnover_share_chg_pp:diff(r.share,prior?.get(industry)?.share ?? null)};
  });
  const rank=(field:"ew_day_pct"|"ew_5d_pct"|"turnover_share_pct",asc=false)=>items.filter(r=>r[field]!==null).sort((a,b)=>(asc?1:-1)*(a[field]!-b[field]!) || a.industry.localeCompare(b.industry));
  const industry_perf={day_top:rank("ew_day_pct").slice(0,5),day_bottom:rank("ew_day_pct",true).slice(0,5),cum5_top:rank("ew_5d_pct").slice(0,5),cum5_bottom:rank("ew_5d_pct",true).slice(0,5),
    top_turnover_industry:rank("turnover_share_pct")[0] ?? null,note:items.length ? "沪深 A 股；至少 5 只可比股票，五日等权收益按日复合。" : "所选日期缺少可核验的沪深行业统计。"};
  if(day && !items.length) d.gap(industry_perf.note);
  return { stock_dist,style_compare,industry_perf,spread1,spread5 };
}

const slotsOf = [["prev_earliest_today","此前发布·本日最早可反应"],["pre_open","当日盘前"],["intraday","当日盘中"],["post_close","当日盘后"],["closed_day","休市日发布"],["other_reaction","其他可反应日"],["unverified","待核实"]] as const;
function eventsFor(d: LegacyData,day: string | null,market: string) {
  const rows=day ? d.all(`SELECT e.*,r.reaction_date,r.reaction_phase,s.source_url,c.session AS publication_session FROM market_event e
    LEFT JOIN event_market r ON r.event_id=e.event_id AND r.calendar_code=?
    LEFT JOIN source_snapshot s ON s.snapshot_id=e.snapshot_id
    LEFT JOIN calendar_day c ON c.calendar_code=? AND c.day=e.published_local_date
    WHERE e.published_local_date=? OR r.reaction_date=? ORDER BY e.published_at_utc,e.event_id`,[market,market,day,day],"日度相关公告") : [];
  type Slot = typeof slotsOf[number][0];
  type EventItem = { event_id:number; title:string; category:string; issuer:string; published_local_date:string;
    published_at_utc:string|null; effective_date:string|null; reaction_date:string|null; reaction_phase:string; summary:string; source_url:string|null };
  const map=new Map<Slot,EventItem[]>();
  for (const r of rows) {
    const {event_id,title,category,issuer,summary,published_local_date}=r;
    if (typeof event_id !== "number" || typeof title !== "string" || typeof category !== "string" ||
      typeof issuer !== "string" || typeof summary !== "string" || !validDay(published_local_date)) {
      d.gap("部分公告的必填字段无法读取");
      continue;
    }
    const published_at_utc=text(r.published_at_utc), reaction_date=text(r.reaction_date);
    const instant=new Date(published_at_utc ?? "");
    const time=Number.isFinite(+instant) ? new Intl.DateTimeFormat("en-GB",{timeZone:"Asia/Shanghai",hour:"2-digit",minute:"2-digit",hourCycle:"h23"}).format(instant) : null;
    const phase=text(r.reaction_phase) ?? "uncertain";
    const slot:Slot=!reaction_date || phase === "uncertain" ? "unverified" : r.publication_session === "closed" ? "closed_day" : published_local_date !== day ? "prev_earliest_today" :
      time && time<"09:30" && reaction_date === day ? "pre_open" : phase === "intraday" && reaction_date === day ? "intraday" : time && time >= (day === "2016-01-04" ? "13:33" : day === "2016-01-07" ? "09:58" : "15:00") ? "post_close" : "other_reaction";
    const items=map.get(slot) ?? [];
    items.push({event_id,title,category,issuer,published_local_date,published_at_utc,effective_date:text(r.effective_date),reaction_date,reaction_phase:phase,summary,source_url:safeUrl(r.source_url)});
    map.set(slot,items);
  }
  return {...(day ? calendarPreview(d,day) : {calendar_day_count:0,calendar_top3:[]}),slots:slotsOf.map(([slot,label])=>({slot,label,items:map.get(slot) ?? []}))};
}
export async function dailyReview(ctx: ServiceContext,q: Record<string,string>,signal?:AbortSignal) {
  signal?.throwIfAborted();
  const requested=dayParam(q.date), market=marketParam(q.market), d=new LegacyData(ctx);
  try {
    const {day,days,at,nav}=d.session(requested);
    const from=days[Math.max(0,at-20)] ?? "", to=day ?? "";
    const f=fundamentals(d,from,to), scopes=(dt:string)=>marketScopes(dt,market);
    const prior=days[at-1];
    const turnover=f.measure(to,scopes(to),"turnover"), previous=prior ? f.measure(prior,scopes(prior),"turnover") : null;
    const ma=at>=20 ? mean(days.slice(at-20,at).map(dt=>f.measure(dt,scopes(dt),"turnover"))) : null;
    const total_cap=f.measure(to,scopes(to),"total_cap"), float_cap=f.measure(to,scopes(to),"float_cap");
    const allTurnover=f.measure(to,marketScopes(to,"ALL"),"turnover");
    const flow=marketFlows(d,to,to).get(key(to,SCOPE[market]));
    const large=largeNet(flow), total=totalNet(flow);
    if (day && turnover === null) d.gap("所选交易日缺少该口径的完整成交额");
    const flow_quality=flowQuality(d,to,SCOPE[market]);
    const flow_note=flow ? flowQualityNote(flow_quality,flow) : null;
    if (flow_note) d.gap(flow_note);
    if (flowRetryPending(d,to)) d.gap('该日新浪资金仍待重试；如显示数值，为上次已归档版本或已对账的净额。');
    if (day && !flow) d.gap("所选交易日没有对应的资金流归档");
    const indices=INDEX_CODES.filter(code=>!("live" in INDEX[code])).map(code=>{
      const quotes=sqliteQuotes(d,code,from,to), row=quotes.find(r=>r.date===day);
      const {close=null,prev_close=null,open=null,high=null,low=null}=row ?? {};
      const last=quotes.slice(-20).map(r=>r.high);
      const max=last.length===20 && last.every(v=>v!==null) ? Math.max(...last as number[]) : null;
      return {code,...INDEX[code],close,prev_close,open,high,low,change_pct:returnPct(row),intraday:{day_change_pct:returnPct(row),overnight_gap_pct:change(open,prev_close),
        open_to_close_pct:change(close,open),amplitude_pct:pct(diff(high,low),prev_close),close_pos_pct:pct(diff(close,low),diff(high,low)),drawdown_20d_pct:change(close,max)}};
    });
    if (day && indices.some(r=>r.close!==null && r.open===null)) d.gap("部分指数当日无可核验的开高低数据");
    const market_compare=MARKETS.filter(m=>m!=="ALL").map(m=>{
      const b=f.breadth(to,SCOPE[m]), t=f.measure(to,[SCOPE[m]],"turnover"), p=prior ? f.measure(prior,[SCOPE[m]],"turnover") : null;
      return { market:m,label:LABEL[m],up_ratio_pct:f.upRatio(to,m),rep_index_code:REVIEW_REP[m],rep_index_name:INDEX[REVIEW_REP[m]].name,rep_index_pct:indices.find(r=>r.code===REVIEW_REP[m])?.change_pct ?? null,
        turnover:t,turnover_chg:diff(t,p),turnover_chg_pct:change(t,p),turnover_share_pct:pct(t,allTurnover),listed_count:num(b?.listed_count),comparable_count:num(b?.comparable_count),up_count:num(b?.up_count),down_count:num(b?.down_count),flat_count:num(b?.flat_count) };
    });
    const {stock_dist,style_compare,industry_perf,spread1,spread5}=await structure(d,days,at,signal);
    const stat=stock_dist.rows.find(r=>r.scope===(market === "ALL" ? "HS_ALL" : market));
    const rows=day ? connectData(d,day,day)(day) : [];
    const events=eventsFor(d,day,market === "ALL" ? "SSE" : market);
    return {meta:d.meta(requested,day,days),flow_quality,market,calendar_nav:nav,kpi:{flow_note,turnover,turnover_chg:diff(turnover,previous),turnover_chg_pct:change(turnover,previous),turnover_ma20:ma,turnover_ma20_ratio:div(turnover,ma),
      total_cap,float_cap,turnover_rate_pct:pct(turnover,float_cap),large_net:large,large_net_ratio_pct:pct(large,turnover),total_net:total,total_net_ratio_pct:pct(total,turnover),
      median_pct:stat?.median_pct ?? null,above3_pct:stat?.above3_pct ?? null,below3_pct:stat?.below3_pct ?? null,style_spread_1d_pp:spread1,style_spread_5d_pp:spread5},indices,market_compare,stock_dist,style_compare,industry_perf,
      connect:{rows,note:day && day>="2024-08-19" ? "北向买卖额与净额按新规不披露；南向金额为港元。" : null},events};
  } finally { d.close(); }
}

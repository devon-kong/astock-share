import { LegacyData, chinaDay, choice, dayParam, mean, num, pct, sum, text, yuan, type Row } from "./db.ts";
import { FLOW_TIERS, INDEX, LABEL, MARKETS, FLOW_REP, SCOPE, amount, connectData, connectDay, fundamentals, key, largeNet, marketFlows, marketParam, marketScopes, pearson, returnPct, sqliteQuotes, totalNet, type Market } from "./market.ts";
import { connectEndpoint } from "./live.ts";
import { MARKET_SCOPE_TO_ID, decodeTopFlows } from "./payload_codec.ts";
import { stockNames } from "./stock_names.ts";
import { flowQualityRange, flowQualityNote, flowRetryPending, hasFlowQuality } from "./flow_quality.ts";
import type { ServiceContext } from "../../service.ts";

const tierLabels=["超大单","大单","小单","散单"];
const boardLabels:Record<string,string>={BSE_TOTAL:"北交所",SSE_MAIN_A:"沪市主板",SSE_STAR:"科创板",SZSE_GEM:"创业板",SZSE_MAIN_A:"深市主板"};
const stockMeasure=FLOW_TIERS.map(t=>`${t}_amount_minor`).join("+");
const S_BIG="super_net_minor+large_net_minor";
const venue=(market:Market)=>market === "ALL" ? null : SCOPE[market];
// Published close supplements use exactly the same grouping fields as the original archive.
const stockFields = "trade_date,symbol,scope_id,board,industry,net_minor,super_net_minor,large_net_minor,super_amount_minor,large_amount_minor,small_amount_minor,retail_amount_minor";
function stockPeriod(d:LegacyData, from:string, to:string) {
  const exists=d.all("SELECT 1 FROM sqlite_schema WHERE name='vra_stock_flow' AND type='table'",[],"逐股补充归档").length>0;
  // The legacy return_pct came from Sina's money-flow quote, not independent
  // day quotes. Keep historical money, but don't present that field as a close.
  const rate=hasFlowQuality(d) ? `CASE WHEN EXISTS (SELECT 1 FROM sina_flow_quality q WHERE q.trade_date=a.trade_date AND q.scope_id=a.scope_id) THEN a.return_pct END` : "NULL";
  const sql=`SELECT ${stockFields},${rate} return_pct FROM stock_money_flow_daily a WHERE trade_date BETWEEN ? AND ?`;
  if (!exists) return {sql,args:[from,to]};
  return {sql:sql+` UNION ALL SELECT ${stockFields},return_pct FROM vra_stock_flow s WHERE trade_date BETWEEN ? AND ?
    AND NOT EXISTS (SELECT 1 FROM stock_money_flow_daily a WHERE a.trade_date=s.trade_date)`,args:[from,to,from,to]};
}
function sectorStatsVersion(d: LegacyData): 0 | 1 | 2 {
  if (!d.all("SELECT 1 FROM sqlite_schema WHERE name='sector_daily_stats' AND type='table'", [], "行业日统计表").length) {
    return 0;
  }
  const cols = new Set(d.all("PRAGMA table_info(sector_daily_stats)", [], "行业日统计表结构").map(r => String(r.name)));
  if (cols.has("sector_id")) return 2;
  if (cols.has("dimension")) return 1;
  return 0;
}
function sectorsFromCompact(d:LegacyData,dates:string[],market:Market,industry:string|undefined,base:number|null) {
  const date=dates.at(-1);
  if (!date) return null;
  const ver=sectorStatsVersion(d);
  if (ver === 0) return null;
  const rows = ver === 2
    ? d.all(
        `SELECT s.trade_date,d.dimension,d.scope_id,s.stock_count,s.traded_count,s.net_minor,s.super_net_minor,s.large_net_minor,
           s.amount_minor,s.covered,s.positive,s.top3_minor,s.comparable,s.up_count,s.ew_return_pct,s.top_flows_blob
         FROM sector_daily_stats s JOIN sector_dict d ON d.sector_id = s.sector_id
         WHERE s.market_scope_id=? AND s.trade_date BETWEEN ? AND ?`,
        [MARKET_SCOPE_TO_ID[SCOPE[market]] ?? 0,dates[0]!,date],
        "板块与行业紧凑日统计",
      )
    : d.all(
        `SELECT trade_date,dimension,scope_id,stock_count,traded_count,net_minor,super_net_minor,large_net_minor,
           amount_minor,covered,positive,top3_minor,comparable,up_count,ew_return_pct,top_buy_json,top_sell_json
         FROM sector_daily_stats WHERE market_scope=? AND trade_date BETWEEN ? AND ?`,
        [SCOPE[market],dates[0]!,date],
        "板块与行业紧凑日统计",
      );
  if (!rows.some(r=>r.trade_date===date)) return null;
  const by=new Map(rows.map(r=>[`${r.dimension}/${key(r.trade_date,r.scope_id)}`,r]));
  const coverage=(r?: Row)=>r && r.covered === r.traded_count ? pct(num(r.positive),num(r.traded_count)) : null;
  const up=(r?: Row)=>pct(num(r?.up_count),num(r?.comparable));
  const rowAmt=(r?: Row)=>yuan(r?.amount_minor);
  const relevance=(r:Row)=>{
    const day=dates.map(dt=>by.get(`${r.dimension}/${key(dt,r.scope_id)}`));
    const complete=day.length === 5 && day.every(v=> (rowAmt(v) ?? 0)>0);
    const large_net_5d=complete ? sum(day.map(largeNet)) : null;
    const rets=day.map(v=>num(v?.ew_return_pct));
    const ret=complete && rets.every(v=>v!==null) ? 100*(rets.reduce<number>((x,v)=>x*(1+v!/100),1)-1) : null;
    const l=largeNet(r), amt=rowAmt(r);
    return {dimension:r.dimension === "board" ? "board" as const : "industry" as const,name:r.dimension === "board" ? boardLabels[String(r.scope_id)] ?? String(r.scope_id) : String(r.scope_id),
      stock_count:num(r.stock_count)!,traded_count:num(r.traded_count)!,large_net:l,total_net:totalNet(r),amount:amt,intensity_1d_pct:pct(l,amt),intensity_5d_pct:complete ? pct(large_net_5d,sum(day.map(rowAmt))) : null,
      large_net_5d,buy_coverage_pct:coverage(r),top3_share_pct:pct(yuan(r.top3_minor) ?? (r.covered===r.traded_count && r.positive===0 ? 0 : null),l===null ? null : Math.abs(l)),excess_5d_pct:ret!==null && base!==null ? ret-base : null,up_ratio_pct:up(r)};
  };
  const out=rows.filter(r=>r.trade_date === date).map(relevance).sort((a,b)=>(b.large_net ?? -Infinity)-(a.large_net ?? -Infinity) || a.name.localeCompare(b.name));
  const boards=out.filter(r=>r.dimension === "board"),industries=out.filter(r=>r.dimension === "industry");
  const it=industry ? industries.find(r=>r.name===industry) : null;
  let drilldown=null;
  if(it && industry) {
    const cur=by.get(`industry/${key(date,industry)}`);
    const series_5d=dates.map(dt=>{const r=by.get(`industry/${key(dt,industry)}`); return {date:dt,large_net:largeNet(r),buy_coverage_pct:coverage(r),up_ratio_pct:up(r)};});
    const names=stockNames(d.paths.root,date,d);
    let top_buy: { symbol: string; name: string | null; large_net: number | null; return_pct: number | null; amount: number | null }[];
    let top_sell: { symbol: string; name: string | null; large_net: number | null; return_pct: number | null; amount: number | null }[];
    if (ver === 2) {
      const decoded = decodeTopFlows(cur?.top_flows_blob);
      const mapEntry = (x: { symbol: string; large_net: number | null; return_pct: number | null; amount: number | null }) => ({
        symbol: x.symbol,
        name: names.get(x.symbol) ?? null,
        large_net: x.large_net,
        return_pct: x.return_pct,
        amount: x.amount,
      });
      top_buy = decoded.top_buy.map(mapEntry);
      top_sell = decoded.top_sell.map(mapEntry);
    } else {
      const parseTop=(raw:unknown)=>{
        if (typeof raw !== "string" || !raw) return [];
        try {
          const arr=JSON.parse(raw);
          if (!Array.isArray(arr)) return [];
          return arr.map((x:Record<string,unknown>)=>({
            symbol:String(x.symbol),
            name:names.get(String(x.symbol)) ?? (typeof x.name === "string" ? x.name : null),
            large_net:num(x.large_net),
            return_pct:num(x.return_pct),
            amount:num(x.amount),
          }));
        } catch { return []; }
      };
      top_buy = parseTop(cur?.top_buy_json);
      top_sell = parseTop(cur?.top_sell_json);
    }
    drilldown={industry,kpis:{large_net_5d:it.large_net_5d,intensity_5d_pct:it.intensity_5d_pct,avg_buy_coverage_pct:series_5d.length===5 ? mean(series_5d.map(r=>r.buy_coverage_pct)) : null,excess_5d_pct:it.excess_5d_pct},series_5d,
      top_buy,top_sell};
  } else if(industry) d.gap("该交易日及市场没有所选行业的逐股归档");
  return {boards,industries,drilldown};
}
function sectors(d:LegacyData,dates:string[],market:Market,industry:string|undefined,base:number|null) {
  const date=dates.at(-1);
  if (!date) return {boards:[],industries:[],drilldown:null};
  const compact=sectorsFromCompact(d,dates,market,industry,base);
  if (compact) return compact;
  const stockFilter=venue(market) ? " AND scope_id=?" : "";
  const period=stockPeriod(d,dates[0]!,date);
  const args=[...period.args,...(venue(market) ? [SCOPE[market]] : [])];
  const common=`sum(net_minor) net_minor, sum(super_net_minor) super_net_minor,sum(large_net_minor) large_net_minor,
    sum(super_amount_minor) super_amount_minor,sum(large_amount_minor) large_amount_minor,sum(small_amount_minor) small_amount_minor,sum(retail_amount_minor) retail_amount_minor,
    count(*) stock_count,count(*) FILTER(WHERE (${stockMeasure})>0) traded_count`;
  const rows=d.all(`WITH archive AS (${period.sql}), stock AS (SELECT * FROM archive WHERE 1=1${stockFilter}), grouped AS (
      SELECT trade_date,'industry' dimension,industry scope_id,${common} FROM stock WHERE nullif(industry,'') IS NOT NULL GROUP BY 1,3
      UNION ALL SELECT trade_date,'board',board,${common} FROM stock GROUP BY 1,3
    ), active AS (SELECT * FROM stock WHERE (${stockMeasure})>0), typed AS (
      SELECT trade_date,'industry' dimension,industry scope_id,(${S_BIG}) big,return_pct,symbol FROM active WHERE nullif(industry,'') IS NOT NULL
      UNION ALL SELECT trade_date,'board',board,(${S_BIG}),return_pct,symbol FROM active
    ), ranked AS (SELECT *,row_number() OVER(PARTITION BY trade_date,dimension,scope_id ORDER BY big DESC,symbol) rank FROM typed), derived AS (
      SELECT trade_date,dimension,scope_id,count(big) covered,count(*) FILTER(WHERE big>0) positive,
        sum(big) FILTER(WHERE big>0 AND rank<=3) top3, count(return_pct) comparable,count(*) FILTER(WHERE return_pct>0) up,avg(return_pct) ret
      FROM ranked GROUP BY 1,2,3
    ) SELECT g.*,r.covered,r.positive,r.top3,r.comparable,r.up,r.ret FROM grouped g LEFT JOIN derived r USING(trade_date,dimension,scope_id)`,args,"板块与行业逐股统计",30_000);
  const by=new Map(rows.map(r=>[`${r.dimension}/${key(r.trade_date,r.scope_id)}`,r]));
  const coverage=(r?: Row)=>r && r.covered === r.traded_count ? pct(num(r.positive),num(r.traded_count)) : null;
  const up=(r?: Row)=>pct(num(r?.up),num(r?.comparable));
  const relevance=(r:Row)=>{
    const day=dates.map(dt=>by.get(`${r.dimension}/${key(dt,r.scope_id)}`));
    const complete=day.length === 5 && day.every(v=> (amount(v) ?? 0)>0);
    const large_net_5d=complete ? sum(day.map(largeNet)) : null;
    const rets=day.map(v=>num(v?.ret));
    const ret=complete && rets.every(v=>v!==null) ? 100*(rets.reduce<number>((x,v)=>x*(1+v!/100),1)-1) : null;
    const l=largeNet(r), amt=amount(r);
    return {dimension:r.dimension === "board" ? "board" as const : "industry" as const,name:r.dimension === "board" ? boardLabels[String(r.scope_id)] ?? String(r.scope_id) : String(r.scope_id),
      stock_count:num(r.stock_count)!,traded_count:num(r.traded_count)!,large_net:l,total_net:totalNet(r),amount:amt,intensity_1d_pct:pct(l,amt),intensity_5d_pct:complete ? pct(large_net_5d,sum(day.map(amount))) : null,
      large_net_5d,buy_coverage_pct:coverage(r),top3_share_pct:pct(yuan(r.top3) ?? (r.covered===r.traded_count && r.positive===0 ? 0 : null),l===null ? null : Math.abs(l)),excess_5d_pct:ret!==null && base!==null ? ret-base : null,up_ratio_pct:up(r)};
  };
  const out=rows.filter(r=>r.trade_date === date).map(relevance).sort((a,b)=>(b.large_net ?? -Infinity)-(a.large_net ?? -Infinity) || a.name.localeCompare(b.name));
  const boards=out.filter(r=>r.dimension === "board"),industries=out.filter(r=>r.dimension === "industry");
  const it=industry ? industries.find(r=>r.name===industry) : null;
  let drilldown=null;
  if(it && industry) {
    const daily=stockPeriod(d,date,date);
    const list=d.all(`WITH archive AS (${daily.sql}) SELECT symbol,${S_BIG} big,return_pct,(${stockMeasure}) amount FROM archive
      WHERE trade_date=? AND industry=? AND (${stockMeasure})>0${stockFilter} ORDER BY big DESC,symbol`,[...daily.args,date,industry,...(venue(market)?[SCOPE[market]]:[])],"行业个股明细");
    const series_5d=dates.map(dt=>{const r=by.get(`industry/${key(dt,industry)}`); return {date:dt,large_net:largeNet(r),buy_coverage_pct:coverage(r),up_ratio_pct:up(r)};});
    const names=stockNames(d.paths.root,date,d);
    const stock=(r:Row)=>({symbol:String(r.symbol),name:names.get(String(r.symbol)) ?? null,large_net:yuan(r.big),return_pct:num(r.return_pct),amount:yuan(r.amount)});
    drilldown={industry,kpis:{large_net_5d:it.large_net_5d,intensity_5d_pct:it.intensity_5d_pct,avg_buy_coverage_pct:series_5d.length===5 ? mean(series_5d.map(r=>r.buy_coverage_pct)) : null,excess_5d_pct:it.excess_5d_pct},series_5d,
      top_buy:list.filter(r=>(num(r.big) ?? 0)>0).slice(0,3).map(stock),top_sell:list.filter(r=>(num(r.big) ?? 0)<0).reverse().slice(0,3).map(stock)};
  } else if(industry) d.gap("该交易日及市场没有所选行业的逐股归档");
  return {boards,industries,drilldown};
}

export async function moneyFlow(ctx:ServiceContext,q:Record<string,string>,abort?:AbortSignal) {
  abort?.throwIfAborted();
  const requested=dayParam(q.date), market=marketParam(q.market);
  const signal=choice(q.signal,["net","gross_in","margin_buy"] as const,"net"), horizon=choice(q.horizon,["same_day","next_day"] as const,"same_day");
  const d=new LegacyData(ctx,true);
  try {
    const {day,days,at,nav}=d.session(requested), date=day ?? "";
    const from=days[Math.max(0,at-252)] ?? "";
    const funds=marketFlows(d,from,date), fund=(dt:string,m:Market)=>funds.get(key(dt,SCOPE[m]));
    const current=fund(date,market);
    const large=largeNet(current), total=totalNet(current);
    const margins=new Map(d.all("SELECT trade_date,scope_id,buy_minor,net_minor FROM margin_flow_daily WHERE trade_date BETWEEN ? AND ?",[from,date],"两融披露").map(r=>[key(r.trade_date,r.scope_id),r]));
    const margin=(dt:string,m:Market,field:"buy_minor"|"net_minor")=>sum(marketScopes(dt,m).map(s=>yuan(margins.get(key(dt,s.split("_")[0]))?.[field])));
    const recentMargins=(m:Market)=>{
      const dt=days.slice(0,at+1).reverse().find(t=>margin(t,m,"buy_minor")!==null && margin(t,m,"net_minor")!==null);
      return {margin_date:dt ?? null,margin_buy:dt ? margin(dt,m,"buy_minor") : null,margin_net:dt ? margin(dt,m,"net_minor") : null};
    };
    const codes=[...new Set([...Object.values(FLOW_REP),"399106.SZ" as const])];
    const quotes=new Map(codes.map(code=>[code,new Map(sqliteQuotes(d,code,from,date,false).map(r=>[r.date,r]))]));
    const ret=(dt:string,m:Market)=>returnPct(quotes.get(FLOW_REP[m])?.get(dt));
    const chosen=recentMargins(market);
    const mkt=MARKETS.map(m=>({market:m,label:LABEL[m],large_net:largeNet(fund(date,m)),total_net:totalNet(fund(date,m)),index_name:INDEX[FLOW_REP[m]].name,index_pct:ret(date,m),...recentMargins(m)}));
    let streak_days=0;
    if (large) for (let i=at;i>=0;i--) {
      const v=largeNet(fund(days[i]!,market));
      if (v===null || Math.sign(v)!==Math.sign(large)) break;
      streak_days+=Math.sign(large);
    }
    const f=fundamentals(d,date,date), turnover=f.measure(date,marketScopes(date,market),"turnover");
    const dates=days.slice(Math.max(0,at-19),at+1);
    const trend_20d=dates.map(dt=>({date:dt,large_net:largeNet(fund(dt,market)),total_net:totalNet(fund(dt,market)),index_pct:ret(dt,market)}));
    const load=connectData(d,dates[0] ?? "",date);
    const latest_rows=day ? load(day) : [];
    const byQuality=flowQualityRange(d,from,date,SCOPE[market]);
    const flow_quality=byQuality.get(date) ?? null;
    const completeSides=(dt:string, quality=byQuality.get(dt))=>
      quality ? num(quality.traded_count)!>0 && quality.same_day_sides===quality.traded_count :
        fund(dt,market)?.supplemental===1 && fund(dt,market)?.sides_complete===1 &&
          fund(dt,market)?.same_day_sides===fund(dt,market)?.traded_count && num(fund(dt,market)?.same_day_sides)!>0;
    const showSides=completeSides(date);
    const tiersRows=FLOW_TIERS.map((tier,i)=>({tier,label:tierLabels[i]!,net:yuan(current?.[`${tier}_net_minor`]),inflow:showSides ? yuan(current?.[`${tier}_in_minor`]) : null,outflow:showSides ? yuan(current?.[`${tier}_out_minor`]) : null,amount:yuan(current?.[`${tier}_amount_minor`])}));
    const gross_coverage_note=tiersRows.some(r=>r.inflow===null || r.outflow===null) ? "单边仅在新浪同日盘后原件覆盖完整时展示；不以总额或净额倒推。" : "新浪同日盘后主动买卖口径，金额未独立核实。";
    const historical=days.slice(Math.max(0,at-119),at+1);
    const measure=(dt:string)=>signal === "margin_buy" ? margin(dt,market,"buy_minor") : signal === "gross_in" ?
      (completeSides(dt) ? sum(FLOW_TIERS.map(t=>yuan(fund(dt,market)?.[`${t}_in_minor`]))) : null) : largeNet(fund(dt,market));
    const observations=(code:typeof codes[number])=>historical.flatMap(dt=>{
      const target=horizon === "same_day" ? dt : days[days.indexOf(dt)+1];
      if (!target || target>date) return [];
      const x=measure(dt), y=returnPct(quotes.get(code)?.get(target));
      return x!==null && y!==null ? [{date:dt,x_yi:x/1e8,y_pct:y,is_selected:dt===date}] : [];
    });
    const scatter_benchmark={code:FLOW_REP[market],name:INDEX[FLOW_REP[market]].name};
    const benchmarks=codes.map(code=>{const p=observations(code);return {code,name:INDEX[code].name,n:p.length,pearson_r:pearson(p.map(r=>[r.x_yi,r.y_pct]))};});
    const baseRows=quotes.get("399317");
    const baseNow=baseRows?.get(date)?.close, basePrev=at>=5 ? baseRows?.get(days[at-5]!)?.close : null;
    const details=sectors(d,days.slice(Math.max(0,at-4),at+1),market,q.industry,baseNow!=null && basePrev ? (baseNow/basePrev-1)*100 : null);
    if(day && !current) d.gap("所选交易日缺少市场四档资金归档");
    if(day && chosen.margin_date !== day) d.gap(chosen.margin_date ? `融资最近完整披露为 ${chosen.margin_date}，非所选交易日` : "缺少所选市场融资披露");
    if(day && tiersRows.some(r=>r.inflow===null || r.outflow===null)) d.gap(gross_coverage_note);
    if(day && day>="2024-08-19") d.gap("北向买卖额及净额按新规不披露");
    const money=(v:number)=>`${(Math.abs(v)/1e8).toFixed(2)} 亿元`;
    const headline=large===null ? `${LABEL[market]}没有可核验的大单净额` : `${date} ${LABEL[market]}大单${large<0?"净流出":large>0?"净流入":"净额"} ${money(large)}`;
    const bullets=[total===null ? "全单净额缺少记录。" : `全单净额 ${total<0?"−":""}${money(total)}。`,chosen.margin_date && chosen.margin_net!==null ? `${chosen.margin_date} 融资净额 ${chosen.margin_net<0?"−":""}${money(chosen.margin_net)}。` : "没有可核验的融资披露。"];
    const detailSources=["SELECT max(trade_date) AS day FROM stock_money_flow_daily WHERE trade_date<=?"+(venue(market) ? " AND scope_id=?" : "")];
    const detailArgs: (string | number)[] = [...(venue(market) ? [date,SCOPE[market]] : [date])];
    if (d.all("SELECT 1 FROM sqlite_schema WHERE name='vra_stock_flow' AND type='table'",[],"逐股补充归档").length) {
      detailSources.push("SELECT max(trade_date) AS day FROM vra_stock_flow WHERE trade_date<=?"+(venue(market) ? " AND scope_id=?" : ""));
      detailArgs.push(...(venue(market) ? [date,SCOPE[market]] : [date]));
    }
    const secVer = sectorStatsVersion(d);
    if (secVer === 2) {
      detailSources.push("SELECT max(trade_date) AS day FROM sector_daily_stats WHERE trade_date<=? AND market_scope_id=?");
      detailArgs.push(date, MARKET_SCOPE_TO_ID[SCOPE[market]] ?? 0);
    } else if (secVer === 1) {
      detailSources.push("SELECT max(trade_date) AS day FROM sector_daily_stats WHERE trade_date<=? AND market_scope=?");
      detailArgs.push(date, SCOPE[market]);
    }
    const latest_detail_date=text(d.all(`SELECT max(day) day FROM (${detailSources.join(" UNION ALL ")})`,
      detailArgs,"逐股明细归档日")[0]?.day);
    const lastNet = [...funds.values()].filter(row => row.scope_id === SCOPE[market] && largeNet(row)!==null).map(row => String(row.trade_date)).sort().at(-1);
    const latest_flow_date = [latest_detail_date,lastNet].filter((dt): dt is string => !!dt).sort().at(-1) ?? null;
    const source_note=current ? flowQualityNote(flow_quality ?? undefined,current) : null;
    if (source_note) d.gap(source_note);
    if (flowRetryPending(d,date)) d.gap('该日新浪资金仍待重试；如显示数值，为上次已归档版本或已对账的净额，缺失的单边不会补算。');
    if (dates.slice(-5).some(dt=>!fund(dt,market)?.supplemental && !byQuality.has(dt)))
      d.gap('近五日若缺独立逐股日行情，板块涨跌幅及超额收益留空；不使用新浪资金表的报价计算。');
    const meta=d.meta(requested,day,days);
    // Do not pin the WAL while waiting for live, optional north/south-bound data.
    d.close();
    let live_supplement_note:string|null=null;
    if (day && day === chinaDay() && !requested && latest_rows.some(r=>r.turnover===null || r.buy_sell_status==="missing")) {
      const wantsSouth=latest_rows.slice(2).some(r=>r.turnover===null || r.buy_sell_status==="missing");
      const wantsNorth=latest_rows.slice(0,2).some(r=>r.turnover===null);
      const [south,north]=await Promise.all([wantsSouth ? connectEndpoint(ctx,"em_southbound_flow",{channel:"sh",page_size:5},abort).then(async sh=>[...sh,...await connectEndpoint(ctx,"em_southbound_flow",{channel:"sz",page_size:5},abort)]) : [],wantsNorth ? connectEndpoint(ctx,"ths_hsgt_realtime",{},abort) : []]);
      let supplemented=false;
      for(const [i,ch] of [[2,"sh"],[3,"sz"]] as const) {
        const r=latest_rows[i]!;
        const metric=(f:string)=>{const n=num(south.find(e=>e.period===date && e.record_key===`${date}|${ch}` && e.field===f)?.value);return n===null ? null : n*1e6;};
        if(r.turnover===null) { const n=metric("southbound_turnover"); if(n!==null) {r.turnover=n; supplemented=true;} }
        const b=metric("southbound_buy"),s=metric("southbound_sell"),n=metric("southbound_net_buy");
        if(r.buy_sell_status==="missing" && b!==null && s!==null && n!==null) {Object.assign(r,{buy:b,sell:s,net:n,buy_sell_status:"available"});supplemented=true;}
      }
      live_supplement_note=supplemented ? "南向缺项使用东财同交易日披露补充；仅内存，未回写旧库。" : "注册实时端点未提供可补齐的同日收盘字段；历史归档不变。";
      if(north.length) live_supplement_note+=" 同花顺分钟净买入不等同于官方收盘披露，未替代北向字段。";
    }
    const connect=dates.map(dt=>connectDay(dt===day ? latest_rows : load(dt)));
    return {meta,flow_quality,market,latest_flow_date,latest_detail_date,calendar_nav:nav,plain_summary:{headline,bullets,source_note,caliber_note:"大单为新浪超大单与大单之和；相关系数为历史配对统计，不代表因果或投资建议。"},
      kpis:{large_net:large,total_net:total,margin_net:chosen.margin_net,margin_date:chosen.margin_date,index_name:INDEX[FLOW_REP[market]].name,index_pct:ret(date,market),streak_days,large_ratio_pct:pct(large,turnover)},
      trend_20d,tiers:{rows:tiersRows,gross_coverage_note},markets:mkt,connect_trend:{dates,north_turnover:connect.map(r=>r.north_turnover),north_net:connect.map(r=>r.north_net),south_turnover:connect.map(r=>r.south_turnover),south_net:connect.map(r=>r.south_net),latest_rows,live_supplement_note},...details,
      correlation:{signal,horizon,benchmarks,scatter_benchmark,points:observations(scatter_benchmark.code)}};
  } finally { d.close(); }
}

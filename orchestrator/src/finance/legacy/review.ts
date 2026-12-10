import path from "node:path";
import { LegacyData, cached, change, chinaDay, dayParam, diff, div, mean, num, obj, pct, pitRows, readJson, sum, text, validDay } from "./db.ts";
import { INDEX, INDEX_CODES, LABEL, MARKETS, REVIEW_REP, SCOPE, closeSupplements, connectData, flowArchive, fundamentals, key, largeNet, marketFlows, marketParam, marketScopes, returnPct, safeUrl, sqliteQuotes, totalNet, type FlowArchiveDay } from "./market.ts";
import { stockNames } from "./stock_names.ts";
import { calendarPreview } from "./calendar.ts";
import { flowQuality, flowQualityNote, flowRetryPending } from "./flow_quality.ts";
import { ServiceError, type ServiceContext } from "../../service.ts";
import { readCloseFactsStatus } from "../review_snapshot.ts";

const dayLabel = { SSE:LABEL.SSE,SZSE:LABEL.SZSE,HS_ALL:"沪深合计" };
type Sector = [string,number,number,number];
async function structure(d: LegacyData, days: string[], at: number, signal: AbortSignal | undefined, archive: () => Map<string, FlowArchiveDay>) {
  const day=days[at];
  const dates=day ? days.slice(Math.max(0,at-5),at+1) : [];
  let raw: ReturnType<typeof obj> = {};
  if (day) try { raw=obj(readJson(path.join(d.paths.structure,`${day}.json`))); } catch { /* try PIT */ }
  const windows=obj(raw.windows);
  const archivedBreadth=obj(obj(windows[day ?? ""]).breadth);
  const closeBreadth = day && !(archivedBreadth.SSE && archivedBreadth.SZSE)
    ? closeSupplements(d,day,day,"breadth")[0]?.payload : undefined;
  const breadth = closeBreadth ?? archivedBreadth;
  let flowDay: FlowArchiveDay | undefined, flowLoaded = false;
  const getFlowDay = () => { if (!flowLoaded) { flowDay = day ? archive().get(day) : undefined; flowLoaded = true; } return flowDay; };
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
  // Official breadth (market_daily) and the PIT structure window stop before
  // 2026-12-08 in the current archive. Fill only the missing scopes from the
  // audited per-stock flow rows; never overwrite an official/PIT value and
  // never borrow a neighbouring day.
  let breadthCountsFromFlow = false, breadthMedianFromFlow = false, industriesFromFlow = false;
  const flow = getFlowDay();
  const needsBreadthCounts = Boolean(closeBreadth) && (num(obj(breadth.SSE).up) === null || num(obj(breadth.SZSE).up) === null);
  const pastDay = Boolean(day && day < chinaDay());
  if (day && (!breadth.SSE || !breadth.SZSE || needsBreadthCounts) && flow) {
    for (const [slot,scope] of [["SSE","SSE_A"],["SZSE","SZSE_A"]] as const) {
      const src = flow.validScopes.includes(scope) ? flow.breadth.get(scope) : undefined;
      if (!src) continue;
      const target = obj(breadth[slot]);
      if (num(target.covered) !== null && num(target.median) !== null) {
        if (pastDay && num(target.up) === null) {
          target.up = src.up; target.down = src.down; target.flat = src.flat;
          breadthCountsFromFlow = true;
        }
      } else {
        breadth[slot] = { covered: src.covered, median: src.median_pct, above3: src.above3,
          below3: src.below3, ...(pastDay ? { up: src.up, down: src.down, flat: src.flat } : {}) };
        breadthCountsFromFlow = pastDay; breadthMedianFromFlow = true;
      }
    }
    if (breadth.SSE && breadth.SZSE && num(breadth.combinedMedian) === null) breadth.combinedMedian = flow.combinedMedian;
  }
  // Industry equal-weight needs both SSE and SZSE audited on the exact same
  // date. A single-scope audit must not unlock the other scope or the whole
  // 5-day window. If the current day has no PIT/structure sectors, only dates
  // with both scopes valid are filled; invalid days are removed so PIT and
  // stock-archive universes never get mixed.
  const flowBoth = Boolean(flow && flow.validScopes.includes("SSE_A") && flow.validScopes.includes("SZSE_A"));
  const useFlowWindow = Boolean(day && flowBoth && (sectors.get(day)?.length ?? 0) === 0);
  if (useFlowWindow) {
    for (const date of dates) {
      const fd = archive().get(date);
      const both = Boolean(fd && fd.validScopes.includes("SSE_A") && fd.validScopes.includes("SZSE_A"));
      if (!both) { sectors.delete(date); continue; }
      const rows = fd!.industries.flatMap((x): Sector[] =>
        x.amount === null || x.ew_day_pct === null ? [] : [[x.industry, x.stock_count, x.ew_day_pct, x.amount]]);
      if (fd!.unknownCount > 0) rows.push(["", fd!.unknownCount, 0, fd!.unknownAmount ?? 0]);
      sectors.set(date, rows); industriesFromFlow = true;
    }
  }
  if ((breadthCountsFromFlow || breadthMedianFromFlow || industriesFromFlow) && (breadth.SSE && breadth.SZSE)) {
    for (let i = d.gaps.length - 1; i >= 0; i--) {
      if (d.gaps[i] === "本地 PIT DuckDB 查询失败或超时" || d.gaps[i].startsWith("本地 PIT 结构库仅覆盖至")) d.gaps.splice(i,1);
    }
    d.gap("本地 PIT 结构库未覆盖该日，缺失的宽度/行业已用同日东财涨跌幅+新浪金额归档补齐。");
  }
  const windowDates = dates.slice(-5);
  const auditDays = useFlowWindow ? windowDates.filter(dt => {
    const fd = archive().get(dt);
    return Boolean(fd && fd.validScopes.includes("SSE_A") && fd.validScopes.includes("SZSE_A"));
  }).length : 0;
  const sse=obj(breadth.SSE), szse=obj(breadth.SZSE);
  const stock_dist={source: breadthMedianFromFlow ? "stock_archive" as const : (breadth.SSE && breadth.SZSE ? "official" as const : null),
    counts_source: breadthCountsFromFlow ? "stock_archive" as const : (breadth.SSE && breadth.SZSE && num(obj(breadth.SSE).up) !== null ? "official" as const : null),
    return_source: (breadthMedianFromFlow || breadthCountsFromFlow) ? "eastmoney_change_rate" as const : null,
    amount_source: (breadthMedianFromFlow || breadthCountsFromFlow) ? "sina_moneyflow" as const : null,
    rows:(["SSE","SZSE","HS_ALL"] as const).map(scope=>{
    const r=obj(breadth[scope]);
    const combined = (k:string)=>sum([num(sse[k]),num(szse[k])]);
    const covered=scope === "HS_ALL" ? combined("covered") : num(r.covered);
    const above=scope === "HS_ALL" ? combined("above3") : num(r.above3);
    const below=scope === "HS_ALL" ? combined("below3") : num(r.below3);
    return {scope,label:dayLabel[scope],covered,median_pct:num(scope === "HS_ALL" ? breadth.combinedMedian : r.median),above3_count:above,above3_pct:pct(above,covered),below3_count:below,below3_pct:pct(below,covered)};
  }),note:breadth.SSE && breadth.SZSE
    ? (breadthMedianFromFlow && breadthCountsFromFlow
      ? "沪深个股涨跌与中位数来自东财同日估值表 CHANGE_RATE（独立日行情）；逐股金额/净额来自新浪资金表；官方宽度缺失日使用，不含北交所。"
      : breadthMedianFromFlow
        ? "中位数与±3%来自东财同日估值表 CHANGE_RATE（独立日行情）；涨跌家数未用当日归档替代东财当日分布，不含北交所。"
        : breadthCountsFromFlow
          ? "涨跌家数来自东财同日估值表 CHANGE_RATE（独立日行情）；中位数与±3%来自收盘补充归档，不含北交所。"
          : "沪深可核验的个股涨跌统计，不含北交所。")
    : "所选日期缺少已核验的沪深个股涨跌分布。"};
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
    top_turnover_industry:rank("turnover_share_pct")[0] ?? null,note:items.length
      ? `沪深 A 股；至少 5 只可比股票，五日等权收益按日复合。${industriesFromFlow ? `行业等权来自同日东财估值表 CHANGE_RATE（独立日行情），成交份额用新浪逐股金额；成交份额为已分类行业合计，不是交易所官方成交额。${flow && flow.unknownCount ? `未分类 ${flow.unknownCount} 只不计入具名行业排名，但计入覆盖分母。` : ""}${useFlowWindow ? `5 日窗口 ${auditDays}/${windowDates.length} 个交易日同时具备沪深两所有效审计；不足则 5 日为—。` : ""}` : ""}`
      : "所选日期缺少可核验的沪深行业统计。"};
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

const TREND_INDEX_CODES = ["399317","000001.SH","399001.SZ","399106.SZ","899050.BJ"] as const;
const aboveMaValue = (close: number | null, ma: number | null) => close === null || ma === null ? null : close >= ma;
const yuanOrNull = (v: unknown) => { const n = num(v); return n === null ? null : n / 100; };
/** Long-horizon index facts from the SQLite archive only; no live endpoint and no future rows. */
export function indexTrends(d: LegacyData, days: string[], at: number) {
  const day = days[at];
  if (!day) return { rows: [], note: "所选日期没有可用的指数日线归档。" };
  return cached(`indexTrends:${d.paths.root}:${day}:${d.cacheKey()}`, () => indexTrendsCompute(d, days, at));
}
function indexTrendsCompute(d: LegacyData, days: string[], at: number) {
  const day = days[at]!;
  const from = days[Math.max(0, at - 260)] ?? "";
  const rows = TREND_INDEX_CODES.map(code => {
    const quotes = sqliteQuotes(d, code, from, day, false);
    const i = quotes.findIndex(q => q.date === day);
    const q = i >= 0 ? quotes[i] : undefined;
    const close = q?.close ?? null;
    const ret = (n: number) => i >= n ? change(close, quotes[i - n]?.close ?? null) : null;
    const ma = (n: number) => i >= n - 1 ? mean(quotes.slice(i - n + 1, i + 1).map(x => x.close)) : null;
    const year = day.slice(0, 4);
    const ytdBase = i > 0 ? quotes.slice(0, i).reverse().find(x => x.date < `${year}-01-01`)?.close ?? null : null;
    const highWindow = i >= 249 ? quotes.slice(i - 249, i + 1).map(x => x.close).filter((v): v is number => v !== null) : [];
    const high250 = highWindow.length === 250 ? Math.max(...highWindow) : null;
    const ma20 = ma(20), ma60 = ma(60), ma250 = ma(250);
    return { code, name: INDEX[code].name, close, change_pct: q?.prev_close != null ? change(close, q.prev_close) : null,
      r5: ret(5), r20: ret(20), r60: ret(60), r250: ret(250),
      ytd: change(close, ytdBase), off_high_pct: change(close, high250),
      ma20, ma60, ma250,
      above_ma20: aboveMaValue(close, ma20), above_ma60: aboveMaValue(close, ma60), above_ma250: aboveMaValue(close, ma250) };
  });
  const missing = rows.filter(r => r.close === null).map(r => r.name);
  const note = `历史指数中长期位置来自 SQLite 指数日线归档，覆盖 ${rows.length - missing.length}/${rows.length} 个指数。`
    + "沪深300、中证500、中证1000、创业板指、科创50 的逐日归档不在该库，历史态留空，不拿实时快照补。"
    + (missing.length ? ` 缺：${missing.join("、")}。` : "");
  return { rows, note };
}
interface HistoryIndustryFlow { industry: string; stock_count: number; total_net: number | null; large_net: number | null; amount: number | null; ew_day_pct: number | null }
interface HistoryTurnoverStock { symbol: string; name: string | null; amount: number; return_pct: number | null; industry: string | null }
const UNKNOWN_INDUSTRIES = new Set(["", "未分类", "未知", "其它", "其他"]);
const BSE_FIRST = "2021-11-15";
const BUCKET_KEYS = Array.from({length:23},(_,i)=>11-i);
const bucketLabel = (key:number) => key === 11 ? "涨停" : key === 10 ? "涨>9%" : key === 0 ? "平"
  : key > 0 ? `涨${key-1}~${key}%` : key === -10 ? "跌>9%" : key === -11 ? "跌停" : `跌${-key-1}~${-key}%`;
const bucketOf = (rate:number) => rate === 0 ? 0 : rate > 0 ? Math.min(10,Math.ceil(rate)) : -Math.min(10,Math.ceil(-rate));
function cachedHistoryFlows(d: LegacyData, day: string, market: keyof typeof SCOPE, turnover: number | null) {
  try {
    const has = d.all(`SELECT 1 FROM sqlite_schema WHERE name='vra_review_close' AND type='table'`).length > 0;
    const hasRev = d.all(`SELECT 1 FROM sqlite_schema WHERE name='review_fact_revision' AND type='table'`).length > 0;
    if (!has || !hasRev) return null;
    const row = d.all(`SELECT payload FROM vra_review_close WHERE trade_date=? AND kind='history_flow_day'`, [day], "历史资金日事实")[0];
    if (!row) return null;
    const revision = num(d.all(`SELECT version FROM review_fact_revision WHERE trade_date=?`, [day], "历史资金修订号")[0]?.version) ?? 0;
    const p = obj(JSON.parse(String(row.payload))) as Record<string, unknown>;
    if (num(p.schema) !== 1 || p.date !== day || num(p.revision) !== revision) return null;
    const m = obj(obj(p.markets)[market]);
    if (m.schema !== 1 || m.date !== day || m.market !== market) return null;
    const stocks = num(m.stocks), industries = num(m.industries), unclassified = num(m.unclassified);
    const amount = num(m.amount), classifiedAmount = num(m.classified_amount), unclassifiedAmount = num(m.unclassified_amount);
    const bucketCovered = num(m.bucket_covered), bucketUnknown = num(m.bucket_unknown), bucketSample = num(m.bucket_sample);
    if (stocks === null || industries === null || unclassified === null || bucketCovered === null
      || bucketUnknown === null || bucketSample === null) return null;
    const validScopes = Array.isArray(m.valid_scopes) ? m.valid_scopes.map(String) : [];
    const returnValid = m.return_valid === true;
    const rawBuckets = Array.isArray(m.buckets) ? m.buckets : [];
    const counts = new Map(rawBuckets.map(v => [num(obj(v).key), num(obj(v).count)] as const));
    if (BUCKET_KEYS.some(k => counts.get(k) === null || counts.get(k) === undefined)) return null;
    const bucketsOut = BUCKET_KEYS.map(key => ({ key, label: bucketLabel(key), count: counts.get(key)! }));
    const parseFlow = (v: unknown): HistoryIndustryFlow => {
      const x = obj(v); const industry = text(x.industry);
      const count = num(x.stock_count), total = num(x.total_net), large = num(x.large_net), amt = num(x.amount), ew = num(x.ew_day_pct);
      if (!industry || count === null) throw new Error("bad history industry");
      return { industry, stock_count: count, total_net: total, large_net: large, amount: amt, ew_day_pct: ew };
    };
    const parseTop = (v: unknown): HistoryTurnoverStock => {
      const x = obj(v); const symbol = text(x.symbol); const amt = num(x.amount);
      const industry = text(x.industry);
      if (!symbol || amt === null) throw new Error("bad history top");
      return { symbol, name: null, amount: amt, return_pct: num(x.return_pct), industry: industry ?? null };
    };
    const netInflow = Array.isArray(m.net_inflow) ? m.net_inflow.map(parseFlow) : [];
    const netOutflow = Array.isArray(m.net_outflow) ? m.net_outflow.map(parseFlow) : [];
    const rawTop = Array.isArray(m.turnover_top) ? m.turnover_top.map(parseTop) : [];
    const names = stockNames(d.paths.root, day);
    for (const t of rawTop) t.name = names.get(t.symbol) ?? null;
    const q = obj(m.quality);
    const traded = num(q.traded_count), diff = num(q.price_differences), sides = num(q.same_day_sides);
    const coverage = pct(amount, turnover), classifiedCoverage = pct(classifiedAmount, turnover);
    const note = `逐股金额/净额来源新浪资金表；涨跌幅来源东财同日估值表 CHANGE_RATE（独立日行情）。`
      + `共 ${stocks} 只；四档成交额合计 ${amount === null ? "—" : `${(amount/1e8).toFixed(2)} 亿`}，`
      + `逐股合计/所选口径成交额 ${coverage === null ? "—" : `${coverage.toFixed(2)}%`}${coverage !== null && coverage > 100 ? "（>100% 表示逐股合计高于交易所口径，差额原因未确定，不据此调整）" : ""}；具名行业金额/成交额 ${classifiedCoverage === null ? "—" : `${classifiedCoverage.toFixed(2)}%`}。`
      + (traded !== null ? ` 新浪资金表报价与东财收盘价核对 ${diff ?? "—"}/${traded} 只不同（只影响金额/价格对照，不改变涨跌幅来源）；` : " 该日没有逐股报价核对记录；")
      + (unclassified ? ` 未分类 ${unclassified} 只（金额 ${unclassifiedAmount === null ? "—" : `${(unclassifiedAmount/1e8).toFixed(2)} 亿`}）不计入具名行业排名，但个股成交额榜保留。` : "")
      + (returnValid ? "" : " 当日涨跌幅审计不完整，行业等权为—。")
      + "金额未独立核实，不是交易所官方成交额，也不与东财主力净额互相换算。";
    return { available: true, source: "stock_archive" as const, amount_source: "sina_moneyflow" as const,
      return_source: "eastmoney_change_rate" as const, stocks, industries, unclassified,
      unclassified_amount: unclassifiedAmount, amount, classified_amount: classifiedAmount, turnover,
      amount_coverage_pct: coverage, classified_coverage_pct: classifiedCoverage, valid_scopes: validScopes,
      buckets: bucketsOut, bucket_covered: bucketCovered, bucket_unknown: bucketUnknown, bucket_scope: market,
      bucket_sample: bucketSample, bucket_exclusive: false, limit_pool_scope: null, limit_pool_available: false,
      net_inflow: netInflow, net_outflow: netOutflow, turnover_top: rawTop, note };
  } catch { return null; }
}

export function historyFlows(d: LegacyData, day: string | null, market: keyof typeof SCOPE, turnover: number | null) {
  return cached(`historyFlows:${d.paths.root}:${day}:${market}:${String(turnover)}:${d.cacheKey()}`, () =>
    (day ? cachedHistoryFlows(d, day, market, turnover) : null) ?? historyFlowsCompute(d, day, market, turnover));
}
function historyFlowsCompute(d: LegacyData, day: string | null, market: keyof typeof SCOPE, turnover: number | null) {
  const empty = (note: string) => ({ available: false, source: "stock_archive" as const, amount_source: "sina_moneyflow" as const,
    return_source: "eastmoney_change_rate" as const, stocks: 0, industries: 0, unclassified: 0, unclassified_amount: null,
    amount: null, classified_amount: null, turnover, amount_coverage_pct: null, classified_coverage_pct: null,
    valid_scopes: [] as string[], buckets: BUCKET_KEYS.map(key=>({key,label:bucketLabel(key),count:0})),
    bucket_covered: 0, bucket_unknown: 0, bucket_scope: market, bucket_sample: 0, bucket_exclusive: false,
    limit_pool_scope: null as string | null, limit_pool_available: false,
    net_inflow: [] as HistoryIndustryFlow[], net_outflow: [] as HistoryIndustryFlow[],
    turnover_top: [] as HistoryTurnoverStock[], note });
  if (!day) return empty("所选日期没有逐股资金归档。");
  if (market === "BSE" && day < BSE_FIRST) return empty("北交所 2021-11-15 开市，所选日期早于开市，没有逐股资金归档。");
  const scope = market === "ALL" ? null : SCOPE[market];
  const where = `trade_date=?${scope ? " AND scope_id=?" : ""}`;
  const args = scope ? [day,scope] : [day];
  const rows = d.all(`SELECT scope_id,return_pct FROM stock_money_flow_daily WHERE ${where}`, args, "历史逐股资金");
  if (!rows.length) return empty("所选日期及市场没有逐股资金归档。");
  const quality = new Map(d.all(`SELECT scope_id,traded_count FROM sina_flow_quality WHERE trade_date=?`, [day], "逐股资金质量")
    .map(r => [String(r.scope_id), num(r.traded_count)]));
  const stats = new Map<string, { covered: number; total: number }>();
  const bucketCounts = new Map<number,number>(BUCKET_KEYS.map(k=>[k,0]));
  let bucketCovered = 0, bucketUnknown = 0;
  for (const r of rows) {
    const s = String(r.scope_id), v = stats.get(s) ?? { covered: 0, total: 0 };
    v.total++;
    const rate = num(r.return_pct);
    if (rate === null) { v.covered += 0; bucketUnknown++; }
    else { v.covered++; bucketCovered++; const b = bucketOf(rate); bucketCounts.set(b,(bucketCounts.get(b) ?? 0)+1); }
    stats.set(s,v);
  }
  const valid = new Set<string>();
  for (const [s, v] of stats) {
    const q = quality.get(s);
    if (q !== null && q !== undefined && q > 0 && v.covered <= q && v.covered * 1000 >= q * 995) valid.add(s);
  }
  const required = [...new Set(rows.map(r => String(r.scope_id)))];
  const returnValid = required.length > 0 && required.every(s => valid.has(s));
  const amountExpr = "(super_amount_minor+large_amount_minor+small_amount_minor+retail_amount_minor)";
  const aggregate = d.all(`SELECT industry,count(*) counted,
      sum(net_minor) total_net,sum(net_minor IS NULL) total_missing,
      sum(super_net_minor+large_net_minor) large_net,sum(super_net_minor IS NULL OR large_net_minor IS NULL) large_missing,
      sum(${amountExpr}) amount,sum(${amountExpr} IS NULL) amount_missing,
      avg(return_pct) ew_day_pct
    FROM stock_money_flow_daily WHERE ${where}
    GROUP BY industry`, args, "历史行业资金");
  const unknown = d.all(`SELECT count(*) counted,sum(${amountExpr}) amount,sum(${amountExpr} IS NULL) missing
    FROM stock_money_flow_daily WHERE ${where} AND (industry IS NULL OR trim(industry)='' OR industry IN ('未分类','未知','其它','其他'))`, args, "历史未分类资金")[0];
  const hasMissing = (v: unknown) => (num(v) ?? 0) > 0;
  const groups: HistoryIndustryFlow[] = aggregate.flatMap(r => {
    const industry = text(r.industry)?.trim() ?? "";
    if (!industry || UNKNOWN_INDUSTRIES.has(industry)) return [];
    const total = num(r.total_net), large = num(r.large_net);
    const amount = num(r.amount) === null ? null : num(r.amount)! / 100;
    return [{ industry, stock_count: num(r.counted) ?? 0,
      total_net: total === null || hasMissing(r.total_missing) ? null : total / 100,
      large_net: large === null || hasMissing(r.large_missing) ? null : large / 100,
      amount: amount === null || hasMissing(r.amount_missing) ? null : amount,
      ew_day_pct: returnValid && num(r.ew_day_pct) !== null ? num(r.ew_day_pct)! : null }];
  });
  const unclassified = num(unknown?.counted) ?? 0;
  const unclassifiedAmount = num(unknown?.amount) === null ? null : num(unknown!.amount)! / 100;
  // Keep the independent unknown group out of the named-industry strict sum:
  // one unknown row with no amount used to turn every named-industry sum into
  // null. The unknown amount is added exactly once to the total, and a missing
  // amount in a named group still makes the named sum unknown.
  const namedAggregate = aggregate.filter(r => {
    const industry = text(r.industry)?.trim() ?? "";
    return Boolean(industry) && !UNKNOWN_INDUSTRIES.has(industry);
  });
  const namedParts = namedAggregate.map(r =>
    num(r.amount) === null || hasMissing(r.amount_missing) ? null : num(r.amount)! / 100);
  const classifiedAmount = namedParts.length ? sum(namedParts) : 0;
  const namedAmount = sum(namedParts);
  const amount = unclassified
    ? (unclassifiedAmount === null || namedAmount === null ? null : namedAmount + unclassifiedAmount)
    : (namedParts.length ? namedAmount : 0);
  const net_inflow = groups.filter(x => x.total_net !== null && x.total_net > 0)
    .sort((a,b)=>(b.total_net!-a.total_net!) || a.industry.localeCompare(b.industry)).slice(0,5);
  const net_outflow = groups.filter(x => x.total_net !== null && x.total_net < 0)
    .sort((a,b)=>(a.total_net!-b.total_net!) || a.industry.localeCompare(b.industry)).slice(0,5);
  const topRows = d.all(`SELECT symbol,scope_id,industry,${amountExpr} amount,return_pct
    FROM stock_money_flow_daily WHERE ${where}
    ORDER BY amount DESC,symbol LIMIT 20`, args, "历史成交额前20");
  const names = stockNames(d.paths.root, day);
  const turnover_top: HistoryTurnoverStock[] = topRows.flatMap(r => {
    const a = num(r.amount); if (a === null) return [];
    const rawIndustry = text(r.industry)?.trim() ?? "";
    return [{ symbol: String(r.symbol), name: names.get(String(r.symbol)) ?? null, amount: a / 100,
      return_pct: valid.has(String(r.scope_id)) ? num(r.return_pct) : null,
      industry: !rawIndustry || UNKNOWN_INDUSTRIES.has(rawIndustry) ? null : rawIndustry }];
  });
  const qualityRow = d.all(`SELECT traded_count,price_differences,same_day_sides FROM sina_flow_quality WHERE trade_date=? AND scope_id=?`,
    [day,scope ?? SCOPE.ALL], "逐股资金质量")[0];
  const q = qualityRow ? { traded: num(qualityRow.traded_count), diff: num(qualityRow.price_differences), sides: num(qualityRow.same_day_sides) } : null;
  const coverage = pct(amount, turnover), classifiedCoverage = pct(classifiedAmount, turnover);
  const note = `逐股金额/净额来源新浪资金表；涨跌幅来源东财同日估值表 CHANGE_RATE（独立日行情）。`
    + `共 ${rows.length} 只；四档成交额合计 ${amount === null ? "—" : `${(amount/1e8).toFixed(2)} 亿`}，`
    + `逐股合计/所选口径成交额 ${coverage === null ? "—" : `${coverage.toFixed(2)}%`}${coverage !== null && coverage > 100 ? "（>100% 表示逐股合计高于交易所口径，差额原因未确定，不据此调整）" : ""}；具名行业金额/成交额 ${classifiedCoverage === null ? "—" : `${classifiedCoverage.toFixed(2)}%`}。`
    + (q && q.traded !== null ? ` 新浪资金表报价与东财收盘价核对 ${q.diff ?? "—"}/${q.traded} 只不同（只影响金额/价格对照，不改变涨跌幅来源）；` : " 该日没有逐股报价核对记录；")
    + (unclassified ? ` 未分类 ${unclassified} 只（金额 ${unclassifiedAmount === null ? "—" : `${(unclassifiedAmount/1e8).toFixed(2)} 亿`}）不计入具名行业排名，但个股成交额榜保留。` : "")
    + (returnValid ? "" : " 当日涨跌幅审计不完整，行业等权为—。")
    + "金额未独立核实，不是交易所官方成交额，也不与东财主力净额互相换算。";
  return { available: true, source: "stock_archive" as const, amount_source: "sina_moneyflow" as const,
    return_source: "eastmoney_change_rate" as const, stocks: rows.length, industries: groups.length, unclassified,
    unclassified_amount: unclassifiedAmount, amount, classified_amount: classifiedAmount, turnover,
    amount_coverage_pct: coverage, classified_coverage_pct: classifiedCoverage, valid_scopes: [...valid],
    buckets: BUCKET_KEYS.map(key=>({key,label:bucketLabel(key),count:bucketCounts.get(key) ?? 0})),
    bucket_covered: bucketCovered, bucket_unknown: bucketUnknown, bucket_scope: market, bucket_sample: rows.length,
    bucket_exclusive: false, limit_pool_scope: null as string | null, limit_pool_available: false,
    net_inflow, net_outflow, turnover_top, note };
}

export function applyPoolBuckets<T extends {
  available: boolean; stocks: number; buckets: {key:number;label:string;count:number}[];
  bucket_covered: number; bucket_unknown: number; bucket_scope: string; bucket_sample: number;
  bucket_exclusive: boolean; limit_pool_scope: string | null; limit_pool_available: boolean; note: string;
}>(flows: T, facts: {available: boolean; date: string | null; limit_up: number | null; limit_down: number | null} | null,
  market: string, day: string | null): T {
  if (!flows.available) return flows;
  const same = Boolean(facts?.available && facts.date === day);
  const allMarket = market === "ALL" && same && facts?.limit_up != null && facts?.limit_down != null;
  // Do not pretend the 21 return buckets and the independent limit-up/down
  // pools are one mutually exclusive 23-bucket partition. There is no
  // symbol-level pool intersection in this archive, so subtracting counts
  // could subtract a stock outside the >9% bucket or a low-change limit-up.
  const note = flows.note
    + (allMarket
      ? ` 21 档涨跌幅与独立涨停/跌停池（${facts!.limit_up}/${facts!.limit_down}）分别展示；没有个券交集证据，不宣称 23 档互斥、不从 >9% 档扣减。`
      : market === "ALL"
        ? " 仅展示 21 档涨跌幅；同日全国涨停/跌停池未取得，11/-11 留空。"
        : ` 仅展示本所 ${flows.bucket_sample} 只的 21 档涨跌幅；分所涨停/跌停池未归档，全国池不混入。`);
  return {...flows, bucket_exclusive: false, bucket_scope: allMarket ? "ALL" : flows.bucket_scope,
    limit_pool_scope: allMarket ? "ALL_A" : null, limit_pool_available: allMarket, note};
}

function marginHistory(d: LegacyData, day: string | null) {
  if (!day) return { date: null, scopes: 0, buy: null, repay: null, net: null, note: "所选日期没有融资归档。" };
  const rows = d.all("SELECT scope_id,buy_minor,repay_minor,net_minor FROM margin_flow_daily WHERE trade_date=?", [day], "融资披露");
  if (!rows.length) return { date: day, scopes: 0, buy: null, repay: null, net: null, note: "所选交易日没有融资披露。" };
  const sumOf = (field: string) => sum(rows.map(r => { const n = num(r[field]); return n === null ? null : n / 100; }));
  const net = sumOf("net_minor"), buy = sumOf("buy_minor"), repay = sumOf("repay_minor");
  return { date: day, scopes: rows.length, buy, repay, net,
    note: `融资为 T 日披露，覆盖 ${rows.length}/3 个交易所；只恢复当日净买入，不推算余额。` };
}

export function shortlineHistory(d: LegacyData, day: string | null) {
  if (!day) return { available: false as const, date: null, limit_up: null, limit_down: null, broken: null,
    broken_rate: null, highest_board: null, boards: [] as {board:number;count:number}[], promotion_base: null,
    promotion_promoted: null, promotion_rate: null, money_effect_sample: null, money_effect_avg_ret: null, money_effect_median_ret: null,
    deep_loss5: null, dragon_rows: null, dragon_stocks: null, dragon_detail_pointer: null, dragon_detail_available: false, fetched_at: null, note: "所选日期没有短线压缩事实。" };
  const row = closeSupplements(d,day,day,"shortline_facts")[0];
  if (!row) return { available: false as const, date: day, limit_up: null, limit_down: null, broken: null,
    broken_rate: null, highest_board: null, boards: [] as {board:number;count:number}[], promotion_base: null,
    promotion_promoted: null, promotion_rate: null, money_effect_sample: null, money_effect_avg_ret: null, money_effect_median_ret: null,
    deep_loss5: null, dragon_rows: null, dragon_stocks: null, dragon_detail_pointer: null, dragon_detail_available: false, fetched_at: null,
    note: "该日没有按日压缩的涨停池/龙虎榜事实；21 档可算部分与独立池见上方涨跌幅分档。" };
  const p=row.payload, b=obj(p.boards);
  return { available: true as const, date: day, limit_up: num(p.limit_up), limit_down: num(p.limit_down),
    broken: num(p.broken), broken_rate: num(p.broken_rate), highest_board: num(p.highest_board),
    boards: Object.entries(b).map(([board,count])=>({ board:Number(board), count:num(count) ?? 0 })).filter(x=>x.board>0).sort((a,b)=>a.board-b.board),
    promotion_base: num(p.promotion_base), promotion_promoted: num(p.promotion_promoted), promotion_rate: num(p.promotion_rate),
    money_effect_sample: num(p.money_effect_sample), money_effect_avg_ret: num(p.money_effect_avg_ret), money_effect_median_ret: num(p.money_effect_median_ret),
    deep_loss5: num(p.deep_loss5), dragon_rows: num(p.dragon_rows), dragon_stocks: num(p.dragon_stocks),
    dragon_detail_pointer: text(p.dragon_detail_pointer) ?? null, dragon_detail_available: Boolean(p.dragon_detail_available),
    fetched_at: text(p.fetched_at) ?? null,
    note: "来自本机同日收盘/盘后快照压缩事实；只保留计数、连板分布与龙虎榜条数，不重新抓取，不保存全量池。历史态可用；它不是当前实时榜。" };
}

export async function dailyReview(ctx: ServiceContext,q: Record<string,string>,signal?:AbortSignal) {
  signal?.throwIfAborted();
  const requested=dayParam(q.date), market=marketParam(q.market), d=new LegacyData(ctx);
  try {
    const {day,days,at,nav}=d.session(requested);
    if (requested && requested > chinaDay()) throw new ServiceError("bad_request", "不能查看未来日期的每日复盘");
    if (requested && !day) throw new ServiceError("bad_request", `所选日期早于归档起点 ${days[0] ?? "（无可用交易日）"}`);
    const from=days[Math.max(0,at-20)] ?? "", to=day ?? "";
    let archiveCache: Map<string, FlowArchiveDay> | null = null;
    const archive = () => archiveCache ??= flowArchive(d,days[Math.max(0,at-5)] ?? "",to);
    const f=fundamentals(d,from,to), scopes=(dt:string)=>marketScopes(dt,market);
    const prior=days[at-1];
    const turnover=f.measure(to,scopes(to),"turnover"), previous=prior ? f.measure(prior,scopes(prior),"turnover") : null;
    const ma=at>=20 ? mean(days.slice(at-20,at).map(dt=>f.measure(dt,scopes(dt),"turnover"))) : null;
    const total_cap=f.measure(to,scopes(to),"total_cap"), float_cap=f.measure(to,scopes(to),"float_cap");
    const allTurnover=f.measure(to,marketScopes(to,"ALL"),"turnover");
    const flow=marketFlows(d,to,to).get(key(to,SCOPE[market]));
    const large=largeNet(flow), total=totalNet(flow);
    if (day && turnover === null) {
      d.gap(market === "BSE" && day < BSE_FIRST
        ? "北交所 2021-11-15 开市，所选日期早于开市，BSE 无成交额。"
        : "所选交易日缺少该口径的完整成交额");
    }
    if (day && at < 20) d.gap("所选日期前不足20个交易日，20日均额不可用。");
    if (day && at < 5) d.gap("所选日期前不足5个交易日，5日风格/行业窗口不可用。");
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
    const marketRows=MARKETS.filter(m=>m!=="ALL");
    const needFlowBreadth=Boolean(day && day < chinaDay() && marketRows.some(m=>num(f.breadth(to,SCOPE[m])?.up_count)===null));
    const flowBreadth=needFlowBreadth ? archive().get(day!)?.breadth : undefined;
    const market_compare=marketRows.map(m=>{
      const b=f.breadth(to,SCOPE[m]), fb=flowBreadth?.get(SCOPE[m]);
      const t=f.measure(to,[SCOPE[m]],"turnover"), p=prior ? f.measure(prior,[SCOPE[m]],"turnover") : null;
      const up=num(b?.up_count) ?? fb?.up ?? null, down=num(b?.down_count) ?? fb?.down ?? null, flat=num(b?.flat_count) ?? fb?.flat ?? null;
      const comparable=num(b?.comparable_count) ?? (up!==null && down!==null && flat!==null ? up+down+flat : null);
      return { market:m,label:LABEL[m],up_ratio_pct:pct(up,comparable),rep_index_code:REVIEW_REP[m],rep_index_name:INDEX[REVIEW_REP[m]].name,rep_index_pct:indices.find(r=>r.code===REVIEW_REP[m])?.change_pct ?? null,
        turnover:t,turnover_chg:diff(t,p),turnover_chg_pct:change(t,p),turnover_share_pct:pct(t,allTurnover),listed_count:num(b?.listed_count),comparable_count:comparable,up_count:up,down_count:down,flat_count:flat };
    });
    const {stock_dist,style_compare,industry_perf,spread1,spread5}=await structure(d,days,at,signal,archive);
    const latestDay=days.at(-1) ?? null;
    const isHistoricalDay=Boolean(day && latestDay && day < latestDay);
    const stat=stock_dist.rows.find(r=>r.scope===(market === "ALL" ? "HS_ALL" : market));
    const shortline = isHistoricalDay && market === "ALL" ? shortlineHistory(d,day) : { available: false as const, date: day, limit_up: null, limit_down: null, broken: null, broken_rate: null, highest_board: null, boards: [] as {board:number;count:number}[], promotion_base: null, promotion_promoted: null, promotion_rate: null, money_effect_sample: null, money_effect_avg_ret: null, money_effect_median_ret: null, deep_loss5: null, dragon_rows: null, dragon_stocks: null, dragon_detail_pointer: null, dragon_detail_available: false, fetched_at: null, note: isHistoricalDay ? "分所涨停/跌停池未归档；全国压缩事实不混入所选交易所。" : "最新交易日使用实时涨停池/龙虎榜；历史态读按日压缩事实。" };
    const rawFlows = isHistoricalDay ? historyFlows(d,day,market,turnover) : { available: false as const, source: "stock_archive" as const, amount_source: "sina_moneyflow" as const, return_source: "eastmoney_change_rate" as const, stocks: 0, industries: 0, unclassified: 0, unclassified_amount: null, amount: null, classified_amount: null, turnover, amount_coverage_pct: null, classified_coverage_pct: null, valid_scopes: [], buckets: BUCKET_KEYS.map(key=>({key,label:bucketLabel(key),count:0})), bucket_covered: 0, bucket_unknown: 0, bucket_scope: market, bucket_sample: 0, bucket_exclusive: false, limit_pool_scope: null as string | null, limit_pool_available: false as const, net_inflow: [], net_outflow: [], turnover_top: [], note: "最新交易日使用实时资金面板；收盘归档在次一交易日以历史态读取。" };
    const flows = applyPoolBuckets(rawFlows, shortline, market, day);
    const rows=day ? connectData(d,day,day)(day) : [];
    const events=eventsFor(d,day,market === "ALL" ? "SSE" : market);
    return {meta:d.meta(requested,day,days),flow_quality,market,calendar_nav:nav,kpi:{flow_note,turnover,turnover_chg:diff(turnover,previous),turnover_chg_pct:change(turnover,previous),turnover_ma20:ma,turnover_ma20_ratio:div(turnover,ma),
      total_cap,float_cap,turnover_rate_pct:pct(turnover,float_cap),large_net:large,large_net_ratio_pct:pct(large,turnover),total_net:total,total_net_ratio_pct:pct(total,turnover),
      median_pct:stat?.median_pct ?? null,above3_pct:stat?.above3_pct ?? null,below3_pct:stat?.below3_pct ?? null,style_spread_1d_pp:spread1,style_spread_5d_pp:spread5},indices,market_compare,stock_dist,style_compare,industry_perf,
      trend_indices:isHistoricalDay ? indexTrends(d,days,at) : { rows: [], note: "最新交易日使用页面实时趋势表；历史态从 SQLite 指数日线归档读取。" },
      margin_history:marginHistory(d,day),
      history_flows:flows,
      shortline_history:shortline,
      connect:{rows,note:day && day>="2024-08-19" ? "北向买卖额与净额按新规不披露；南向金额为港元。" : null},events,
      facts_status: readCloseFactsStatus(ctx)};
  } finally { d.close(); }
}

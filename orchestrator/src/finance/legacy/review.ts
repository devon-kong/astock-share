import path from "node:path";
import { LegacyData, cached, change, chinaDay, dayParam, diff, div, mean, num, obj, pct, pitRows, readJson, sum, text, validDay } from "./db.ts";
import { INDEX, INDEX_CODES, LABEL, MARKETS, REVIEW_REP, SCOPE, closeSupplements, connectData, flowArchive, fundamentals, key, largeNet, marketFlows, marketParam, marketScopes, returnPct, safeUrl, sqliteQuotes, totalNet, type FlowArchiveDay, type Quote } from "./market.ts";
import { stockNames } from "./stock_names.ts";
import { calendarPreview } from "./calendar.ts";
import { flowQuality, flowQualityNote, flowRetryPending } from "./flow_quality.ts";
import { ServiceError, type ServiceContext } from "../../service.ts";
import { readCloseFactsStatus } from "../review_snapshot.ts";

const historicalReturnSource = (day?: string | null) => day && day < "2025-01-01"
  ? "verified_daily_bars" as const : "eastmoney_change_rate" as const;
const dayLabel = { SSE:LABEL.SSE,SZSE:LABEL.SZSE,HS_ALL:"沪深合计" };
type Sector = [string,number,number,number];
async function structure(d: LegacyData, days: string[], at: number, signal: AbortSignal | undefined, archive: () => Map<string, FlowArchiveDay>, refs: ReturnType<typeof fundamentals>, national: Quote[]) {
  const day=days[at];
  const dates=day ? days.slice(Math.max(0,at-5),at+1) : [];
  let raw: ReturnType<typeof obj> = {};
  if (day) try { raw=obj(readJson(path.join(d.paths.structure,`${day}.json`))); } catch { /* try PIT */ }
  const windows=obj(raw.windows);
  const repaired = new Map<string, ReturnType<typeof obj>>();
  for (const date of dates) {
    if (windows[date]) continue;
    try {
      const value=obj(readJson(path.join(d.paths.root,"data/raw/historical-structure",`${date}.json`)));
      const b=obj(value.breadth);
      if (value.trade_date !== date || num(b.combinedMedian) === null || !Array.isArray(value.sectors)) continue;
      if (!["SSE","SZSE"].every(scope => {
        const actual=refs.breadth(date,`${scope}_A`), verified=obj(b[scope]);
        const covered=num(verified.covered), above=num(verified.above3), below=num(verified.below3);
        return covered !== null && covered>0 && covered === num(actual?.comparable_count) &&
          above !== null && above>=0 && below !== null && below>=0 && above+below<=covered &&
          num(verified.median) !== null &&
          ["up","down","flat","listed"].every(field => num(verified[field]) !== null &&
            num(verified[field]) === num(actual?.[`${field}_count`]));
      })) continue;
      repaired.set(date,value);
    } catch { /* use the established PIT reader */ }
  }
  const archivedBreadth=obj(obj(windows[day ?? ""] ?? repaired.get(day ?? "")).breadth);
  const hasVerifiedBreadth=Boolean(archivedBreadth.SSE && archivedBreadth.SZSE);
  const closeBreadth = day && !hasVerifiedBreadth
    ? closeSupplements(d,day,day,"breadth")[0]?.payload : undefined;
  const breadth = closeBreadth ?? archivedBreadth;
  let flowDay: FlowArchiveDay | undefined, flowLoaded = false;
  const getFlowDay = () => { if (!flowLoaded) { flowDay = day ? archive().get(day) : undefined; flowLoaded = true; } return flowDay; };
  const sectors=new Map<string,Sector[]>();
  for (const date of dates) {
    const s=obj(windows[date] ?? repaired.get(date)).sectors;
    if (Array.isArray(s)) sectors.set(date,s.filter((r):r is Sector=>Array.isArray(r) && typeof r[0] === "string" && r.slice(1,4).length === 3 && r.slice(1,4).every(x=>num(x)!==null)));
  }
  if (day && (!breadth.SSE || !breadth.SZSE || repaired.has(day) && dates.some(date=>!sectors.has(date)))) {
    const data=await pitRows(d,"structure",dates[0]!,day,"",signal);
    const good=new Set<string>();
    for (const [kind,date,scope,covered,median,above3,below3,up,down,flat,amount] of data) if (kind === "breadth" && typeof date === "string") {
      if (scope !== "SSE" && scope !== "SZSE") continue;
      const r=refs.breadth(date,SCOPE[scope]), listed=num(r?.listed_count), turnover=refs.measure(date,[SCOPE[scope]],"turnover");
      const matched=r?.up_count === up && r?.down_count === down && r?.flat_count === flat;
      const cov=div(num(covered),listed), amt=div(num(amount),turnover);
      if (!matched && !(r?.up_count == null && cov !== null && cov>=.99 && cov<=1.01 && amt !== null && amt>=.995 && amt<=1.005)) continue;
      good.add(key(date,scope));
      if (date === day && !hasVerifiedBreadth) breadth[scope]={covered,median,above3,below3};
    }
    const both=(v: unknown)=>good.has(key(v,"SSE")) && good.has(key(v,"SZSE"));
    for (const [kind,date,scope,count,ret,amount] of data) if (both(date) && typeof date === "string") {
      if (kind === "breadth" && scope === "HS_ALL" && date === day && !hasVerifiedBreadth) breadth.combinedMedian=ret;
      if (kind === "industry" && !windows[date] && !repaired.has(date) && typeof scope === "string" && typeof count === "number" && num(ret)!==null && num(amount)!==null) {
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
  const auditedIndustries = (date: string): Sector[] => {
    const fd = archive().get(date);
    if (!fd?.validScopes.includes("SSE_A") || !fd.validScopes.includes("SZSE_A")) return [];
    const rows = fd.industries.flatMap((x): Sector[] =>
      x.amount === null || x.ew_day_pct === null ? [] : [[x.industry, x.stock_count, x.ew_day_pct, x.amount]]);
    if (fd.unknownCount > 0) rows.push(["", fd.unknownCount, 0, fd.unknownAmount ?? 0]);
    return rows;
  };
  if (useFlowWindow) {
    for (const date of dates) {
      const rows = auditedIndustries(date);
      if (!rows.length) { sectors.delete(date); continue; }
      sectors.set(date, rows); industriesFromFlow = true;
    }
  }
  if ((breadthCountsFromFlow || breadthMedianFromFlow || industriesFromFlow) && (breadth.SSE && breadth.SZSE)) {
    for (let i = d.gaps.length - 1; i >= 0; i--) {
      if (d.gaps[i] === "本地 PIT DuckDB 查询失败或超时" || d.gaps[i].startsWith("本地 PIT 结构库仅覆盖至")) d.gaps.splice(i,1);
    }
    d.gap("本地 PIT 结构库未覆盖该日，缺失的宽度/行业已用经对账的同日涨跌幅与新浪金额归档补齐。");
  }
  const windowDates = dates.slice(-5);
  const auditDays = useFlowWindow ? windowDates.filter(dt => {
    const fd = archive().get(dt);
    return Boolean(fd && fd.validScopes.includes("SSE_A") && fd.validScopes.includes("SZSE_A"));
  }).length : 0;
  const sse=obj(breadth.SSE), szse=obj(breadth.SZSE);
  const stock_dist={source: breadthMedianFromFlow ? "stock_archive" as const : (breadth.SSE && breadth.SZSE ? "official" as const : null),
    counts_source: breadthCountsFromFlow ? "stock_archive" as const : (breadth.SSE && breadth.SZSE && num(obj(breadth.SSE).up) !== null ? "official" as const : null),
    return_source: (breadthMedianFromFlow || breadthCountsFromFlow) ? historicalReturnSource(day) : null,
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
      ? "沪深个股涨跌与中位数来自经对账的同日独立行情（交易所逐股日报、历史日线或东财 CHANGE_RATE）；逐股金额/净额来自新浪资金表；官方宽度缺失日使用，不含北交所。"
      : breadthMedianFromFlow
        ? "中位数与±3%来自经对账的同日独立行情（交易所逐股日报、历史日线或东财 CHANGE_RATE）；涨跌家数未用当日归档替代东财当日分布，不含北交所。"
        : breadthCountsFromFlow
          ? "涨跌家数来自经对账的同日独立行情（交易所逐股日报、历史日线或东财 CHANGE_RATE）；中位数与±3%来自收盘补充归档，不含北交所。"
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
  // A complete daily report can still lack earlier sessions. Calculate the entire
  // five-day return from one audited universe, keeping the primary day and shares.
  let cumulativeGroups = groups.slice(-5);
  let cumulativeFromFlow = false;
  if (!useFlowWindow && flowBoth && windowDates.length === 5 && cumulativeGroups.some(g => !g.size)) {
    const fallback = windowDates.map(date => eligible(auditedIndustries(date)));
    if (fallback.every(g => g.size > 0)) {
      cumulativeGroups = fallback;
      cumulativeFromFlow = true;
    }
  }
  const current=groups.at(-1) ?? eligible(), prior=groups.at(-2);
  // The request already read the same authoritative closes over its 21-day
  // index window. Do not repeat the overlapping 6-session query or calendar.
  const base=dates.length===6 ? change(national.find(r=>r.date===day)?.close ?? null,national.find(r=>r.date===dates[0])?.close ?? null) : null;
  const items=[...current].map(([industry,r])=>{
    const returns=cumulativeGroups.map(g=>g.get(industry)?.ret ?? null);
    const cum=returns.length===5 && returns.every(v=>v!==null) ? 100*(returns.reduce<number>((s,v)=>s*(1+v!/100),1)-1) : null;
    return {industry,stock_count:r.count,ew_day_pct:r.ret,ew_5d_pct:cum,excess_5d_pct:diff(cum,base),turnover_share_pct:r.share,turnover_share_chg_pp:diff(r.share,prior?.get(industry)?.share ?? null)};
  });
  const rank=(field:"ew_day_pct"|"ew_5d_pct"|"turnover_share_pct",asc=false)=>items.filter(r=>r[field]!==null).sort((a,b)=>(asc?1:-1)*(a[field]!-b[field]!) || a.industry.localeCompare(b.industry));
  const industry_perf={day_top:rank("ew_day_pct").slice(0,5),day_bottom:rank("ew_day_pct",true).slice(0,5),cum5_top:rank("ew_5d_pct").slice(0,5),cum5_bottom:rank("ew_5d_pct",true).slice(0,5),
    top_turnover_industry:rank("turnover_share_pct")[0] ?? null,note:items.length
      ? `沪深 A 股；至少 5 只可比股票，五日等权收益按日复合。${cumulativeFromFlow ? "五日收益全部使用连续五个交易日已核验的沪深逐股归档，单日收益和成交份额沿用当日行业统计。" : ""}${industriesFromFlow ? `行业等权来自经对账的同日独立行情，成交份额用新浪逐股金额；成交份额为已分类行业合计，不是交易所官方成交额。${flow && flow.unknownCount ? `未分类 ${flow.unknownCount} 只不计入具名行业排名，但计入覆盖分母。` : ""}${useFlowWindow ? `5 日窗口 ${auditDays}/${windowDates.length} 个交易日同时具备沪深两所有效审计；不足则 5 日为—。` : ""}` : ""}`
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
    + "本表固定展示 SQLite 的 5 个市场指数；沪深300、中证500、中证1000、创业板指、科创50 的历史均线未归档于此表，风格模块按其独立同日来源返回。"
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
function historyScopeGap(day:string, market:keyof typeof SCOPE, valid:string[]) {
  const missing=marketScopes(day,market).filter(scope=>!valid.includes(scope));
  return missing.length ? ` ${missing.join("、")} 涨跌幅审计缺失或未通过；资金榜仅在实际逐股归档样本内排序。` : "";
}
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
    const names = stockNames(d.paths.root, day, d);
    for (const t of rawTop) t.name = names.get(t.symbol) ?? null;
    const q = obj(m.quality);
    const traded = num(q.traded_count), diff = num(q.price_differences), sides = num(q.same_day_sides);
    const coverage = pct(amount, turnover), classifiedCoverage = pct(classifiedAmount, turnover);
    const note = `逐股金额/净额来源新浪资金表；涨跌幅来源经对账的同日独立行情（交易所逐股日报、历史日线或东财 CHANGE_RATE）。`
      + `共 ${stocks} 只；四档成交额合计 ${amount === null ? "—" : `${(amount/1e8).toFixed(2)} 亿`}，`
      + `逐股合计/所选口径成交额 ${coverage === null ? "—" : `${coverage.toFixed(2)}%`}${coverage !== null && coverage > 100 ? "（>100% 表示逐股合计高于交易所口径，差额原因未确定，不据此调整）" : ""}；具名行业金额/成交额 ${classifiedCoverage === null ? "—" : `${classifiedCoverage.toFixed(2)}%`}。`
      + (traded !== null ? ` 新浪资金表报价与独立收盘价核对 ${diff ?? "—"}/${traded} 只不同（只影响金额/价格对照，不改变涨跌幅来源）；` : " 该日没有逐股报价核对记录；")
      + (unclassified ? ` 未分类 ${unclassified} 只（金额 ${unclassifiedAmount === null ? "—" : `${(unclassifiedAmount/1e8).toFixed(2)} 亿`}）不计入具名行业排名，但个股成交额榜保留。` : "")
      + (returnValid ? "" : " 当日涨跌幅审计不完整，行业等权为—。")
      + historyScopeGap(day,market,validScopes)
      + "金额未独立核实，不是交易所官方成交额，也不与东财主力净额互相换算。";
    return { available: true, source: "stock_archive" as const, amount_source: "sina_moneyflow" as const,
      return_source: historicalReturnSource(day), stocks, industries, unclassified,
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
    return_source: historicalReturnSource(day), stocks: 0, industries: 0, unclassified: 0, unclassified_amount: null,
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
  const note = `逐股金额/净额来源新浪资金表；涨跌幅来源经对账的同日独立行情（交易所逐股日报、历史日线或东财 CHANGE_RATE）。`
    + `共 ${rows.length} 只；四档成交额合计 ${amount === null ? "—" : `${(amount/1e8).toFixed(2)} 亿`}，`
    + `逐股合计/所选口径成交额 ${coverage === null ? "—" : `${coverage.toFixed(2)}%`}${coverage !== null && coverage > 100 ? "（>100% 表示逐股合计高于交易所口径，差额原因未确定，不据此调整）" : ""}；具名行业金额/成交额 ${classifiedCoverage === null ? "—" : `${classifiedCoverage.toFixed(2)}%`}。`
    + (q && q.traded !== null ? ` 新浪资金表报价与独立收盘价核对 ${q.diff ?? "—"}/${q.traded} 只不同（只影响金额/价格对照，不改变涨跌幅来源）；` : " 该日没有逐股报价核对记录；")
    + (unclassified ? ` 未分类 ${unclassified} 只（金额 ${unclassifiedAmount === null ? "—" : `${(unclassifiedAmount/1e8).toFixed(2)} 亿`}）不计入具名行业排名，但个股成交额榜保留。` : "")
    + (returnValid ? "" : " 当日涨跌幅审计不完整，行业等权为—。")
    + historyScopeGap(day,market,[...valid])
    + "金额未独立核实，不是交易所官方成交额，也不与东财主力净额互相换算。";
  return { available: true, source: "stock_archive" as const, amount_source: "sina_moneyflow" as const,
    return_source: historicalReturnSource(day), stocks: rows.length, industries: groups.length, unclassified,
    unclassified_amount: unclassifiedAmount, amount, classified_amount: classifiedAmount, turnover,
    amount_coverage_pct: coverage, classified_coverage_pct: classifiedCoverage, valid_scopes: [...valid],
    buckets: BUCKET_KEYS.map(key=>({key,label:bucketLabel(key),count:bucketCounts.get(key) ?? 0})),
    bucket_covered: bucketCovered, bucket_unknown: bucketUnknown, bucket_scope: market, bucket_sample: rows.length,
    bucket_exclusive: false, limit_pool_scope: null as string | null, limit_pool_available: false,
    net_inflow, net_outflow, turnover_top, note };
}

export function applyPoolBuckets<T extends {
  available: boolean; stocks: number; buckets: {key:number;label:string;count:number|null}[];
  bucket_covered: number; bucket_unknown: number; bucket_scope: string; bucket_sample: number;
  bucket_exclusive: boolean; limit_pool_scope: string | null; limit_pool_available: boolean; note: string;
}>(flows: T, facts: {available: boolean; date: string | null; limit_up: number | null; limit_down: number | null} | null,
  market: string, day: string | null): T {
  const same = Boolean(facts?.available && facts.date === day);
  const partialPool = market === "ALL" && same && (facts?.limit_up != null || facts?.limit_down != null);
  const allMarket = partialPool && facts?.limit_up != null && facts?.limit_down != null;
  if (!flows.available) return partialPool ? {...flows, limit_pool_scope:"ALL_A",limit_pool_available:allMarket,
    note: `${flows.note} 同日全国涨停/跌停池（${facts?.limit_up ?? "—"}/${facts?.limit_down ?? "—"}）独立于逐股资金，缺字段留空。`} : flows;
  // Do not pretend the 21 return buckets and the independent limit-up/down
  // pools are one mutually exclusive 23-bucket partition. There is no
  // symbol-level pool intersection in this archive, so subtracting counts
  // could subtract a stock outside the >9% bucket or a low-change limit-up.
  const note = flows.note
    + (allMarket
      ? ` 21 档涨跌幅与独立涨停/跌停池（${facts!.limit_up}/${facts!.limit_down}）分别展示；没有个券交集证据，不宣称 23 档互斥、不从 >9% 档扣减。`
      : market === "ALL"
        ? ` 21 档涨跌幅与独立全国池分列；涨停 ${same ? facts?.limit_up ?? "—" : "—"}、跌停 ${same ? facts?.limit_down ?? "—" : "—"}，缺字段留空。`
        : ` 仅展示本所 ${flows.bucket_sample} 只的 21 档涨跌幅；分所涨停/跌停池未归档，全国池不混入。`);
  return {...flows, bucket_exclusive: false, bucket_scope: allMarket ? "ALL" : flows.bucket_scope,
    limit_pool_scope: partialPool ? "ALL_A" : null, limit_pool_available: allMarket, note};
}

const round2 = (v: number | null) => v === null ? null : Math.round(v * 100) / 100;
// The series covers exactly the selected session and previous 59 sessions.
const dayWindow = (days: string[], at: number) =>
  days.length ? days.slice(Math.max(0, at - 59), at + 1) : [];
// d.all owns the revision/file-identity aware LRU. Parse each bounded result
// once per raw-row array, not again on a hot request; WeakMap follows its lifetime.
const parsedFactRows = new WeakMap<object, { facts: {date:string;payload:Record<string,unknown>}[]; malformed:boolean }>();
const factPayload = (d: LegacyData, window: string[], kind: string) => {
  if (!window.length || !d.all("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='vra_review_close'", [], "收盘补充归档").length) return [];
  const rows = d.all("SELECT trade_date,payload FROM vra_review_close WHERE kind=? AND trade_date BETWEEN ? AND ?", [kind,window[0]!,window.at(-1)!], "收盘补充归档");
  let parsed = parsedFactRows.get(rows);
  if (!parsed) {
    const facts: {date:string;payload:Record<string,unknown>}[] = [];
    let malformed = false;
    for (const row of rows) {
      try {
        const date = String(row.trade_date), payload = obj(JSON.parse(String(row.payload)));
        if (payload.date === date && payload.kind === kind) facts.push({date,payload}); else malformed = true;
      } catch { malformed = true; }
    }
    parsed = {facts,malformed}; parsedFactRows.set(rows,parsed);
  }
  if(parsed.malformed) d.gap("收盘补充归档格式异常");
  return parsed.facts;
};
// The latest valid source window describes present source availability, not the
// earliest archived row or the historical date selected. Read only this metadata.
const sourceWindow = (d: LegacyData, kind: string): [string, string] | null => {
  if (!d.all("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='vra_review_close'", [], "收盘补充归档").length) return null;
  const r = d.all(`SELECT json_extract(payload,'$.source_window[0]') AS first,
    json_extract(payload,'$.source_window[1]') AS last FROM vra_review_close WHERE kind=?
    AND CASE WHEN json_valid(payload) THEN json_extract(payload,'$.date')=trade_date AND json_extract(payload,'$.kind')=kind
      AND json_type(payload,'$.source_window')='array'
      AND json_array_length(payload,'$.source_window')=2
      AND json_type(payload,'$.source_window[0]')='text' AND json_type(payload,'$.source_window[1]')='text'
      AND date(json_extract(payload,'$.source_window[0]'))=json_extract(payload,'$.source_window[0]')
      AND date(json_extract(payload,'$.source_window[1]'))=json_extract(payload,'$.source_window[1]')
      AND json_extract(payload,'$.source_window[0]')<=json_extract(payload,'$.source_window[1]')
      ELSE 0 END ORDER BY trade_date DESC LIMIT 1`, [kind], "归档来源窗口")[0];
  const first = text(r?.first), last = text(r?.last);
  return first && last && validDay(first) && validDay(last) && first <= last ? [first,last] : null;
};

const MARGIN_METRIC_KEYS = ["balance", "financing_balance", "securities_balance", "financing_buy", "financing_net_buy", "financing_float_pct"] as const;
const VALUATION_METRIC_KEYS = ["pe_total", "pe_calculation", "dividend_yield_total_percent", "dividend_yield_calculation_percent", "treasury_10y_percent"] as const;
const MARGIN_METRIC_LABELS: Record<string, string> = {
  balance: "两融余额", financing_balance: "融资余额", securities_balance: "融券余额",
  financing_buy: "融资买入", financing_net_buy: "融资净买入", financing_float_pct: "融资余额占流通市值",
};
const VALUATION_METRIC_LABELS: Record<string, string> = {
  pe_total: "市盈率", pe_calculation: "市盈率(计算用股本)", dividend_yield_total_percent: "股息率",
  dividend_yield_calculation_percent: "股息率(计算用股本)", treasury_10y_percent: "10 年国债",
};
type MetricPayload = { value?: unknown; state?: unknown; revision?: unknown; observed_at?: unknown;
  source?: unknown; source_url?: unknown; source_refs?: unknown; last_attempt?: unknown;
  retained_since?: unknown; previous_value?: unknown; companions?: unknown };
const metricMap = (p: Record<string, unknown> | undefined): Record<string, MetricPayload> => {
  const m = obj(p?.metrics);
  return Object.fromEntries(Object.entries(m).map(([k, v]) => [k, obj(v) as MetricPayload]));
};
const metricState = (p: Record<string, unknown> | undefined, key: string): string => {
  const state = text(obj(p?.metric_states)[key]);
  if (state) return state;
  const stored = text(metricMap(p)[key]?.state);
  if (stored) return stored;
  return num(p?.[key]) !== null ? "observed" : "missing";
};
const metricError = (p: Record<string, unknown> | undefined, key: string): string | null => {
  const direct = text(obj(p?.errors)[key]);
  if (direct) return direct;
  return text(obj(metricMap(p)[key]?.last_attempt).error);
};
const retainedKeys = (p: Record<string, unknown> | undefined): string[] => {
  const listed = p?.retained_metrics;
  if (Array.isArray(listed)) return listed.filter((x): x is string => typeof x === "string");
  return Object.keys(metricMap(p)).filter(k => metricState(p, k) === "retained");
};
const retainedNote = (p: Record<string, unknown> | undefined, labels: Record<string, string>): string => {
  const parts = retainedKeys(p).map(key => {
    const m = metricMap(p)[key];
    const observed = text(m?.observed_at) ?? "—";
    const error = metricError(p, key);
    return `${labels[key] ?? key} 本次采集失败/缺行${error ? `（${error}）` : ""}，沿用同日上次成功值（取数 ${observed}）`;
  });
  return parts.length ? ` ${parts.join("；")}。` : "";
};

const EXCHANGES = ["SSE", "SZSE", "BSE"] as const;
const FLOW_FIELDS = ["buy", "repay", "net"] as const;
type MarginField = typeof FLOW_FIELDS[number];
type FlowSource = "exchanges" | "national" | "retained_national" | "conflict" | "missing";
const FLOW_LABELS = { buy: "融资买入", repay: "融资偿还", net: "融资净买入" };
type MarginRow = Record<string, unknown>;
function resolveMarginFlow(rows: MarginRow[], fact: Record<string, unknown> | undefined, day: string) {
  // https://www.bse.cn/important_news/200015060.html
  const venues = EXCHANGES.filter(k => k !== "BSE" || day >= "2023-02-13");
  const groups = new Map<string, MarginRow[]>();
  for (const row of rows) {
    const key = String(row.scope_id ?? "未知");
    const group = groups.get(key);
    if (group) group.push(row); else groups.set(key, [row]);
  }
  const missing = venues.filter(k => !groups.has(k));
  const duplicate = venues.filter(k => (groups.get(k)?.length ?? 0) > 1);
  const unknown = [...groups.keys()].filter(k => !venues.some(e => e === k));
  const scopes = venues.filter(k => groups.get(k)?.length === 1).length;
  const exact = scopes === venues.length && unknown.length === 0;
  const values = {} as Record<MarginField, number | null>;
  const sources = {} as Record<MarginField, FlowSource>;
  const coverage = {} as Record<MarginField, number>;
  // The archived national fact is a same-day yuan observation, not a
  // substitute drawn from a nearby day or a partial local exchange sum.
  const trusted = fact?.market === "CN" && fact.unit === "CNY" && fact.source === "eastmoney";
  for (const field of FLOW_FIELDS) {
    const valid = venues.flatMap(scope => {
      const group = groups.get(scope);
      if (group?.length !== 1) return [];
      const n = num(group[0]?.[`${field}_minor`]);
      return n !== null && Number.isSafeInteger(n) && (field === "net" || n >= 0) ? [n] : [];
    });
    coverage[field] = valid.length;
    // Sum integer cents before conversion; reject malformed/unknown scopes,
    // missing fields and duplicate rows rather than reporting a partial total.
    const aggregate = exact && valid.length === venues.length ? valid.reduce((a,b) => a+b,0) : null;
    const exchange = aggregate !== null && Number.isSafeInteger(aggregate) ? aggregate / 100 : null;
    const key = field === "buy" ? "financing_buy" : field === "net" ? "financing_net_buy" : null;
    const state = key ? metricState(fact,key) : "missing";
    const rawNational = trusted && key && (state === "observed" || state === "retained") ? num(fact?.[key]) : null;
    const national = field === "buy" && rawNational !== null && rawNational < 0 ? null : rawNational;
    if (exchange !== null && national !== null && state === "observed" && Math.abs(exchange-national) > 1) {
      values[field] = null; sources[field] = "conflict";
    } else if (exchange !== null) {
      values[field] = exchange; sources[field] = "exchanges";
    } else if (national !== null) {
      values[field] = national; sources[field] = state === "retained" ? "retained_national" : "national";
    } else { values[field] = null; sources[field] = "missing"; }
  }
  return { values, sources, coverage, scopes, expected: venues.length, missing, duplicate, unknown };
}
function marginFlowNotes(flow: ReturnType<typeof resolveMarginFlow>) {
  const issues = [flow.missing.length ? `缺 ${flow.missing.join("/")}` : "", flow.duplicate.length ? `重复 ${flow.duplicate.join("/")}` : "", flow.unknown.length ? `未知所 ${flow.unknown.join("/")}` : ""].filter(Boolean);
  const labelCount = flow.expected === 2 ? "沪深两所" : "三所";
  const head = `${labelCount}披露覆盖 ${flow.scopes}/${flow.expected}${issues.length ? `（${issues.join("；")}）` : ""}`;
  const details = FLOW_FIELDS.map(field => {
    const source = flow.sources[field], covered = flow.coverage[field];
    const label = FLOW_LABELS[field];
    if (source === "exchanges") return `${label}按${labelCount}完整披露合计`;
    if (source === "conflict") return `${label}${labelCount}合计与全国汇总不一致，留空`;
    const gap = `${label}${labelCount}有效字段 ${covered}/${flow.expected}`;
    if (source === "national" || source === "retained_national") return `${gap}，改按同日东财全国汇总${source === "retained_national" ? "（沿用同日上次成功值）" : ""}`;
    return `${gap}，缺可信全国值，留空`;
  });
  return { full: `${head}；${details.join("；")}。`, net: `${head}；${details[2]}。` };
}

/**
 * 历史态两融:余额读按日归档 ``margin_balance``(东财全市场汇总),
 * 净买入/买入/偿还仍读三所披露表。两者分开返回,只有同口径交易日才计算差值。
 */
export function marginHistory(d: LegacyData, day: string | null, days: string[] = [], at = days.length - 1) {
  const empty = { date: null, scopes: 0, buy: null, repay: null, net: null, balance: null, financing: null, short: null,
    financingBuy: null, floatPct: null, chg5: null, chg20: null, netBuy5: null,
    series: [] as { date: string; balance: number | null; netBuy: number | null }[],
    status: "missing" as const, market: "CN", market_label: "全市场（沪深京）", unit: "CNY",
    source: "eastmoney", source_label: "东方财富数据中心 RPTA_RZRQ_LSHJ", source_url: null as string | null,
    source_window: null as [string, string] | null, fetched_at: null as string | null, as_of: null as string | null,
    missing: [] as string[], missing_days: 0, coverage: { archived: 0, expected: 0 },
    metric_states: {} as Record<string, string>, metrics: {} as Record<string, MetricPayload>,
    retained_metrics: [] as string[], errors: {} as Record<string, string>,
    value_revision: null as number | null, last_attempt_at: null as string | null,
    flow_sources: { buy: "missing", repay: "missing", net: "missing" } as Record<MarginField, FlowSource>,
    flow_coverage: { buy: 0, repay: 0, net: 0 }, flow_note: "所选日期没有融资归档。", net_note: "所选日期没有融资归档。",
    note: "所选日期没有融资归档。" };
  if (!day) return empty;
  const window = dayWindow(days, at);
  const windowDays = window.length ? window : [day];
  const flowRows = [...d.all("SELECT trade_date,scope_id,buy_minor,repay_minor,net_minor FROM margin_flow_daily WHERE trade_date BETWEEN ? AND ?", [windowDays[0]!,day], "融资披露")];
  if (d.all("SELECT 1 FROM sqlite_schema WHERE name='margin_flow_partial' AND type='table'").length) {
    flowRows.push(...d.all(`SELECT p.trade_date,p.scope_id,p.buy_minor,p.repay_minor,p.net_minor
      FROM margin_flow_partial p WHERE p.trade_date BETWEEN ? AND ? AND NOT EXISTS
      (SELECT 1 FROM margin_flow_daily f WHERE f.trade_date=p.trade_date AND f.scope_id=p.scope_id)`,
      [windowDays[0]!,day], "部分融资披露"));
  }
  const flows = new Map<string, MarginRow[]>();
  for (const row of flowRows) {
    const date = String(row.trade_date), list = flows.get(date);
    if (list) list.push(row); else flows.set(date,[row]);
  }
  const facts = factPayload(d, windowDays, "margin_balance");
  const byDate = new Map(facts.map(f => [f.date, f.payload]));
  const current = byDate.get(day);
  const flow = resolveMarginFlow(flows.get(day) ?? [], current, day);
  const series = windowDays.map(dt => {
    const p = byDate.get(dt);
    return { date: dt, balance: num(p?.balance), netBuy: (dt === day ? flow : resolveMarginFlow(flows.get(dt) ?? [],p,dt)).values.net };
  });
  const { buy, repay, net } = flow.values;
  const metricStates = Object.fromEntries(MARGIN_METRIC_KEYS.map(k => [k, metricState(current, k)]));
  const metricErrors = Object.fromEntries(MARGIN_METRIC_KEYS
    .map(k => [k, metricError(current, k)] as const).filter(([, v]) => v !== null));
  const retained = retainedKeys(current);
  const missing = MARGIN_METRIC_KEYS.filter(k => !["observed", "retained"].includes(metricStates[k]!));
  const balance = num(current?.balance), financing = num(current?.financing_balance), short = num(current?.securities_balance);
  const balanceAt = (n: number) => at - n >= 0 ? num(byDate.get(days[at - n]!)?.balance) : null;
  const chg5 = balance !== null ? diff(balance, balanceAt(5)) : null;
  const chg20 = balance !== null ? diff(balance, balanceAt(20)) : null;
  const last5 = series.slice(-5).map(x => x.netBuy);
  const netBuy5 = last5.length === 5 ? sum(last5) : null;
  const win = sourceWindow(d,"margin_balance");
  const archived = series.filter(x => x.balance !== null).length;
  const anyValue = [balance,financing,short,buy,repay,net].some(v => v !== null);
  const status = !anyValue ? "missing" : current?.status === "observed" && !missing.length && !retained.length && FLOW_FIELDS.every(f => flow.sources[f] === "exchanges") ? "observed" : "partial";
  const flowNote = marginFlowNotes(flow);
  let note: string;
  if (current) {
    note = "全市场两融余额与融资净买入分列；余额取东财 RPTA_RZRQ_LSHJ。T 日数据 T+1 披露，差值只按交易日计算。";
    note += retainedNote(current, MARGIN_METRIC_LABELS);
    const observedErrors = Object.entries(metricErrors).filter(([k]) => metricStates[k] === "observed");
    if (observedErrors.length) note += ` 源内校验：${observedErrors.map(([k, v]) => `${MARGIN_METRIC_LABELS[k] ?? k} ${v}`).join("；")}。`;
    if (missing.length) note += ` 缺少字段：${missing.map(k => `${MARGIN_METRIC_LABELS[k] ?? k}${metricErrors[k] ? `（${metricErrors[k]}）` : ""}`).join("、")}。`;
  } else if (net !== null) {
    note = "该交易日没有全市场两融余额归档；不把净买入当余额，也不推算余额。";
  } else if (win && day < win[0]) {
    note = `当前两融余额归档范围为（${win[0]} 至 ${win[1]}）；所选日早于该窗口，不显示 0。`;
  } else if (win && day > win[1]) {
    note = `该日两融数据按 T+1 披露，当前接口截至 ${win[1]}，尚未发布；不显示 0。`;
  } else {
    note = "该交易日没有全市场两融余额归档（缺日或未披露）；不显示 0，也不用邻近日期补。";
  }
  return { ...empty, date: day, scopes: flow.scopes, buy, repay, net, balance, financing, short,
    financingBuy: buy, floatPct: num(current?.financing_float_pct),
    chg5, chg20, netBuy5, series, status,
    source_url: text(current?.source_url), source_window: win, fetched_at: text(current?.fetched_at),
    as_of: text(current?.date) ?? day, missing, missing_days: series.filter(x => x.balance === null).length,
    coverage: { archived, expected: series.length },
    metric_states: metricStates, metrics: metricMap(current), retained_metrics: retained,
    errors: metricErrors, value_revision: num(current?.value_revision),
    last_attempt_at: text(current?.last_attempt_at), flow_sources: flow.sources, flow_coverage: flow.coverage,
    flow_note: flowNote.full, net_note: flowNote.net, note: `${note} ${flowNote.full}` };
}

/**
 * 历史态沪深300估值:中证官网逐日 PE/股息率(总股本口径) + 同日中债 10 年,
 * 日期必须精确相等;缺日/未披露返回 null,不用邻近日期或实时值补。
 */
export function valuationHistory(d: LegacyData, day: string | null, days: string[] = [], at = days.length - 1) {
  const empty = { date: null, pe: null, dy: null, peCalc: null, dyCalc: null,
    pe_fallback: null as number | null, dy_fallback: null as number | null,
    valuation_caliber: null as "csindex_xls" | "csindex_perf_fallback" | null,
    y10: null, y10Date: null,
    ey: null, dySpread: null, eySpread: null,
    series: [] as { date: string; pe: number | null; dy: number | null; y10: number | null; pe_fallback: number | null; dy_fallback: number | null; valuation_caliber: "csindex_xls" | "csindex_perf_fallback" | null }[],
    status: "missing" as const, market: "CN", market_label: "沪深300（跨沪深两市）", index_code: "000300", index_name: "沪深300",
    unit_pe: "倍", unit_yield: "%", source: "csindex+chinabond", source_label: "中证指数官网（总股本口径）+ 中债国债收益率曲线",
    source_url: null as string | null, source_window: null as [string, string] | null, fetched_at: null as string | null,
    as_of: null as string | null, revision: null as number | null, missing: [] as string[], missing_days: 0,
    coverage: { archived: 0, expected: 0, pe: 0, dy: 0, y10: 0 }, metric_states: {} as Record<string, string>,
    metrics: {} as Record<string, MetricPayload>, retained_metrics: [] as string[],
    errors: {} as Record<string, string>, value_revision: null as number | null,
    last_attempt_at: null as string | null, note: "所选日期没有沪深300估值归档。" };
  if (!day) return empty;
  const window = dayWindow(days, at);
  const windowDays = window.length ? window : [day];
  const facts = factPayload(d, windowDays, "index_valuation");
  const byDate = new Map(facts.map(f => [f.date, f.payload]));
  const current = byDate.get(day);
  const caliberOf = (p: Record<string, unknown> | undefined): "csindex_xls" | "csindex_perf_fallback" | null => {
    if (num(p?.pe_total) !== null || num(p?.dividend_yield_total_percent) !== null) return "csindex_xls";
    if (num(p?.pe_perf_ttm) !== null || num(p?.dividend_yield_tri_1y_percent) !== null) return "csindex_perf_fallback";
    return null;
  };
  const series = windowDays.map(dt => {
    const p = byDate.get(dt);
    return {
      date: dt,
      pe: num(p?.pe_total),
      dy: num(p?.dividend_yield_total_percent),
      y10: num(p?.treasury_10y_percent),
      pe_fallback: num(p?.pe_perf_ttm),
      dy_fallback: num(p?.dividend_yield_tri_1y_percent),
      valuation_caliber: caliberOf(p),
    };
  });
  const pe = num(current?.pe_total), dy = num(current?.dividend_yield_total_percent);
  const pe_fallback = num(current?.pe_perf_ttm), dy_fallback = num(current?.dividend_yield_tri_1y_percent);
  const valuation_caliber = caliberOf(current);
  const y10 = num(current?.treasury_10y_percent);
  const ey = pe !== null && pe > 0 ? round2(100 / pe) : null;
  const dySpread = dy !== null && y10 !== null ? round2(dy - y10) : null;
  const eySpread = ey !== null && y10 !== null ? round2(ey - y10) : null;
  const metricStates = Object.fromEntries(VALUATION_METRIC_KEYS.map(k => [k, metricState(current, k)]));
  const metricErrors = Object.fromEntries(VALUATION_METRIC_KEYS
    .map(k => [k, metricError(current, k)] as const).filter(([, v]) => v !== null));
  const retained = retainedKeys(current);
  const missing = VALUATION_METRIC_KEYS.filter(k => !["observed", "retained"].includes(metricStates[k]!));
  const win = sourceWindow(d,"index_valuation");
  const archived = series.filter(x => x.pe !== null).length;
  const status = text(current?.status) ?? (current ? (pe !== null || dy !== null ? "observed" : "partial") : "missing");
  let note: string;
  if (current) {
    note = valuation_caliber === "csindex_perf_fallback"
      ? "当日中证官网 XLS 估值未覆盖，改用中证历史接口（PE-TTM / 1 年全收益推导股息率）独立展示，不替代官网 XLS 总股本口径；10 年国债为中债国债收益率曲线。"
      : "市盈率、股息率为中证官网 000300 指标文件（总股本口径），10 年国债为中债国债收益率曲线；同日精确匹配，只展示两组收益率的差，不是估值判断。";
    note += retainedNote(current, VALUATION_METRIC_LABELS);
    const observedErrors = Object.entries(metricErrors).filter(([k]) => metricStates[k] === "observed");
    if (observedErrors.length) note += ` 源内校验：${observedErrors.map(([k, v]) => `${VALUATION_METRIC_LABELS[k] ?? k} ${v}`).join("；")}。`;
    if (missing.length) note += ` 缺少字段：${missing.map(k => `${VALUATION_METRIC_LABELS[k] ?? k}${metricErrors[k] ? `（${metricErrors[k]}）` : ""}`).join("、")}，差值留空。`;
  } else if (win && day < win[0]) {
    note = `中证官网指标文件当前只提供 ${win[0]} 至 ${win[1]} 的逐日估值；所选日早于该窗口，不显示 0，也不用邻近日期补。`;
  } else if (win && day > win[1]) {
    note = `中证官网该日估值尚未发布（当前文件截至 ${win[1]}）；不显示 0。`;
  } else {
    note = "该交易日没有沪深300估值归档（中证官网文件缺日或未披露）；不显示 0，也不用邻近日期补。";
  }
  return { ...empty, date: day, pe, dy, peCalc: num(current?.pe_calculation), dyCalc: num(current?.dividend_yield_calculation_percent),
    pe_fallback, dy_fallback, valuation_caliber,
    y10, y10Date: text(current?.treasury_10y_date), ey, dySpread, eySpread, series, status,
    source_url: text(current?.source_url), source_window: win, fetched_at: text(current?.fetched_at),
    as_of: text(current?.date) ?? day, revision: num(current?.revision), missing,
    missing_days: series.filter(x => x.pe === null).length, coverage: { archived, expected: series.length,
      pe: archived, dy: series.filter(x => x.dy !== null).length, y10: series.filter(x => x.y10 !== null).length },
    metric_states: metricStates, metrics: metricMap(current), retained_metrics: retained,
    errors: metricErrors, value_revision: num(current?.value_revision),
    last_attempt_at: text(current?.last_attempt_at), note };
}

/** Separate samples retain their own scope. They never supply the official shortline fields. */
export function publicHistory(d: LegacyData, day: string) {
  const tables = new Set(d.all("SELECT name FROM sqlite_schema WHERE type='table' AND name IN ('free_pool_summary','free_flow_coverage')").map(r=>String(r.name)));
  let pools: Record<string, unknown>[] = [];
  if (tables.has("free_pool_summary")) {
    const cols = new Set(d.all("PRAGMA table_info(free_pool_summary)").map(r => String(r.name)));
    const extraCols = ["multi_board_count", "yesterday_size", "returned_size", "mean_return_pct", "median_return_pct", "deep_loss5"]
      .map(c => cols.has(c) ? c : `NULL AS ${c}`);
    pools = d.all(
      `SELECT provider,limit_up,limit_down,broken,highest_board,first_base,first_promoted,listed_match,${extraCols.join(",")} FROM free_pool_summary WHERE trade_date=? ORDER BY provider`,
      [day], "历史公开短线样本",
    );
  }
  const coverage = tables.has("free_flow_coverage") ? d.all(
    "SELECT sum(active) AS active,sum(matched) AS matched,sum(absent) AS absent,sum(price_differences) AS differences,sum(empty_trades) AS empty_trades FROM free_flow_coverage WHERE trade_date=? HAVING count(*)>0",
    [day], "历史资金样本覆盖")[0] : undefined;
  return pools.length || coverage ? {day,pools,coverage:coverage ?? null} : null;
}

export function shortlineHistory(d: LegacyData, day: string | null) {
  if (!day) return { available: false as const, date: null, limit_up: null, limit_down: null, broken: null,
    broken_rate: null, highest_board: null, boards: [] as {board:number;count:number}[], boards_complete:false, promotion_base: null,
    promotion_promoted: null, promotion_rate: null, money_effect_sample: null, money_effect_avg_ret: null, money_effect_median_ret: null,
    deep_loss5: null, dragon_rows: null, dragon_stocks: null, dragon_detail_pointer: null, dragon_detail_available: false, fetched_at: null, sources:[], note: "所选日期没有短线压缩事实。" };
  const row = closeSupplements(d,day,day,"shortline_facts").find(r=>r.payload.date===day);
  if (!row) return { available: false as const, date: day, limit_up: null, limit_down: null, broken: null,
    broken_rate: null, highest_board: null, boards: [] as {board:number;count:number}[], boards_complete:false, promotion_base: null,
    promotion_promoted: null, promotion_rate: null, money_effect_sample: null, money_effect_avg_ret: null, money_effect_median_ret: null,
    deep_loss5: null, dragon_rows: null, dragon_stocks: null, dragon_detail_pointer: null, dragon_detail_available: false, fetched_at: null, sources:[],
    note: "该日没有按日压缩的涨停池/龙虎榜事实；21 档可算部分与独立池见上方涨跌幅分档。" };
  const p=row.payload, b=obj(p.boards);
  const entries=Object.entries(b);
  const boards=entries.flatMap(([board,count])=>{
    const n=Number(board), c=num(count);
    return Number.isSafeInteger(n)&&n>0&&c!==null&&Number.isSafeInteger(c)&&c>=0 ? [{board:n,count:c}] : [];
  }).sort((a,b)=>a.board-b.board);
  const boards_complete=boards.length===entries.length && num(p.limit_up)!==null
    && boards.reduce((n,b)=>n+b.count,0)===num(p.limit_up);
  const labels:Record<string,string>={limit_up:"涨停",limit_down:"跌停",broken:"炸板",broken_rate:"炸板率",highest_board:"最高板",
    money_effect_sample:"昨日池样本",money_effect_avg_ret:"昨日池平均",money_effect_median_ret:"昨日池中位",
    promotion_base:"1进2基数",promotion_promoted:"1进2晋级",promotion_rate:"1进2晋级率",deep_loss5:"昨日池深亏",
    dragon_rows:"龙虎榜条数",dragon_stocks:"龙虎榜股票数"};
  const keys=Object.keys(labels);
  const available=keys.some(k=>num(p[k])!==null)||boards.length>0||Boolean(text(p.dragon_detail_pointer));
  const missing=keys.filter(k=>num(p[k])===null).map(k=>labels[k]);
  const sources=Array.isArray(p.sources) ? p.sources.map(obj) : [];
  return { available, date: day, limit_up: num(p.limit_up), limit_down: num(p.limit_down),
    broken: num(p.broken), broken_rate: num(p.broken_rate), highest_board: num(p.highest_board),
    boards, boards_complete,
    promotion_base: num(p.promotion_base), promotion_promoted: num(p.promotion_promoted), promotion_rate: num(p.promotion_rate),
    money_effect_sample: num(p.money_effect_sample), money_effect_avg_ret: num(p.money_effect_avg_ret), money_effect_median_ret: num(p.money_effect_median_ret),
    deep_loss5: num(p.deep_loss5), dragon_rows: num(p.dragon_rows), dragon_stocks: num(p.dragon_stocks),
    dragon_detail_pointer: text(p.dragon_detail_pointer) ?? null, dragon_detail_available: Boolean(p.dragon_detail_available && text(p.dragon_detail_pointer)),
    fetched_at: text(p.fetched_at) ?? null, sources,
    note: available ? "来自本机同日收盘/盘后快照压缩事实；各字段按归档覆盖返回，龙虎榜条数/明细原件分别核对。" + (missing.length ? ` 缺口或未定义：${missing.join("、")}。` : "") : "该日压缩事实无有效短线读数。" };
}

export async function dailyReview(ctx: ServiceContext,q: Record<string,string>,signal?:AbortSignal) {
  signal?.throwIfAborted();
  const requested=dayParam(q.date), market=marketParam(q.market), d=new LegacyData(ctx);
  try {
    const today=chinaDay();
    if (requested && requested > today) throw new ServiceError("bad_request", "不能查看未来日期的每日复盘");
    const {day,days,at,nav}=d.session(requested);
    if (requested && !day) throw new ServiceError("bad_request", `所选日期早于归档起点 ${days[0] ?? "（无可用交易日）"}`);
    // Explicit dates before the Shanghai calendar day are historical even if
    // the resolved trading day is still the last row of the local archive.
    // No date (latest) or today's explicit date uses the live page contract.
    const isHistoricalDay=Boolean(requested && requested < today && day);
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
    let nationalQuotes: Quote[] = [];
    const indices=INDEX_CODES.filter(code=>!("live" in INDEX[code])).map(code=>{
      const quotes=sqliteQuotes(d,code,from,to), row=quotes.find(r=>r.date===day);
      if (code === "399317") nationalQuotes=quotes;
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
    const {stock_dist,style_compare,industry_perf,spread1,spread5}=await structure(d,days,at,signal,archive,f,nationalQuotes);
    const stat=stock_dist.rows.find(r=>r.scope===(market === "ALL" ? "HS_ALL" : market));
    const shortline = isHistoricalDay && market === "ALL" ? shortlineHistory(d,day) : { available: false as const, date: day, limit_up: null, limit_down: null, broken: null, broken_rate: null, highest_board: null, boards: [] as {board:number;count:number}[], boards_complete:false, promotion_base: null, promotion_promoted: null, promotion_rate: null, money_effect_sample: null, money_effect_avg_ret: null, money_effect_median_ret: null, deep_loss5: null, dragon_rows: null, dragon_stocks: null, dragon_detail_pointer: null, dragon_detail_available: false, fetched_at: null, sources:[], note: isHistoricalDay ? "分所涨停/跌停池未归档；全国压缩事实不混入所选交易所。" : "最新交易日使用实时涨停池/龙虎榜；历史态读按日压缩事实。" };
    const rawFlows = isHistoricalDay ? historyFlows(d,day,market,turnover) : { available: false as const, source: "stock_archive" as const, amount_source: "sina_moneyflow" as const, return_source: historicalReturnSource(day), stocks: 0, industries: 0, unclassified: 0, unclassified_amount: null, amount: null, classified_amount: null, turnover, amount_coverage_pct: null, classified_coverage_pct: null, valid_scopes: [], buckets: BUCKET_KEYS.map(key=>({key,label:bucketLabel(key),count:0})), bucket_covered: 0, bucket_unknown: 0, bucket_scope: market, bucket_sample: 0, bucket_exclusive: false, limit_pool_scope: null as string | null, limit_pool_available: false as const, net_inflow: [], net_outflow: [], turnover_top: [], note: "最新交易日使用实时资金面板；收盘归档在次一交易日以历史态读取。" };
    const poolFlows = applyPoolBuckets(rawFlows, shortline, market, day);
    // Reserved pool slots and unavailable return samples have no observed
    // bucket count. Known 21-bin values (including a genuine zero) stay numeric.
    const flows = {...poolFlows,buckets:poolFlows.buckets.map(b=>({...b,count:Math.abs(b.key)===11 || !poolFlows.bucket_covered ? null : b.count}))};
    const rows=day ? connectData(d,day,day)(day) : [];
    const events=eventsFor(d,day,market === "ALL" ? "SSE" : market);
    return {meta:{...d.meta(requested,day,days),is_historical:isHistoricalDay},flow_quality,market,calendar_nav:nav,kpi:{flow_note,turnover,turnover_chg:diff(turnover,previous),turnover_chg_pct:change(turnover,previous),turnover_ma20:ma,turnover_ma20_ratio:div(turnover,ma),
      total_cap,float_cap,turnover_rate_pct:pct(turnover,float_cap),large_net:large,large_net_ratio_pct:pct(large,turnover),total_net:total,total_net_ratio_pct:pct(total,turnover),
      median_pct:stat?.median_pct ?? null,above3_pct:stat?.above3_pct ?? null,below3_pct:stat?.below3_pct ?? null,style_spread_1d_pp:spread1,style_spread_5d_pp:spread5},indices,market_compare,stock_dist,style_compare,industry_perf,
      trend_indices:isHistoricalDay ? indexTrends(d,days,at) : { rows: [], note: "最新交易日使用页面实时趋势表；历史态从 SQLite 指数日线归档读取。" },
      margin_history:marginHistory(d,day,days,at),
      valuation_history:valuationHistory(d,day,days,at),
      history_flows:flows,
      shortline_history:shortline,
      public_history:isHistoricalDay && market === "ALL" && day ? publicHistory(d,day) : null,
      connect:{rows,note:day && day>="2024-08-19" ? "北向买卖额与净额按新规不披露；南向金额为港元。" : null},events,
      facts_status: readCloseFactsStatus(ctx)};
  } finally { d.close(); }
}

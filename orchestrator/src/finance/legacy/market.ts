import { readMarketArchive } from "./archive.ts";
import { LegacyData, cached, change, chinaDay, choice, num, obj, pct, sum, text, yuan, type Row } from "./db.ts";
import { decodePayloadJson } from "./payload_codec.ts";

export const MARKETS = ["ALL","SSE","SZSE","BSE"] as const;
export type Market = typeof MARKETS[number];
export const marketParam = (v?: string) => choice(v,MARKETS,"ALL");
export const LABEL = { ALL:"全市场",SSE:"沪市A股",SZSE:"深市A股",BSE:"北交所" };
export const SCOPE = { ALL:"ALL_A",SSE:"SSE_A",SZSE:"SZSE_A",BSE:"BSE_TOTAL" };
export const INDEX = {
  "399317":{name:"国证A指",exchange:"ALL"},"000001.SH":{name:"上证综指",exchange:"SSE"},
  "399001.SZ":{name:"深证成指",exchange:"SZSE"},"399106.SZ":{name:"深证综指",exchange:"SZSE"},"899050.BJ":{name:"北证50",exchange:"BSE"},
  "000300":{name:"沪深300",exchange:"ALL",live:"sh000300",pit:"sh.000300"},"000905":{name:"中证500",exchange:"ALL",live:"sh000905",pit:"sh.000905"},
  "000852":{name:"中证1000",exchange:"ALL",live:"sh000852",pit:"sh.000852"},
  "399006":{name:"创业板指",exchange:"SZSE",live:"sz399006",pit:"sz.399006"},"000688":{name:"科创50",exchange:"SSE",live:"sh000688",pit:null},
} as const;
export type Index = keyof typeof INDEX;
export const INDEX_CODES = Object.keys(INDEX) as Index[];
export const FLOW_REP = {ALL:"399317",SSE:"000001.SH",SZSE:"399001.SZ",BSE:"899050.BJ"} as const;
export const REVIEW_REP = {...FLOW_REP,SZSE:"399106.SZ"} as const;
export const key = (date: unknown, scope: unknown) => `${date}/${scope}`;
export const marketScopes = (day: string, market: Market, flavor: "a"|"total" = "a") => {
  const scopes = market === "ALL" ? (day < "2021-11-15" ? ["SSE","SZSE"] : ["SSE","SZSE","BSE"]) : [market];
  return scopes.map(s => flavor === "total" || s === "BSE" ? `${s}_TOTAL` : `${s}_A`);
};
export function fundamentals(d: LegacyData, from: string, to: string) {
  const rows = d.all(`SELECT trade_date,scope_id,metric,value FROM market_daily WHERE trade_date BETWEEN ? AND ?
    AND scope_id IN ('SSE_A','SZSE_A','BSE_TOTAL','SSE_TOTAL','SZSE_TOTAL') AND metric IN ('turnover','total_cap','float_cap')`,[from,to],"成交额及市值");
  const by = new Map(rows.map(r => [`${key(r.trade_date,r.scope_id)}/${r.metric}`,yuan(r.value)]));
  const breadth = new Map(d.all(`SELECT * FROM market_breadth_daily WHERE trade_date BETWEEN ? AND ?
    AND scope_id IN ('SSE_A','SZSE_A','BSE_TOTAL')`,[from,to],"行情宽度").map(r => [key(r.trade_date,r.scope_id),r]));
  // Official breadth stops at 2026-12-07 in the current archive. Fill only
  // (trade_date, scope) pairs that have a same-day flow-quality audit, using
  // the archived per-stock returns. Never extrapolate from a neighbouring day.
  const hasQuality = d.all(`SELECT 1 FROM sqlite_schema WHERE name='sina_flow_quality' AND type='table'`,[], "逐股资金质量").length>0;
  const hasStockFlow = d.all(`SELECT 1 FROM sqlite_schema WHERE name='stock_money_flow_daily' AND type='table'`,[], "逐股资金").length>0;
  const flowBreadth = new Map<string, {up:number;down:number;flat:number;covered:number}>();
  if (hasQuality && hasStockFlow) {
    const quality = new Map(d.all(`SELECT trade_date,scope_id,traded_count FROM sina_flow_quality WHERE trade_date BETWEEN ? AND ?`,
      [from,to],"逐股资金质量").map(r => [key(r.trade_date,r.scope_id), num(r.traded_count)]));
    const missing = new Set<string>();
    for (const k of quality.keys()) {
      const row = breadth.get(k);
      if (!row || num(row.up_count) === null || num(row.comparable_count) === null) missing.add(k.slice(0,10));
    }
    let dates = [...missing].sort();
    // flow_day is a narrow, trigger-revisioned fact written by close handling.
    // It carries the same audited breadth counts; validate every field and
    // fall back to the per-row query rather than turning a malformed cache
    // into zeros.
    const hasReview = d.all(`SELECT 1 FROM sqlite_schema WHERE name='vra_review_close' AND type='table'`).length > 0;
    const hasRevision = d.all(`SELECT 1 FROM sqlite_schema WHERE name='review_fact_revision' AND type='table'`).length > 0;
    if (hasReview && hasRevision && dates.length) {
      const rev = new Map(d.all(`SELECT trade_date,version FROM review_fact_revision WHERE trade_date IN (${dates.map(()=>"?").join(",")})`, dates, "宽度修订号").map(r => [String(r.trade_date), num(r.version)]));
      const cached = new Map(d.all(`SELECT trade_date,payload FROM vra_review_close WHERE kind='flow_day' AND trade_date IN (${dates.map(()=>"?").join(",")})`, dates, "窄日宽度").map(r => [String(r.trade_date), r.payload]));
      const left = new Set(dates);
      for (const day of dates) {
        const raw = cached.get(day);
        if (raw === undefined || raw === null) continue;
        try {
          const decoded = decodePayloadJson(raw);
          if (decoded === null) continue;
          const p = obj(decoded) as Record<string, unknown>;
          if (num(p.schema) !== 1 || p.date !== day || num(p.revision) !== (rev.get(day) ?? 0)) continue;
          const b = obj(p.breadth);
          const dayScopes = [...quality.keys()].filter(k => k.slice(0,10) === day)
            .map(k => k.slice(11)).filter(scope => (ARCHIVE_SCOPES as readonly string[]).includes(scope));
          if (!dayScopes.length || dayScopes.some(scope => !(scope in b))) throw new Error("missing breadth scope");
          for (const [scope, value] of Object.entries(b)) {
            const x = obj(value);
            const up=num(x.up), down=num(x.down), flat=num(x.flat), covered=num(x.covered);
            if (up===null || down===null || flat===null || covered===null) throw new Error("bad breadth");
            flowBreadth.set(key(day,scope),{up,down,flat,covered});
          }
          left.delete(day);
        } catch { /* fall back for this day */ }
      }
      dates = [...left].sort();
    }
    if (dates.length) {
      const placeholders = dates.map(() => "?").join(",");
      for (const r of d.all(`SELECT s.trade_date,s.scope_id,count(s.return_pct) covered,
          sum(CASE WHEN s.return_pct>0 THEN 1 ELSE 0 END) up,
          sum(CASE WHEN s.return_pct<0 THEN 1 ELSE 0 END) down,
          sum(CASE WHEN s.return_pct=0 THEN 1 ELSE 0 END) flat
        FROM stock_money_flow_daily s
        WHERE s.trade_date IN (${placeholders}) AND s.scope_id IN ('SSE_A','SZSE_A','BSE_TOTAL')
        GROUP BY s.trade_date,s.scope_id`, dates, "逐股宽度补充")) {
        const q = quality.get(key(r.trade_date,r.scope_id));
        const up=num(r.up), down=num(r.down), flat=num(r.flat), covered=num(r.covered);
        if (q !== null && q !== undefined && q > 0 && covered !== null && covered <= q && covered * 1000 >= q * 995)
          flowBreadth.set(key(r.trade_date,r.scope_id),{up:up!,down:down!,flat:flat!,covered});
      }
    }
  }
  const today = chinaDay();
  const breadthOf = (day: string, scope: string) => {
    const row = breadth.get(key(day,scope));
    const fb = day < today ? flowBreadth.get(key(day,scope)) : undefined;
    if (!fb) return row;
    if (row && num(row.up_count) !== null && num(row.comparable_count) !== null) return row;
    const comparable = fb.up + fb.down + fb.flat;
    return { ...(row ?? { trade_date: day, scope_id: scope }), up_count: fb.up, down_count: fb.down,
      flat_count: fb.flat, comparable_count: comparable, up_ratio: comparable ? fb.up / comparable : null,
      listed_count: num(row?.listed_count) };
  };
  return {
    measure: (day: string, scopes: string[], metric: "turnover"|"total_cap"|"float_cap") => sum(scopes.map(s => by.get(`${key(day,s)}/${metric}`) ?? null)),
    breadth: breadthOf,
    upRatio: (day: string, market: Market) => {
      const rows = marketScopes(day,market).map(s => breadthOf(day,s));
      return pct(sum(rows.map(r=>num(r?.up_count))),sum(rows.map(r=>num(r?.comparable_count))));
    },
  };
}

export interface Quote { date: string; open: number | null; high: number | null; low: number | null; close: number | null; prev_close: number | null }
function archivedQuotes(d: LegacyData, relative: string, sha: string) {
  return cached(`quote:${d.paths.root}:${relative}:${sha}`,() => {
    const out = new Map<string, Omit<Quote,"date"|"prev_close">>();
    try {
      const raw = readMarketArchive(d.paths.root,relative,sha,15_000_000);
      if (!raw) return out;
      const payload = obj(JSON.parse(raw.toString("utf8"))), a = obj(payload.data);
      const entries = Array.isArray(a.picupdata) ? a.picupdata : a.data;
      const columns = Array.isArray(a.item) ? a.item : [];
      const exchange = Array.isArray(a.picupdata);
      if (exchange ? payload.code !== "0" || a.code !== "399317" || text(a.name)?.replace("Ａ","A") !== "国证A指" : a.indexCode !== "399317" || a.indexName !== "国证A指") return out;
      const point=(v:unknown)=>num(v) ?? (exchange && typeof v === "string" && /^\d+(?:\.\d+)?$/.test(v) ? num(Number(v)) : null);
      const offsets = Array.isArray(a.picupdata) ? [0,1,4,3,2] : ["timestamp","open","high","low","close"].map(c=>columns.indexOf(c));
      if (!Array.isArray(entries)) return out;
      for (const row of entries) if (Array.isArray(row)) {
        const [date, o, h, l, c] = offsets.map(i=>row[i]);
        const open=point(o), high=point(h), low=point(l), close=point(c);
        if (typeof date === "string" && open !== null && high !== null && low !== null && close !== null && 0 < low && low <= Math.min(open,close) && high >= Math.max(open,close)) out.set(date,{open,high,low,close});
      }
    } catch { /* close is authoritative even when the archive is absent */ }
    return out;
  });
}
export function sqliteQuotes(d: LegacyData, code: Index, from: string, to: string, withOHLC = true): Quote[] {
  if (code === "399317") {
    const rows = d.all(`SELECT b.trade_date,b.close_points,s.raw_path,s.sha256 FROM benchmark_close_daily AS b
      LEFT JOIN source_snapshot AS s USING(snapshot_id) WHERE b.benchmark_code=? AND b.trade_date BETWEEN ? AND ? ORDER BY b.trade_date`,[code,from,to],INDEX[code].name);
    const by = new Map(rows.map(r=>[r.trade_date,num(r.close_points)]));
    const days=d.days(), preceding = new Map(days.slice(1).map((v,i)=>[v,days[i]]));
    return rows.map(r=>{
      const date=String(r.trade_date), close=num(r.close_points);
      const archived = withOHLC && r.raw_path && r.sha256 ? archivedQuotes(d,String(r.raw_path),String(r.sha256)).get(date) : null;
      const ohlc = archived && archived.close === close ? archived : null;
      return { date,open:ohlc?.open ?? null,high:ohlc?.high ?? null,low:ohlc?.low ?? null,close,prev_close:by.get(preceding.get(date) ?? "") ?? null };
    });
  }
  return d.all(`SELECT trade_date,open_points,high_points,low_points,close_points,previous_close_points FROM index_daily
    WHERE index_id=? AND trade_date BETWEEN ? AND ? ORDER BY trade_date`,[code,from,to],INDEX[code].name).map(r=>({
      date:String(r.trade_date),open:num(r.open_points),high:num(r.high_points),low:num(r.low_points),close:num(r.close_points),prev_close:num(r.previous_close_points),
    }));
}
export const returnPct = (q?: Quote) => change(q?.close ?? null,q?.prev_close ?? null);
export const FLOW_TIERS = ["super","large","small","retail"] as const;
export const largeNet = (r?: Row) => sum([yuan(r?.super_net_minor),yuan(r?.large_net_minor)]);
export const totalNet = (r?: Row) => yuan(r?.net_minor);
export const amount = (r?: Row) => sum(FLOW_TIERS.map(t=>yuan(r?.[`${t}_amount_minor`])));
export function closeSupplements(d: LegacyData, from: string, to: string, kind: string) {
  const exists = d.all("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='vra_review_close'", [], "收盘补充归档");
  if (!exists.length) return [];
  return d.all("SELECT trade_date,payload FROM vra_review_close WHERE kind=? AND trade_date BETWEEN ? AND ?",
    [kind,from,to], "收盘补充归档").flatMap(row => {
    const parsed = decodePayloadJson(row.payload);
    if (parsed === null) { d.gap("收盘补充归档格式异常"); return []; }
    return [{ date: String(row.trade_date), payload: obj(parsed) }];
  });
}

/**
 * Per-stock rows rolled up for days where the official breadth view / PIT
 * structure window has no rows. Amounts and net flows come from Sina's dated
 * money-flow table; `return_pct` is the independent Eastmoney
 * `RPT_VALUEANALYSIS_DET.CHANGE_RATE` written by the same-day audit, not a
 * Sina quote. A date/scope pair is usable only when its quality row and its
 * archived non-null return count agree (within the same 0.5% first-listing
 * tolerance the audit uses); one audited scope never unlocks another scope or
 * another date.
 */
export interface FlowBreadthRow {
  date: string; scope: string; covered: number; up: number; down: number; flat: number;
  median_pct: number; above3: number; below3: number;
}
export interface FlowIndustryRow { industry: string; stock_count: number; ew_day_pct: number | null; amount: number | null }
export interface FlowArchiveDay {
  date: string;
  breadth: Map<string, FlowBreadthRow>;
  industries: FlowIndustryRow[];
  combinedMedian: number | null;
  /** Same-day quality rows exist (not yet necessarily complete). */
  auditedScopes: string[];
  /** Quality row is complete enough to use the archived Eastmoney returns. */
  validScopes: string[];
  unknownCount: number;
  unknownAmount: number | null;
}
const ARCHIVE_SCOPES = ["SSE_A","SZSE_A","BSE_TOTAL"] as const;
const UNKNOWN_INDUSTRIES = new Set(["", "未分类", "未知", "其它", "其他"]);
const flowUnknown = (v: unknown) => { const t = text(v)?.trim() ?? ""; return UNKNOWN_INDUSTRIES.has(t) ? "" : t; };
export function flowArchive(d: LegacyData, from: string, to: string): Map<string, FlowArchiveDay> {
  return cached(`flowArchive:${d.paths.root}:${from}:${to}:${d.cacheKey()}`, () => {
    const hasQuality = d.all(`SELECT 1 FROM sqlite_schema WHERE name='sina_flow_quality' AND type='table'`).length > 0;
    const hasStockFlow = d.all(`SELECT 1 FROM sqlite_schema WHERE name='stock_money_flow_daily' AND type='table'`).length > 0;
    if (!hasQuality || !hasStockFlow) return new Map();
    const quality = new Map(d.all(`SELECT trade_date,scope_id,traded_count FROM sina_flow_quality WHERE trade_date BETWEEN ? AND ?`,
      [from,to],"逐股资金质量审计").map(r => [key(r.trade_date,r.scope_id), num(r.traded_count)]));
    if (!quality.size) return new Map();
    const auditedDays = [...new Set([...quality.keys()].map(k => k.slice(0,10)))].sort();
    // Narrow per-day facts written by the close entry avoid the 6-day JS scan.
    // They are usable only while the stock rows' snapshot signatures match.
    const hasReview = d.all(`SELECT 1 FROM sqlite_schema WHERE name='vra_review_close' AND type='table'`).length > 0;
    const hasRevision = d.all(`SELECT 1 FROM sqlite_schema WHERE name='review_fact_revision' AND type='table'`).length > 0;
    const cachedByDay = new Map<string, FlowArchiveDay>();
    if (hasReview && hasRevision) {
      const expected = new Set(auditedDays);
      const revRows = hasReview ? d.all(`SELECT trade_date,version FROM review_fact_revision WHERE trade_date IN (${auditedDays.map(()=>"?").join(",")})`,
        auditedDays, "日事实修订号") : [];
      const revision = new Map(revRows.map(r => [String(r.trade_date), num(r.version)]));
      const cachedRows = d.all(`SELECT trade_date,payload FROM vra_review_close WHERE kind='flow_day' AND trade_date BETWEEN ? AND ?`,
        [from,to],"日事实缓存");
      for (const row of cachedRows) {
        const date = String(row.trade_date);
        if (!expected.has(date)) continue;
        try {
          const decoded = decodePayloadJson(row.payload);
          if (decoded === null) continue;
          const p = obj(decoded) as Record<string, unknown>;
          const rev = revision.get(date) ?? 0;
          if (num(p.schema) !== 1 || p.date !== date || num(p.revision) !== rev) continue;
          const breadth = new Map<string, FlowBreadthRow>();
          const dayScopes = [...quality.keys()].filter(k => k.slice(0,10) === date)
            .map(k => k.slice(11)).filter(scope => (ARCHIVE_SCOPES as readonly string[]).includes(scope));
          const rawBreadth = obj(p.breadth);
          if (!dayScopes.length || dayScopes.some(scope => !(scope in rawBreadth))) throw new Error("missing breadth scope");
          for (const [scope,v] of Object.entries(rawBreadth)) {
            const x = obj(v);
            const vals = ["covered","up","down","flat","median","above3","below3"].map(k=>num(x[k]));
            if (vals.some(v=>v===null)) throw new Error("bad breadth cache");
            breadth.set(scope,{date,scope,covered:vals[0]!,up:vals[1]!,down:vals[2]!,flat:vals[3]!,
              median_pct:vals[4]!,above3:vals[5]!,below3:vals[6]!});
          }
          if (!Array.isArray(p.industries)) throw new Error("bad industries cache");
          const industries: {industry:string;stock_count:number;ew_day_pct:number;amount:number}[] = [];
          for (const v of p.industries) {
            const x = obj(v); const industry = text(x.industry);
            const count=num(x.stock_count), amount=num(x.amount), ew=num(x.ew_day_pct);
            // A malformed industry row invalidates the whole day; do not
            // silently drop it and report a partial industry list as complete.
            if (!industry || count===null || amount===null || ew===null) throw new Error("bad industry row cache");
            industries.push({industry,stock_count:count,ew_day_pct:ew,amount});
          }
          const unknownCount = num(p.unknownCount);
          if (unknownCount === null) throw new Error("bad unknown cache");
          cachedByDay.set(date,{date,breadth,industries,combinedMedian:num(p.combinedMedian),
            auditedScopes:Array.isArray(p.auditedScopes)?p.auditedScopes.map(String):[],
            validScopes:Array.isArray(p.validScopes)?p.validScopes.map(String):[],
            unknownCount,unknownAmount:num(p.unknownAmount)});
        } catch { /* one bad cache row falls back per day */ }
      }
    }
    const fallbackDays = auditedDays.filter(dt => !cachedByDay.has(dt));
    if (!fallbackDays.length) return cachedByDay;
    const rows = d.all(`SELECT trade_date,scope_id,industry,return_pct,
        super_amount_minor,large_amount_minor,small_amount_minor,retail_amount_minor
      FROM stock_money_flow_daily WHERE trade_date IN (${fallbackDays.map(() => "?").join(",")}) AND scope_id IN ('SSE_A','SZSE_A','BSE_TOTAL')
      ORDER BY trade_date,scope_id,symbol`,fallbackDays,"逐股资金归档");
    const returns = new Map<string, number[]>();
    const industries = new Map<string, Map<string, { values: number[]; count: number; amount: number | null }>>();
    const unknown = new Map<string, { count: number; amount: number | null }>();
    const combined = new Map<string, number[]>();
    for (const r of rows) {
      const date = String(r.trade_date), scope = String(r.scope_id);
      const rate = num(r.return_pct);
      if (rate !== null) {
        const bucket = returns.get(key(date,scope)) ?? [];
        bucket.push(rate); returns.set(key(date,scope),bucket);
        if (scope === "SSE_A" || scope === "SZSE_A") {
          const all = combined.get(date) ?? [];
          all.push(rate); combined.set(date,all);
        }
      }
      const industry = flowUnknown(r.industry);
      const parts = [num(r.super_amount_minor),num(r.large_amount_minor),num(r.small_amount_minor),num(r.retail_amount_minor)];
      const rowAmount = parts.every(v => v !== null) ? parts.reduce<number>((s,v)=>s+v!,0) : null;
      if (scope !== "SSE_A" && scope !== "SZSE_A") continue;
      if (!industry) {
        const u = unknown.get(date) ?? { count: 0, amount: 0 };
        u.count++;
        u.amount = u.amount === null || rowAmount === null ? null : u.amount + rowAmount;
        unknown.set(date,u);
        continue;
      }
      const group = industries.get(date) ?? new Map<string, { values: number[]; count: number; amount: number | null }>();
      const item = group.get(industry) ?? { values: [], count: 0, amount: 0 };
      item.count++;
      if (rate !== null) item.values.push(rate);
      item.amount = item.amount === null || rowAmount === null ? null : item.amount + rowAmount;
      group.set(industry,item); industries.set(date,group);
    }
    const median = (values: number[]) => {
      const s = [...values].sort((a,b)=>a-b), m = Math.floor(s.length/2);
      return s.length ? (s.length % 2 ? s[m]! : (s[m-1]!+s[m]!)/2) : null;
    };
    const out = new Map<string, FlowArchiveDay>(cachedByDay);
    const dates = new Set([...returns.keys(),...industries.keys(),...unknown.keys()].map(k => k.slice(0,10)));
    for (const date of [...dates].sort()) {
      const breadth = new Map<string, FlowBreadthRow>();
      const auditedScopes: string[] = [], validScopes: string[] = [];
      for (const scope of ARCHIVE_SCOPES) {
        const q = quality.get(key(date,scope));
        if (q !== null && q !== undefined) auditedScopes.push(scope);
        const values = returns.get(key(date,scope)) ?? [];
        if (q !== null && q !== undefined && q > 0 && values.length <= q && values.length * 1000 >= q * 995) validScopes.push(scope);
        if (!validScopes.includes(scope) || !values.length) continue;
        const m = median(values);
        if (m === null) continue;
        breadth.set(scope,{ date,scope,covered:values.length,
          up:values.filter(v=>v>0).length,down:values.filter(v=>v<0).length,flat:values.filter(v=>v===0).length,
          median_pct:m,above3:values.filter(v=>v>3).length,below3:values.filter(v=>v<-3).length });
      }
      const items: FlowIndustryRow[] = [...(industries.get(date) ?? new Map<string,{values:number[];count:number;amount:number|null}>()).entries()].map(([industry,v]) =>
        ({ industry,stock_count:v.count,ew_day_pct:v.values.length ? v.values.reduce((s:number,x:number)=>s+x,0)/v.values.length : null,
          amount:v.amount===null?null:v.amount/100 }));
      const u = unknown.get(date) ?? { count:0, amount:0 };
      const bothValid = validScopes.includes("SSE_A") && validScopes.includes("SZSE_A");
      out.set(date,{ date,breadth,industries:items,combinedMedian:bothValid ? median(combined.get(date) ?? []) : null,
        auditedScopes,validScopes,unknownCount:u.count,unknownAmount:u.amount===null?null:u.amount/100 });
    }
    return out;
  });
}

export function marketFlows(d: LegacyData,from: string,to: string) {
  const funds = new Map(d.all(`SELECT * FROM market_money_flow_daily WHERE trade_date BETWEEN ? AND ? AND dimension IN ('national','market')`,[from,to],"市场四档资金").map(r=>[key(r.trade_date,r.scope_id),r]));
  for (const {date,payload} of closeSupplements(d,from,to,"funds")) {
    for (const scope of Object.values(SCOPE)) {
      const id = key(date,scope);
      if (funds.has(id)) continue;
      const totals = obj(payload[scope]);
      if (!Number.isSafeInteger(totals.net_minor)) continue;
      const row: Row = { trade_date:date, scope_id:scope, supplemental:1 };
      for (const [field,value] of Object.entries(totals)) if (typeof value === "number" && Number.isSafeInteger(value)) row[field] = value;
      funds.set(id,row);
    }
  }
  return funds;
}

export const CHANNELS = [["SH_NORTH","沪股通","CNY"],["SZ_NORTH","深股通","CNY"],["SH_SOUTH","港股通（沪）","HKD"],["SZ_SOUTH","港股通（深）","HKD"]] as const;
export function connectData(d: LegacyData,from: string,to: string) {
  const rows = d.all(`SELECT trade_date,channel,turnover_minor,buy_minor,sell_minor,net_buy_minor,buy_sell_status
    FROM connect_daily_analysis WHERE trade_date BETWEEN ? AND ? AND product_scope='channel_total'`,[from,to],"互联互通");
  const by=new Map(rows.map(r=>[key(r.trade_date,r.channel),r]));
  return (day: string) => CHANNELS.map(([channel,label,currency])=>{
    const r=by.get(key(day,channel));
    const buy_sell_status = currency === "CNY" && day >= "2024-08-19" ? "not_disclosed" as const :
      r?.buy_sell_status === "available" ? "available" as const : r?.buy_sell_status === "not_disclosed" ? "not_disclosed" as const : "missing" as const;
    return { channel,label,currency,turnover:yuan(r?.turnover_minor),buy:buy_sell_status === "available" ? yuan(r?.buy_minor) : null,
      sell:buy_sell_status === "available" ? yuan(r?.sell_minor) : null,net:buy_sell_status === "available" ? yuan(r?.net_buy_minor) : null,buy_sell_status };
  });
}
export const connectDay = (rows: ReturnType<ReturnType<typeof connectData>>) => ({
  north_turnover:sum(rows.slice(0,2).map(r=>r.turnover)),north_net:sum(rows.slice(0,2).map(r=>r.net)),
  south_turnover:sum(rows.slice(2).map(r=>r.turnover)),south_net:sum(rows.slice(2).map(r=>r.net)),
});
export function pearson(pairs: readonly (readonly [number,number])[]) {
  if (pairs.length < 2) return null;
  const x = pairs.reduce((s,p)=>s+p[0],0)/pairs.length, y = pairs.reduce((s,p)=>s+p[1],0)/pairs.length;
  let xy=0, xx=0, yy=0;
  for (const [a,b] of pairs) { const dx=a-x,dy=b-y; xy+=dx*dy; xx+=dx*dx; yy+=dy*dy; }
  return xx && yy ? Math.max(-1,Math.min(1,xy/Math.sqrt(xx*yy))) : null;
}
export const safeUrl = (v: unknown) => {
  const s=text(v);
  if (!s) return null;
  try { return ["http:","https:"].includes(new URL(s).protocol) ? s : null; } catch { return null; }
};

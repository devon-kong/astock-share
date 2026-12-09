import path from "node:path";
import fs from "node:fs";
import { createHash } from "node:crypto";
import { LegacyData, cached, change, choice, num, obj, pct, sum, text, yuan, type Row } from "./db.ts";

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
  return {
    measure: (day: string, scopes: string[], metric: "turnover"|"total_cap"|"float_cap") => sum(scopes.map(s => by.get(`${key(day,s)}/${metric}`) ?? null)),
    breadth: (day: string, scope: string) => breadth.get(key(day,scope)),
    upRatio: (day: string, market: Market) => {
      const rows = marketScopes(day,market).map(s => breadth.get(key(day,s)));
      return pct(sum(rows.map(r=>num(r?.up_count))),sum(rows.map(r=>num(r?.comparable_count))));
    },
  };
}

export interface Quote { date: string; open: number | null; high: number | null; low: number | null; close: number | null; prev_close: number | null }
function archivedQuotes(d: LegacyData, relative: string, sha: string) {
  return cached(`quote:${d.paths.root}:${relative}:${sha}`,() => {
    const out = new Map<string, Omit<Quote,"date"|"prev_close">>();
    try {
      const file = fs.realpathSync(path.resolve(d.paths.root,relative));
      const base = fs.realpathSync(path.join(d.paths.root,"data")) + path.sep;
      if (!file.startsWith(base)) return out;
      if (fs.statSync(file).size > 15_000_000) return out;
      const raw = fs.readFileSync(file);
      if (createHash("sha256").update(raw).digest("hex") !== sha) return out;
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
    try { return [{ date: String(row.trade_date), payload: obj(JSON.parse(String(row.payload))) }]; }
    catch { d.gap("收盘补充归档格式异常"); return []; }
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

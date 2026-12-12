import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import { LegacyData, closeIdleLegacyReaders } from "../src/finance/legacy/db.ts";
import { marginHistory, valuationHistory } from "../src/finance/legacy/review.ts";
import { repoRootFromHere, type ServiceContext } from "../src/service.ts";

const days = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08"];

function fact(day: string, payload: Record<string, unknown>) {
  return JSON.stringify({ schema: 1, kind: "margin_balance", date: day, ...payload });
}

function fixture(t: { after: (fn: () => void) => void }) {
  const dataRoot = fs.mkdtempSync(path.join(os.tmpdir(), "legacy-margin-"));
  const root = path.join(dataRoot, "market");
  fs.mkdirSync(path.join(root, "data", "raw", "daily-structure"), { recursive: true });
  fs.writeFileSync(path.join(root, "data", "calendar-unlocks.json"), "{}");
  fs.writeFileSync(path.join(root, "data", "event-source-coverage.json"), "{}");
  const sqlite = path.join(root, "data", "market.sqlite");
  const db = new DatabaseSync(sqlite);
  db.exec(`
    CREATE TABLE vra_review_close(trade_date TEXT, kind TEXT, payload TEXT, PRIMARY KEY(trade_date,kind));
    CREATE TABLE margin_flow_daily(scope_id TEXT, trade_date TEXT, buy_minor INTEGER, repay_minor INTEGER, net_minor INTEGER);
  `);
  const marginFacts = [
    ["2026-12-01", 1000],
    ["2026-12-02", 1002],
    ["2026-12-03", 1004],
    ["2026-12-07", 1008],
    ["2026-12-08", 1010],
  ] as const;
  for (const [day, balance] of marginFacts) {
    db.prepare("INSERT INTO vra_review_close VALUES(?,?,?)").run(day, "margin_balance", fact(day, {
      market: "CN", market_label: "全市场（沪深京）", unit: "CNY",
      balance, financing_balance: balance - 100, securities_balance: 100,
      financing_buy: 5000, financing_net_buy: 700, financing_float_pct: 2.5,
      source: "eastmoney", source_url: "https://example.test/margin",
      source_window: ["2025-11-28", "2026-12-09"], source_rows: 250,
      fetched_at: "2026-12-10T23:00:00+08:00", first_fetched_at: "2026-12-10T23:00:00+08:00",
      revision: 1, status: "observed", missing: [], data_digest: "x",
    }));
  }
  for (const [scope, net] of [["SSE", 500], ["SZSE", 150], ["BSE", 50]] as const) {
    // margin_flow_daily 以分存储;700 元 = 70000 分,与事实的 financing_net_buy 同口径。
    db.prepare("INSERT INTO margin_flow_daily VALUES(?,?,?,?,?)").run(scope, "2026-12-08", 500000, 500000 - net * 100, net * 100);
  }
  const valuations = [
    ["2026-12-07", 13.0, 3.0, 1.5, []],
    ["2026-12-08", 13.1, 3.1, null, ["treasury_10y"]],
  ] as const;
  for (const [day, pe, dy, y10, missing] of valuations) {
    db.prepare("INSERT INTO vra_review_close VALUES(?,?,?)").run(day, "index_valuation", JSON.stringify({
      schema: 1, kind: "index_valuation", date: day, market: "CN", market_label: "沪深300（跨沪深两市）",
      index_code: "000300", index_name: "沪深300", unit_pe: "倍", unit_yield: "%",
      pe_total: pe, pe_calculation: pe + 1, dividend_yield_total_percent: dy,
      dividend_yield_calculation_percent: dy - 0.3, treasury_10y_percent: y10,
      treasury_10y_date: y10 === null ? null : day,
      source: "csindex+chinabond", source_url: "https://example.test/valuation",
      source_window: ["2026-11-13", "2026-12-10"], source_rows: 20,
      fetched_at: "2026-12-10T23:00:00+08:00", first_fetched_at: "2026-12-10T23:00:00+08:00",
      revision: 1, status: missing.length ? "partial" : "observed", missing, data_digest: "v",
    }));
  }
  db.close();
  const previous = process.env.VRA_MARKET_ROOT;
  process.env.VRA_MARKET_ROOT = root;
  t.after(() => {
    closeIdleLegacyReaders();
    if (previous === undefined) delete process.env.VRA_MARKET_ROOT; else process.env.VRA_MARKET_ROOT = previous;
    fs.rmSync(dataRoot, { recursive: true, force: true });
  });
  const ctx: ServiceContext = { repoRoot: repoRootFromHere(), dataRoot, python: process.execPath, node: process.execPath };
  return new LegacyData(ctx);
}

test("historical margin uses archived balance, exact trading-day gaps and same-basis net", (t) => {
  const d = fixture(t);
  try {
    const m = marginHistory(d, "2026-12-08", days, 5);
    assert.equal(m.balance, 1010);
    assert.equal(m.net, 700);
    assert.equal(m.scopes, 3);
    assert.equal(m.chg5, 10);
    assert.equal(m.netBuy5, null, "缺 12-04 时近 5 日净买入不能拿 4 天凑");
    assert.deepEqual(m.series.map(x => x.date), days);
    assert.equal(m.series.find(x => x.date === "2026-12-04")?.balance, null);
    assert.equal(m.missing_days, 1);
    assert.equal(m.source_window?.[0], "2025-11-28");

    const missing = marginHistory(d, "2025-11-27", ["2025-11-27"], 0);
    assert.equal(missing.balance, null);
    assert.match(missing.note, /两融余额归档范围为（2025-11-28/);
  } finally { d.close(); }
});

test("retained national net does not block the same-day three-exchange net", (t) => {
  const d = fixture(t);
  try {
    const db = new DatabaseSync(d.paths.sqlite);
    const day = "2026-12-08";
    // margin_flow_daily 以分存储;三所合计 999 元 = 99900 分。
    db.prepare("UPDATE margin_flow_daily SET net_minor=? WHERE scope_id='SSE' AND trade_date=?").run(80000, day);
    db.prepare("UPDATE margin_flow_daily SET net_minor=? WHERE scope_id='SZSE' AND trade_date=?").run(14900, day);
    const row = db.prepare("SELECT payload FROM vra_review_close WHERE trade_date=? AND kind='margin_balance'").get(day) as { payload: string };
    const payload = JSON.parse(row.payload) as Record<string, unknown>;
    payload.status = "partial";
    payload.metric_states = {
      ...(payload.metric_states as Record<string, unknown> | undefined),
      financing_net_buy: "retained",
    };
    payload.metrics = {
      ...(payload.metrics as Record<string, unknown> | undefined),
      financing_net_buy: {
        value: 700, state: "retained", revision: 1, observed_at: "2026-12-10T23:00:00+08:00",
        last_attempt: { at: "2026-12-11T09:00:00+08:00", day: "2026-12-11", state: "failed", error: "margin timeout" },
      },
    };
    payload.retained_metrics = ["financing_net_buy"];
    payload.errors = { financing_net_buy: "margin timeout" };
    db.prepare("UPDATE vra_review_close SET payload=? WHERE trade_date=? AND kind='margin_balance'")
      .run(JSON.stringify(payload), day);
    db.close();
    const m = marginHistory(d, day, days, 5);
    assert.equal(m.net, 999);
    assert.equal(m.status, "partial");
    assert.equal(m.metric_states?.financing_net_buy, "retained");
    assert.match(m.note, /margin timeout/);
    assert.match(m.note, /沿用同日上次成功值/);
    const db2=new DatabaseSync(d.paths.sqlite);
    db2.prepare("DELETE FROM margin_flow_daily WHERE trade_date=? AND scope_id='BSE'").run(day);
    db2.close();
    const fallback=marginHistory(d,day,days,5);
    assert.equal(fallback.net,700);assert.equal(fallback.flow_sources.net,"retained_national");
    assert.equal(fallback.series.at(-1)?.netBuy,700);assert.match(fallback.net_note,/沿用同日上次成功值/);
  } finally { d.close(); }
});

test("retained same-day 10Y keeps its value and surfaces the failed attempt", (t) => {
  const d = fixture(t);
  try {
    const db = new DatabaseSync(d.paths.sqlite);
    const day = "2026-12-08";
    const row = db.prepare("SELECT payload FROM vra_review_close WHERE trade_date=? AND kind='index_valuation'").get(day) as { payload: string };
    const payload = JSON.parse(row.payload) as Record<string, unknown>;
    payload.treasury_10y_percent = 1.6;
    payload.treasury_10y_date = day;
    payload.status = "partial";
    payload.revision = 2;
    payload.metric_states = { ...(payload.metric_states as Record<string, unknown> | undefined), treasury_10y_percent: "retained" };
    payload.metrics = {
      ...(payload.metrics as Record<string, unknown> | undefined),
      treasury_10y_percent: {
        value: 1.6, state: "retained", revision: 1, observed_at: "2026-12-10T23:00:02+08:00",
        source: "chinabond", source_refs: [{ raw_ref: "raw/bond-old" }],
        last_attempt: { at: "2026-12-11T09:00:00+08:00", day: "2026-12-11", state: "failed", error: "TimeoutError: bond" },
      },
    };
    payload.retained_metrics = ["treasury_10y_percent"];
    payload.errors = { treasury_10y_percent: "TimeoutError: bond" };
    db.prepare("UPDATE vra_review_close SET payload=? WHERE trade_date=? AND kind='index_valuation'")
      .run(JSON.stringify(payload), day);
    db.close();
    const v = valuationHistory(d, day, days, 5);
    assert.equal(v.y10, 1.6);
    assert.equal(v.status, "partial");
    assert.equal(v.metric_states?.treasury_10y_percent, "retained");
    assert.equal(v.errors?.treasury_10y_percent, "TimeoutError: bond");
    assert.match(v.note, /TimeoutError: bond/);
    assert.match(v.note, /沿用同日上次成功值/);
  } finally { d.close(); }
});

test("historical CSI300 valuation matches only the same day and leaves missing 10Y null", (t) => {
  const d = fixture(t);
  try {
    const v = valuationHistory(d, "2026-12-08", days, 5);
    assert.equal(v.pe, 13.1);
    assert.equal(v.dy, 3.1);
    assert.equal(v.y10, null);
    assert.equal(v.dySpread, null);
    assert.equal(v.ey, 7.63);
    assert.equal(v.status, "partial");
    assert.deepEqual(v.missing, ["treasury_10y_percent"]);
    assert.equal(v.series.length, days.length);
    assert.equal(v.series.find(x => x.date === "2026-12-08")?.pe, 13.1);

    const older = valuationHistory(d, "2026-11-12", ["2026-11-12"], 0);
    assert.equal(older.pe, null);
    assert.match(older.note, /早于该窗口/);
  } finally { d.close(); }
});

test("national flow requires all three unique correct exchanges per field, with same-day national fallback", (t) => {
  const d = fixture(t);
  const day = days.at(-1)!;
  const db = new DatabaseSync(d.paths.sqlite);
  try {
    const row = db.prepare("SELECT payload FROM vra_review_close WHERE trade_date=? AND kind='margin_balance'").get(day) as {payload:string};
    const replace = (rows: unknown[][], national = false) => {
      db.prepare("DELETE FROM margin_flow_daily WHERE trade_date=?").run(day);
      for (const [scope,buy,repay,net] of rows) db.prepare("INSERT INTO margin_flow_daily VALUES(?,?,?,?,?)").run(scope as string,day,buy as number|null,repay as number|null,net as number|null);
      db.prepare("DELETE FROM vra_review_close WHERE trade_date=? AND kind='margin_balance'").run(day);
      if(national) db.prepare("INSERT INTO vra_review_close VALUES(?,?,?)").run(day,"margin_balance",row.payload);
      return marginHistory(d,day,days,5);
    };
    const all = [["SSE",100,0,100],["SZSE",100,0,100],["BSE",100,0,100]];
    for(const rows of [[], all.slice(0,1),all.slice(0,2),[...all,all[0]!],[...all.slice(0,2),["UNKNOWN",100,0,100]],[...all,["UNKNOWN",100,0,100]]]) {
      const m=replace(rows);
      assert.equal(m.net,null,JSON.stringify(rows)); assert.equal(m.buy,null); assert.equal(m.repay,null);
      assert.equal(m.series.at(-1)?.netBuy,null); assert.match(m.note,/缺|重复|未知/);
    }
    const zero=replace([["SSE",0,0,0],["SZSE",0,0,0],["BSE",0,0,0]]);
    assert.equal(zero.net,0);assert.equal(zero.buy,0);assert.equal(zero.repay,0);assert.equal(zero.series.at(-1)?.netBuy,0);
    const partial=replace([["SSE",100,null,100],["SZSE",null,0,100],["BSE",100,0,100]]);
    assert.equal(partial.net,3);assert.equal(partial.buy,null);assert.equal(partial.repay,null);assert.equal(partial.series.at(-1)?.netBuy,3);
    const partialNational=replace([["SSE",100,null,100],["SZSE",null,0,100],["BSE",100,0,100]],true);
    assert.equal(partialNational.buy,5000);assert.equal(partialNational.repay,null);assert.equal(partialNational.net,null);
    assert.deepEqual(partialNational.flow_sources,{buy:"national",repay:"missing",net:"conflict"});
    const fallback=replace(all.slice(0,1),true);
    assert.equal(fallback.net,700);assert.equal(fallback.buy,5000);assert.equal(fallback.repay,null);
    assert.deepEqual(fallback.flow_sources,{buy:"national",repay:"missing",net:"national"});
    assert.deepEqual(fallback.flow_coverage,{buy:1,repay:1,net:1});
    assert.equal(fallback.series.at(-1)?.netBuy,700);assert.match(fallback.note,/全国汇总/);assert.match(fallback.note,/缺/);
    const conflict=replace(all,true);
    assert.equal(conflict.net,null);assert.equal(conflict.buy,null);assert.equal(conflict.repay,0);assert.equal(conflict.series.at(-1)?.netBuy,null);
    assert.match(conflict.note,/不一致/);
    assert.equal(conflict.financingBuy,null,"同一最终买入字段不能同时暴露冲突的金额");
    const p=JSON.parse(row.payload);
    db.prepare("UPDATE vra_review_close SET payload=? WHERE trade_date=? AND kind='margin_balance'").run(JSON.stringify({...p,source:"unknown"}),day);
    db.prepare("DELETE FROM margin_flow_daily WHERE trade_date=? AND scope_id!='SSE'").run(day);
    assert.equal(marginHistory(d,day,days,5).net,null,"未知全国来源不得回退");
  } finally { db.close(); d.close(); }
});

test("bounded fact and flow reads reflect WAL revisions and replacement database", (t) => {
  const d=fixture(t); const day=days.at(-1)!;
  const db=new DatabaseSync(d.paths.sqlite);
  try {
    db.exec("PRAGMA journal_mode=WAL");
    assert.equal(marginHistory(d,day,days,5).net,700);
    db.prepare("DELETE FROM margin_flow_daily WHERE trade_date=? AND scope_id='BSE'").run(day);
    const p=JSON.parse((db.prepare("SELECT payload FROM vra_review_close WHERE trade_date=? AND kind='margin_balance'").get(day) as {payload:string}).payload);
    db.prepare("UPDATE vra_review_close SET payload=? WHERE trade_date=? AND kind='margin_balance'").run(JSON.stringify({...p,financing_net_buy:800,revision:2,source_window:["2025-12-01","2026-12-10"]}),day);
    const revised=marginHistory(d,day,days,5);
    assert.equal(revised.net,800);assert.equal(revised.series.at(-1)?.netBuy,800);
    assert.deepEqual(revised.source_window,["2025-12-01","2026-12-10"]);
    db.exec("PRAGMA wal_checkpoint(TRUNCATE)");
  } finally {db.close();d.close();closeIdleLegacyReaders();}
  const replacement=d.paths.sqlite+".next";
  fs.copyFileSync(d.paths.sqlite,replacement);
  const next=new DatabaseSync(replacement);
  const p=JSON.parse((next.prepare("SELECT payload FROM vra_review_close WHERE trade_date=? AND kind='margin_balance'").get(day) as {payload:string}).payload);
  next.prepare("UPDATE vra_review_close SET payload=? WHERE trade_date=? AND kind='margin_balance'").run(JSON.stringify({...p,financing_net_buy:900,revision:3}),day);
  next.exec("PRAGMA wal_checkpoint(TRUNCATE)");next.close();fs.renameSync(replacement,d.paths.sqlite);
  const reopened=new LegacyData(d.ctx);
  try {assert.equal(marginHistory(reopened,day,days,5).net,900);} finally {reopened.close();}
});

test("historical sequence and five-session total use the same per-date conflict/fallback resolver", (t) => {
  const d=fixture(t), db=new DatabaseSync(d.paths.sqlite);
  const day=days.at(-1)!, prior="2026-12-04";
  try {
    const p=JSON.parse((db.prepare("SELECT payload FROM vra_review_close WHERE trade_date=? AND kind='margin_balance'").get(day) as {payload:string}).payload);
    db.prepare("INSERT INTO vra_review_close VALUES(?,?,?)").run(prior,"margin_balance",JSON.stringify({...p,date:prior,financing_net_buy:700}));
    assert.equal(marginHistory(d,day,days,5).netBuy5,3500);
    for(const scope of ["SSE","SZSE","BSE"]) db.prepare("INSERT INTO margin_flow_daily VALUES(?,?,?,?,?)").run(scope,prior,100,0,100);
    const conflict=marginHistory(d,day,days,5);
    assert.equal(conflict.net,700);assert.equal(conflict.series.find(x=>x.date===prior)?.netBuy,null);assert.equal(conflict.netBuy5,null);
    db.prepare("DELETE FROM margin_flow_daily WHERE trade_date=? AND scope_id='BSE'").run(prior);
    const repaired=marginHistory(d,day,days,5);
    assert.equal(repaired.series.find(x=>x.date===prior)?.netBuy,700);assert.equal(repaired.netBuy5,3500);
  } finally {db.close();d.close();}
});

test("history reads only the session window and independently selects latest rolling source window", (t) => {
  const d=fixture(t); const db=new DatabaseSync(d.paths.sqlite);
  try {
    const day=days.at(-1)!;
    const row=db.prepare("SELECT payload FROM vra_review_close WHERE trade_date=? AND kind='margin_balance'").get(day) as {payload:string};
    const p=JSON.parse(row.payload);
    db.prepare("UPDATE vra_review_close SET payload=? WHERE trade_date=? AND kind='margin_balance'").run(JSON.stringify({...p,source_window:["2025-12-01","2026-12-10"]}),day);
    db.prepare("INSERT INTO vra_review_close VALUES(?,?,?)").run("2000-01-01","margin_balance","not JSON");
    const m=marginHistory(d,"2026-12-01",days,0);
    assert.deepEqual(m.source_window,["2025-12-01","2026-12-10"]);
    assert.deepEqual(m.series.map(x=>x.date),["2026-12-01"]);
    assert.equal(d.gaps.includes("收盘补充归档格式异常"),false,"窗口外坏行不能被反序列化");
  } finally { db.close();d.close(); }
});

test("valuationHistory exposes csindex_perf_fallback without conflating with csindex_xls", (t) => {
  const d=fixture(t); const db=new DatabaseSync(d.paths.sqlite);
  try {
    const xlsDay = days.at(-1)!;
    const perfDay = "2026-12-01";
    db.prepare("INSERT OR REPLACE INTO vra_review_close VALUES(?,?,?)").run(
      perfDay,
      "index_valuation",
      JSON.stringify({
        schema: 2, kind: "index_valuation", date: perfDay,
        pe_total: null, pe_calculation: null,
        dividend_yield_total_percent: null, dividend_yield_calculation_percent: null,
        pe_perf_ttm: 13.10, dividend_yield_tri_1y_percent: 2.38,
        treasury_10y_percent: 1.72, treasury_10y_date: perfDay,
        status: "partial",
      }),
    );
    const vPerf = valuationHistory(d, perfDay, days, 0);
    assert.equal(vPerf.pe, null, "pe must stay null when XLS is absent");
    assert.equal(vPerf.dy, null, "dy must stay null when XLS is absent");
    assert.equal(vPerf.pe_fallback, 13.10);
    assert.equal(vPerf.dy_fallback, 2.38);
    assert.equal(vPerf.valuation_caliber, "csindex_perf_fallback");
    assert.equal(vPerf.y10, 1.72);

    const vXls = valuationHistory(d, xlsDay, days, 5);
    assert.equal(vXls.valuation_caliber, "csindex_xls");
    assert.ok(vXls.pe !== null);
  } finally { db.close(); d.close(); }
});

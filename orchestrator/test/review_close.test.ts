import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { readCloseIndustry, readReviewClose, saveReviewClose, waitForCloseFacts } from "../src/finance/review_snapshot.ts";
import { decodePayloadJson } from "../src/finance/legacy/payload_codec.ts";
import type { PageResult, ServiceContext } from "../src/service.ts";

test("收盘数据包按上海交易日复用，隔日、盘中和整块丢失的刷新不污染原快照", t => {
  const dataRoot = fs.mkdtempSync(path.join(os.tmpdir(), "review-close-"));
  t.after(() => fs.rmSync(dataRoot, { recursive: true, force: true }));
  const ctx: ServiceContext = { repoRoot: dataRoot, dataRoot, python: "python3", node: process.execPath };
  const at = (iso: string) => new Date(iso + "+08:00");
  const before = at("2026-12-09T15:34:59"), after = at("2026-12-09T15:40:01");
  const page: PageResult = { query: "review", title: "每日复盘", intent: "review",
    context: { review_date: "2026-12-09", session_phase: "post_close", is_today_trading_day: true },
    blocks: [{ id: "breadth", title: "市场宽度", status: "partial" }, { id: "indices", title: "指数", status: "ok" }],
    oldest_fetched_at: null, mixed_ages: false };
  saveReviewClose(ctx, page, before);
  assert.equal(readReviewClose(ctx, after), null);
  saveReviewClose(ctx, page, after);
  assert.deepEqual(readReviewClose(ctx, after)?.page, page);
  assert.equal(readReviewClose(ctx, before), null);
  assert.equal(readReviewClose(ctx, at("2026-12-10T15:40:01")), null);
  const partial = { ...page, blocks: page.blocks.slice(1) };
  saveReviewClose(ctx, partial, after);
  saveReviewClose(ctx, { ...page, context: { ...page.context, session_phase: "trading" } }, after);
  saveReviewClose(ctx, { ...page, context: { ...page.context, review_date: "2026-12-08" } }, after);
  assert.deepEqual(readReviewClose(ctx, after)?.page, page);
  const board = { id: "board_flow", title: "行业", status: "ok" as const, envelope: { evidence: [{ period: "2026-12-09" }] } };
  saveReviewClose(ctx, { ...page, blocks: [...page.blocks, board] }, after);
  assert.deepEqual(readCloseIndustry(ctx, "2026-12-09", after), board);
  assert.equal(readCloseIndustry(ctx, "2026-12-08", after), null);
  const mixed = { ...board, envelope: { evidence: [{ period: "2026-12-08" }, { period: "2026-12-09" }] } };
  saveReviewClose(ctx, { ...page, blocks: [...page.blocks, mixed] }, after);
  assert.equal(readCloseIndustry(ctx, "2026-12-09", after), null);
});

test("收盘保存入口把两个交易日压缩成事实，旧包/不完整包不抹掉已有字段", async t => {
  const dataRoot = fs.mkdtempSync(path.join(os.tmpdir(), "review-facts-"));
  t.after(() => fs.rmSync(dataRoot, { recursive: true, force: true }));
  const repoRoot = path.resolve(import.meta.dirname, "../..");
  const marketRoot = path.join(dataRoot, "market");
  fs.mkdirSync(path.join(marketRoot, "data"), { recursive: true });
  const { DatabaseSync } = await import("node:sqlite");
  const db = new DatabaseSync(path.join(marketRoot, "data", "market.sqlite"));
  db.exec("CREATE TABLE vra_review_close(trade_date,kind,payload,PRIMARY KEY(trade_date,kind)) WITHOUT ROWID");
  db.exec("CREATE TABLE stock_money_flow_daily(trade_date,symbol,scope_id,industry,return_pct,super_amount_minor,large_amount_minor,small_amount_minor,retail_amount_minor,snapshot_id,close_snapshot_id)");
  db.exec("CREATE TABLE sina_flow_quality(trade_date,scope_id,traded_count)");
  db.exec("INSERT INTO stock_money_flow_daily VALUES('2026-12-09','sh600001','SSE_A','测试',1.0,100,100,100,100,1,NULL),('2026-12-09','sz000001','SZSE_A','测试',-1.0,100,100,100,100,1,NULL),('2026-12-10','sh600001','SSE_A','测试',2.0,100,100,100,100,1,NULL),('2026-12-10','sz000001','SZSE_A','测试',-2.0,100,100,100,100,1,NULL)");
  db.exec("INSERT INTO sina_flow_quality VALUES('2026-12-09','SSE_A',1),('2026-12-09','SZSE_A',1),('2026-12-10','SSE_A',1),('2026-12-10','SZSE_A',1)");
  db.close();
  const ctx: ServiceContext = { repoRoot, dataRoot, python: path.join(repoRoot, "runtime/python/bin/python3"), node: process.execPath };
  const at = (iso: string) => new Date(iso + "+08:00");
  const ev = (fields: Record<string, unknown>, period: string) => ({ evidence: Object.entries(fields).map(([field, value]) => ({ field, value, period })) });
  const page = (day: string, dragon = true): PageResult => ({
    query: "review", title: "每日复盘", intent: "review",
    context: { review_date: day, session_phase: "post_close", is_today_trading_day: true },
    blocks: [
      { id: "sentiment", title: "情绪", status: "ok", envelope: ev({ limit_up_count: 53, break_board_count: 21, limit_down_count: 7 }, day) },
      { id: "zt_pool", title: "涨停池", status: "ok", envelope: { evidence: [{ field: "limit_up_pool_count", value: 53, period: day }, ...Array.from({ length: 53 }, () => ({ field: "pool_limit_days", value: 1, period: day }))], extra: { date: day } } },
      { id: "yzt", title: "昨日涨停", status: "ok", envelope: { evidence: [{ field: "yesterday_limit_up_pool_count", value: 2, period: day }, { field: "pool_change_pct", value: 1.2, period: day }, { field: "pool_change_pct", value: 0.4, period: day }] } },
      ...(dragon ? [{ id: "dragon", title: "龙虎榜", status: "ok" as const, envelope: ev({ dragon_tiger_market_count: 69, dragon_tiger_market_stocks: 59 }, day) }] : []),
    ],
    oldest_fetched_at: null, mixed_ages: false,
  });
  saveReviewClose(ctx, page("2026-12-09"), at("2026-12-09T15:40:01"));
  saveReviewClose(ctx, { ...page("2026-12-09", false), blocks: page("2026-12-09", false).blocks.map(b => b.id === "dragon" ? b : b) }, at("2026-12-09T15:41:01"));
  saveReviewClose(ctx, page("2026-12-10"), at("2026-12-10T15:40:01"));
  await waitForCloseFacts();
  const db2 = new DatabaseSync(path.join(marketRoot, "data", "market.sqlite"));
  const rows = db2.prepare("SELECT trade_date,payload FROM vra_review_close WHERE kind='shortline_facts' ORDER BY trade_date").all() as { trade_date: string; payload: unknown }[];
  db2.close();
  assert.deepEqual(rows.map(r => r.trade_date), ["2026-12-09", "2026-12-10"]);
  const first = decodePayloadJson<Record<string, unknown>>(rows[0]!.payload)!;
  assert.equal(first.dragon_rows, 69);
  assert.equal(first.dragon_stocks, 59);
  assert.equal(first.limit_up, 53);
  assert.equal(first.money_effect_avg_ret, 0.8);
  assert.equal(decodePayloadJson<Record<string, unknown>>(rows[1]!.payload)!.limit_up, 53);
  const db3 = new DatabaseSync(path.join(marketRoot, "data", "market.sqlite"));
  const flowRows = db3.prepare("SELECT trade_date FROM vra_review_close WHERE kind='flow_day' ORDER BY trade_date").all() as { trade_date: string }[];
  db3.close();
  assert.deepEqual(flowRows.map(r => r.trade_date), ["2026-12-09", "2026-12-10"]);
  const day = "2026-12-11";
  const mixed = page(day);
  mixed.blocks = mixed.blocks.map(b => b.id === "sentiment" ? {...b,status:"failed"}
    : b.id === "zt_pool" ? {...b,envelope:{...b.envelope,extra:{date:"2026-12-10"}}}
    : b.id === "dragon" ? {...b,envelope:ev({dragon_tiger_market_count:0,dragon_tiger_market_stocks:0},day)}
    : b);
  saveReviewClose(ctx,mixed,at(day+"T15:40:00"));
  await waitForCloseFacts();
  const db4 = new DatabaseSync(path.join(marketRoot,"data","market.sqlite"));
  const independent = decodePayloadJson<Record<string, unknown>>(db4.prepare("SELECT payload FROM vra_review_close WHERE trade_date=? AND kind='shortline_facts'").get(day)?.payload)!;
  db4.close();
  assert.equal(independent.limit_up,null);
  assert.equal(independent.dragon_rows,0);
  assert.equal(independent.money_effect_avg_ret,0.8);

});

test("事实写入失败保留按日输入并在下一交易日收盘重试", async t => {
  const dataRoot = fs.mkdtempSync(path.join(os.tmpdir(), "review-facts-retry-"));
  t.after(() => fs.rmSync(dataRoot, { recursive: true, force: true }));
  const repoRoot = path.resolve(import.meta.dirname, "../..");
  const marketRoot = path.join(dataRoot, "market");
  fs.mkdirSync(path.join(marketRoot, "data"), { recursive: true });
  const { DatabaseSync } = await import("node:sqlite");
  const db = new DatabaseSync(path.join(marketRoot, "data", "market.sqlite"));
  db.exec("CREATE TABLE vra_review_close(trade_date,kind,payload,PRIMARY KEY(trade_date,kind)) WITHOUT ROWID");
  db.exec("CREATE TABLE stock_money_flow_daily(trade_date,symbol,scope_id,industry,return_pct,super_amount_minor,large_amount_minor,small_amount_minor,retail_amount_minor,snapshot_id,close_snapshot_id)");
  db.exec("CREATE TABLE sina_flow_quality(trade_date,scope_id,traded_count)");
  db.exec("INSERT INTO stock_money_flow_daily VALUES('2026-12-09','sh600001','SSE_A','测试',1.0,100,100,100,100,1,NULL),('2026-12-09','sz000001','SZSE_A','测试',-1.0,100,100,100,100,1,NULL)");
  db.exec("INSERT INTO sina_flow_quality VALUES('2026-12-09','SSE_A',1),('2026-12-09','SZSE_A',1)");
  db.close();
  const ctx: ServiceContext = { repoRoot, dataRoot, python: "/bin/false", node: process.execPath };
  const day = "2026-12-09";
  const ev = (fields: [string, unknown][]) => ({ evidence: fields.map(([field, value]) => ({ field, value, period: day })) });
  const page: PageResult = { query: "review", title: "每日复盘", intent: "review",
    context: { review_date: day, session_phase: "post_close", is_today_trading_day: true },
    blocks: [
      { id: "sentiment", title: "情绪", status: "ok", envelope: ev([["limit_up_count", 1],["break_board_count", 0],["limit_down_count", 0]]) },
      { id: "zt_pool", title: "涨停池", status: "ok", envelope: { ...ev([["limit_up_pool_count", 1],["pool_limit_days", 1]]), extra: { date: day } } },
      { id: "yzt", title: "昨日涨停", status: "ok", envelope: ev([["yesterday_limit_up_pool_count", 1]]) },
    ], oldest_fetched_at: null, mixed_ages: false };
  saveReviewClose(ctx, page, new Date(day + "T15:40:01+08:00"));
  await waitForCloseFacts();
  const pending = path.join(dataRoot, "shortline", "facts-pending", "2026-12-09.json");
  assert.equal(fs.existsSync(pending), true);
  ctx.python = path.join(repoRoot, "runtime/python/bin/python3");
  const nextPage: PageResult = { ...page, context: { ...page.context, review_date: "2026-12-10" } };
  saveReviewClose(ctx, nextPage, new Date("2026-12-10T15:40:01+08:00"));
  await waitForCloseFacts();
  assert.equal(fs.existsSync(pending), false);
  const db2 = new DatabaseSync(path.join(marketRoot, "data", "market.sqlite"));
  assert.equal((db2.prepare("SELECT count(*) n FROM vra_review_close WHERE trade_date=? AND kind='shortline_facts'").get(day) as { n: number }).n, 1);
  db2.close();
});

test("事实写入遇到 SQLite 写锁时保留待办，释放锁后同收盘日重试成功", async t => {
  const dataRoot = fs.mkdtempSync(path.join(os.tmpdir(), "review-facts-lock-"));
  t.after(() => fs.rmSync(dataRoot, { recursive: true, force: true }));
  const repoRoot = path.resolve(import.meta.dirname, "../..");
  const marketRoot = path.join(dataRoot, "market");
  fs.mkdirSync(path.join(marketRoot, "data"), { recursive: true });
  const { DatabaseSync } = await import("node:sqlite");
  const dbPath = path.join(marketRoot, "data", "market.sqlite");
  const db = new DatabaseSync(dbPath);
  db.exec("CREATE TABLE vra_review_close(trade_date,kind,payload,PRIMARY KEY(trade_date,kind)) WITHOUT ROWID");
  db.exec("CREATE TABLE stock_money_flow_daily(trade_date,symbol,scope_id,industry,return_pct,super_amount_minor,large_amount_minor,small_amount_minor,retail_amount_minor,snapshot_id,close_snapshot_id)");
  db.exec("CREATE TABLE sina_flow_quality(trade_date,scope_id,traded_count)");
  db.exec("INSERT INTO stock_money_flow_daily VALUES('2026-12-09','sh600001','SSE_A','测试',1.0,100,100,100,100,1,NULL),('2026-12-09','sz000001','SZSE_A','测试',-1.0,100,100,100,100,1,NULL)");
  db.exec("INSERT INTO sina_flow_quality VALUES('2026-12-09','SSE_A',1),('2026-12-09','SZSE_A',1)");
  const lock = new DatabaseSync(dbPath);
  lock.exec("BEGIN IMMEDIATE");
  db.close();
  const ctx: ServiceContext = { repoRoot, dataRoot, python: path.join(repoRoot, "runtime/python/bin/python3"), node: process.execPath };
  const day = "2026-12-09";
  const ev = (fields: [string, unknown][]) => ({ evidence: fields.map(([field, value]) => ({ field, value, period: day })) });
  const page: PageResult = { query: "review", title: "每日复盘", intent: "review",
    context: { review_date: day, session_phase: "post_close", is_today_trading_day: true },
    blocks: [
      { id: "sentiment", title: "情绪", status: "ok", envelope: ev([["limit_up_count", 1],["break_board_count", 0],["limit_down_count", 0]]) },
      { id: "zt_pool", title: "涨停池", status: "ok", envelope: { ...ev([["limit_up_pool_count", 1],["pool_limit_days", 1]]), extra: { date: day } } },
      { id: "yzt", title: "昨日涨停", status: "ok", envelope: ev([["yesterday_limit_up_pool_count", 1]]) },
    ], oldest_fetched_at: null, mixed_ages: false };
  const old = process.env.VRA_FACTS_BUSY_TIMEOUT;
  process.env.VRA_FACTS_BUSY_TIMEOUT = "100";
  try {
    saveReviewClose(ctx, page, new Date(day + "T15:40:01+08:00"));
    await waitForCloseFacts();
    assert.equal(fs.existsSync(path.join(dataRoot, "shortline", "facts-pending", "2026-12-09.json")), true);
    lock.exec("COMMIT");
    lock.close();
    saveReviewClose(ctx, page, new Date(day + "T15:41:01+08:00"));
    await waitForCloseFacts();
    assert.equal(fs.existsSync(path.join(dataRoot, "shortline", "facts-pending", "2026-12-09.json")), false);
  } finally {
    if (old === undefined) delete process.env.VRA_FACTS_BUSY_TIMEOUT; else process.env.VRA_FACTS_BUSY_TIMEOUT = old;
    try { lock.close(); } catch { /* already */ }
  }
});

test("混日期的 zt extra.date 不写收盘包也不伪造事实输入", async t => {
  const dataRoot = fs.mkdtempSync(path.join(os.tmpdir(), "review-mixed-date-"));
  t.after(() => fs.rmSync(dataRoot, { recursive: true, force: true }));
  const ctx: ServiceContext = { repoRoot: path.resolve(import.meta.dirname, "../.."), dataRoot,
    python: path.join(path.resolve(import.meta.dirname, "../.."), "runtime/python/bin/python3"), node: process.execPath };
  const day = "2026-12-09";
  const page: PageResult = { query: "review", title: "每日复盘", intent: "review",
    context: { review_date: day, session_phase: "post_close", is_today_trading_day: true },
    blocks: [
      { id: "sentiment", title: "情绪", status: "ok", envelope: { evidence: [{ field: "limit_up_count", value: 1, period: day }] } },
      { id: "zt_pool", title: "涨停池", status: "ok", envelope: { evidence: [{ field: "limit_up_pool_count", value: 1, period: day }], extra: { date: "2026-12-08" } } },
      { id: "yzt", title: "昨日涨停", status: "ok", envelope: { evidence: [{ field: "yesterday_limit_up_pool_count", value: 1, period: day }] } },
    ], oldest_fetched_at: null, mixed_ages: false };
  saveReviewClose(ctx, page, new Date(day + "T15:40:01+08:00"));
  assert.equal(fs.existsSync(path.join(dataRoot, "shortline", "review-close.json")), false);
  assert.equal(fs.existsSync(path.join(dataRoot, "shortline", "facts-pending", `${day}.json`)), false);
});

test("同日已有任务在途时新包入持久队列，完成后处理最新版", async t => {
  const dataRoot = fs.mkdtempSync(path.join(os.tmpdir(), "review-inflight-"));
  t.after(() => fs.rmSync(dataRoot, { recursive: true, force: true }));
  const repoRoot = path.resolve(import.meta.dirname, "../..");
  const marketRoot = path.join(dataRoot, "market");
  fs.mkdirSync(path.join(marketRoot, "data"), { recursive: true });
  const { DatabaseSync } = await import("node:sqlite");
  const dbPath = path.join(marketRoot, "data", "market.sqlite");
  const db = new DatabaseSync(dbPath);
  db.exec("CREATE TABLE vra_review_close(trade_date,kind,payload,PRIMARY KEY(trade_date,kind)) WITHOUT ROWID");
  db.exec("CREATE TABLE stock_money_flow_daily(trade_date,symbol,scope_id,industry,return_pct,super_amount_minor,large_amount_minor,small_amount_minor,retail_amount_minor,snapshot_id,close_snapshot_id)");
  db.exec("CREATE TABLE sina_flow_quality(trade_date,scope_id,traded_count)");
  db.exec("INSERT INTO stock_money_flow_daily VALUES('2026-12-09','sh600001','SSE_A','测试',1.0,100,100,100,100,1,NULL),('2026-12-09','sz000001','SZSE_A','测试',-1.0,100,100,100,100,1,NULL)");
  db.exec("INSERT INTO sina_flow_quality VALUES('2026-12-09','SSE_A',1),('2026-12-09','SZSE_A',1)");
  db.close();
  const realPython = path.join(repoRoot, "runtime/python/bin/python3");
  const wrapper = path.join(dataRoot, "slow-python.sh");
  fs.writeFileSync(wrapper, `#!/bin/sh\nsleep 0.3\nexec "${realPython}" "$@"\n`);
  fs.chmodSync(wrapper, 0o755);
  const ctx: ServiceContext = { repoRoot, dataRoot, python: wrapper, node: process.execPath };
  const day = "2026-12-09";
  const mkPage = (n: number): PageResult => ({ query: "review", title: "每日复盘", intent: "review",
    context: { review_date: day, session_phase: "post_close", is_today_trading_day: true },
    blocks: [
      { id: "sentiment", title: "情绪", status: "ok", envelope: { evidence: [
        { field: "limit_up_count", value: n, period: day }, { field: "break_board_count", value: 0, period: day }, { field: "limit_down_count", value: 0, period: day }] } },
      { id: "zt_pool", title: "涨停池", status: "ok", envelope: { evidence: [
        { field: "limit_up_pool_count", value: n, period: day },
        ...Array.from({ length: n }, () => ({ field: "pool_limit_days", value: 1, period: day }))], extra: { date: day } } },
      { id: "yzt", title: "昨日涨停", status: "ok", envelope: { evidence: [
        { field: "yesterday_limit_up_pool_count", value: n, period: day }] } },
    ], oldest_fetched_at: null, mixed_ages: false });
  saveReviewClose(ctx, mkPage(1), new Date(day + "T15:40:01+08:00"));
  // The first job is intentionally slow; this save must not be dropped.
  saveReviewClose(ctx, mkPage(2), new Date(day + "T15:40:02+08:00"));
  await waitForCloseFacts();
  assert.equal(fs.existsSync(path.join(dataRoot, "shortline", "facts-pending", `${day}.json`)), false);
  const db2 = new DatabaseSync(dbPath);
  const row = db2.prepare("SELECT payload FROM vra_review_close WHERE trade_date=? AND kind='shortline_facts'").get(day) as { payload?: unknown } | undefined;
  db2.close();
  assert.equal(decodePayloadJson<Record<string, unknown>>(row!.payload!)!.limit_up, 2);
});

test("较晚同日龙虎榜须与原件及归档计数相符，早期收盘包保持不变", async t => {
  const { withLateDragon } = await import("../src/finance/review_snapshot.ts");
  const { DatabaseSync } = await import("node:sqlite");
  const dataRoot=fs.mkdtempSync(path.join(os.tmpdir(),"late-dragon-"));
  const prior=process.env.VRA_MARKET_ROOT;
  const root=path.join(dataRoot,"market");
  process.env.VRA_MARKET_ROOT=root;
  t.after(()=>{
    if (prior===undefined) delete process.env.VRA_MARKET_ROOT; else process.env.VRA_MARKET_ROOT=prior;
    fs.rmSync(dataRoot,{recursive:true,force:true});
  });
  const ctx:ServiceContext={dataRoot,repoRoot:dataRoot,python:"python3",node:process.execPath};
  const day="2026-12-11", time=(hour:string)=>new Date(day+"T"+hour+":00+08:00");
  const prefix="raw/shortline-sync/"+day;
  const dir=path.join(root,"data",prefix);
  for(const child of ["raw","fetch"]) fs.mkdirSync(path.join(dir,child),{recursive:true});
  const db=new DatabaseSync(path.join(root,"data/market.sqlite"));
  db.exec("CREATE TABLE vra_review_close(trade_date TEXT, kind TEXT, payload TEXT)");
  db.prepare("INSERT INTO vra_review_close VALUES (?,'shortline_facts',?)").run(day,JSON.stringify({
    date:day,dragon_detail_available:true,dragon_detail_pointer:prefix+"/raw/d.json",dragon_rows:1,dragon_stocks:1,
  }));
  db.close();
  const saved={day,version:1 as const,saved_at:time("15:40").toISOString(),page:{
    query:"review",title:"",intent:"",context:{review_date:day},oldest_fetched_at:null,mixed_ages:false,
    blocks:[{id:"dragon",title:"龙虎榜",status:"partial" as const}]}};
  const evidence=["count","stocks"].map(k=>({field:"dragon_tiger_market_"+k,period:day,value:1,raw_ref:"raw/d.json"}));
  fs.writeFileSync(path.join(dir,"fetch/em_daily_dragon_tiger.json"),JSON.stringify({
    script:"em_daily_dragon_tiger",status:"ok",fetched_at:time("17:51").toISOString(),evidence}));
  const original=(date:string)=>fs.writeFileSync(path.join(dir,"raw/d.json"),JSON.stringify({
    success:true,result:{count:1,pages:1,data:[{TRADE_DATE:date,TRADE_ID:"id",SECURITY_CODE:"600000"}]}}));
  original(day);
  assert.equal(withLateDragon(ctx,saved,time("16:00")),saved.page);
  assert.equal(withLateDragon(ctx,saved,time("18:00")).blocks[0]?.status,"ok");
  assert.equal(saved.page.blocks[0]?.status,"partial");
  original("2026-12-10");
  assert.equal(withLateDragon(ctx,saved,time("18:00")),saved.page);
});

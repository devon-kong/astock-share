import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import { once } from "node:events";
import type { AddressInfo } from "node:net";
import os from "node:os";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { setTimeout as delay } from "node:timers/promises";
import { deflateSync } from "node:zlib";
import { test, type TestContext } from "node:test";
import "../src/finance/register_tasks.ts";
import { listViews, runView, runViewAction } from "../src/views.ts";
import { createApiServer } from "../src/api.ts";
import { API_COOKIE } from "../src/brand.ts";
import { assistantTools, ledgerInsertMany, repoRootFromHere, type ServiceContext } from "../src/service.ts";
import { LegacyData, invalidateLegacyCache, closeIdleLegacyReaders, legacyPaths, type ProcessResult } from "../src/finance/legacy/db.ts";
import { marketSyncAct, marketSyncStatus, triggerMarketSync } from "../src/finance/legacy/sync.ts";
import { ZLIB_MAGIC, encodePayload } from "../src/finance/legacy/payload_codec.ts";
import { applyPoolBuckets, dailyReview, publicHistory } from "../src/finance/legacy/review.ts";
import { flowArchive, fundamentals, marketFlows, largeNet, key } from "../src/finance/legacy/market.ts";
import { marketTrends } from "../src/finance/legacy/trends.ts";
import { moneyFlow } from "../src/finance/legacy/money_flow.ts";
import { calendarPreview, macroCalendar } from "../src/finance/legacy/calendar.ts";
import { agentSnapshot } from "../src/finance/legacy/agent_snapshot.ts";
import { FINANCE_SCHEDULE } from "../src/finance/schedule.ts";
import { claimSync, processAlive, syncStore } from "../src/finance/legacy/sync_lock.ts";
import { notifyOverview, tick, type ScheduleDef } from "../src/notify.ts";
import { snapshotKey, writeSnapshot } from "../src/snapshot.ts";

const repoRoot=repoRootFromHere();
const source=legacyPaths(repoRoot);
const real=process.env.VRA_TEST_MARKET_ARCHIVE === "1";
const latest="2026-12-07", pivot="2025-06-05";
const sig=new AbortController().signal;

function context(t:TestContext):ServiceContext {
  const dataRoot=fs.mkdtempSync(path.join(os.tmpdir(),"legacy-views-"));
  t.after(()=>{
    closeIdleLegacyReaders();
    fs.rmSync(dataRoot,{recursive:true,force:true});
  });
  return {repoRoot,dataRoot,python:process.env.VRA_PYTHON ?? process.env.PYTHON ?? "python3",node:process.execPath};
}
function useRoot(t:TestContext,root:string) {
  const previous=process.env.VRA_MARKET_ROOT;
  process.env.VRA_MARKET_ROOT=root;
  t.after(()=>{ if(previous===undefined) delete process.env.VRA_MARKET_ROOT; else process.env.VRA_MARKET_ROOT=previous; });
}
const closeTo=(got:number|null,want:number,epsilon=0.01)=>assert.ok(got!==null && Math.abs(got-want)<epsilon,`${got} != ${want}`);
async function until(pred:()=>boolean, reason:string) {
  for(let i=0;i<500;i++) { if(pred()) return; await delay(10); }
  assert.fail(reason);
}
function fixture(t:TestContext, python:string) {
  const ctx=context(t), root=path.join(ctx.dataRoot,"fixture");
  useRoot(t,root);
  for(const dir of ["data","stock_market",".venv/bin"]) fs.mkdirSync(path.join(root,dir),{recursive:true});
  fs.writeFileSync(path.join(root,".venv/bin/python"),python,{mode:0o700});
  ctx.python=path.join(root,".venv/bin/python");
  const sqlite=path.join(root,"data/market.sqlite"), db=new DatabaseSync(sqlite);
  db.exec(`CREATE TABLE calendar_day(calendar_code,day,session); INSERT INTO calendar_day VALUES('SSE','2026-12-04','full'),('SSE','2026-12-07','full');
    CREATE TABLE index_daily(index_id,trade_date); INSERT INTO index_daily VALUES('000001.SH','2026-12-04');`);
  db.close();
  return {ctx,root,sqlite};
}
function tree(root:string) {
  return fs.readdirSync(root,{recursive:true,encoding:"utf8"}).sort().map(rel=>{
    const file=path.join(root,rel), s=fs.statSync(file);
    return [rel,s.isDirectory()?"dir":createHash("sha256").update(fs.readFileSync(file)).digest("hex"),s.mtimeMs];
  });
}

function trackedFiles() {
  const store=syncStore(source.sqlite);
  return [source.sqlite,`${source.sqlite}-wal`,`${source.sqlite}-shm`,`${source.sqlite}-journal`,source.duckdb,`${source.duckdb}.wal`,source.unlocks,source.coverage,source.structure,
    ...(store ? [path.dirname(store),store,`${store}-journal`,`${store}-wal`,`${store}-shm`] : [])].map(file=>{
    try { const s=fs.statSync(file); return [file,s.size,s.mtimeMs]; } catch(e) { if((e as NodeJS.ErrnoException).code==="ENOENT") return [file]; throw e; }
  });
}

test("real archive: contracts, units, PIT, overlays and read-only GETs", {skip:!real}, async t=>{
  useRoot(t,source.root);
  const ctx=context(t), before=trackedFiles();
  assert.equal(marketSyncStatus(ctx).available,true);
  assert.equal(marketSyncStatus(ctx).coverage.length,10);
  assert.ok(marketSyncStatus(ctx).db_latest_day!>=latest);

  const r=await dailyReview(ctx,{date:latest});
  assert.equal(r.meta.resolved_date,latest);
  closeTo(r.kpi.turnover,1586615756961.68);
  closeTo(r.kpi.large_net,18266258011.12);
  assert.deepEqual(new Set(r.indices.map(i=>i.code)),new Set(["399317","000001.SH","399001.SZ","399106.SZ","899050.BJ"]));
  const sz=r.market_compare.find(x=>x.market==="SZSE")!;
  assert.equal(sz.rep_index_code,"399106.SZ");
  const prev=2019.98, open=2001.48, high=2031.16, low=1983.67, close=1999.07, high20=2201.91;
  closeTo(sz.rep_index_pct,100*(close/prev-1));
  const intraday=r.indices.find(i=>i.code===sz.rep_index_code)!.intraday;
  closeTo(intraday.day_change_pct,100*(close/prev-1));
  closeTo(intraday.overnight_gap_pct,100*(open/prev-1));
  closeTo(intraday.open_to_close_pct,100*(close/open-1));
  closeTo(intraday.amplitude_pct,100*(high-low)/prev);
  closeTo(intraday.close_pos_pct,100*(close-low)/(high-low));
  closeTo(intraday.drawdown_20d_pct,100*(close/high20-1));
  const cni=r.indices.find(i=>i.code==="399317")!;
  assert.equal(cni.open,5780.35);
  assert.equal(cni.close,5766.33);
  assert.equal(r.connect.rows[0]?.turnover,110450000000);
  assert.equal(r.connect.rows[0]?.net,null);
  assert.equal(r.connect.rows[0]?.buy_sell_status,"not_disclosed");
  assert.equal(r.connect.rows[2]?.net,-4754000000);

  const hist=await dailyReview(ctx,{date:pivot});
  assert.equal(hist.meta.is_historical,true);
  closeTo(hist.kpi.turnover,1318044452532.77);
  closeTo(hist.kpi.median_pct,0.025);
  assert.equal(hist.indices.find(i=>i.code==="000001.SH")?.close,3384.1);
  assert.ok(hist.industry_perf.day_top.length>0);

  const trends=await marketTrends(ctx,{from:"2026-11-01",to:latest,overlays:"connect,flow,mcap,events"});
  assert.equal(trends.bars.at(-1)?.high,5839.8);
  assert.ok(trends.bars.every(b=>b.date<=latest));
  const previous20=trends.bars.slice(-21,-1);
  assert.equal(previous20.length,20);
  assert.ok(previous20.every(b=>b.turnover!==null));
  closeTo(trends.bars.at(-1)!.turnover_ma20,previous20.reduce((s,b)=>s+b.turnover!,0)/20);
  assert.equal(trends.overlays.connect?.north_net.at(-1),null);
  assert.equal(trends.overlays.flow?.large_net.length,trends.bars.length);
  assert.equal(trends.overlays.mcap?.index_base100[0],100);
  assert.ok(Array.isArray(trends.overlays.events));
  const auto=await marketTrends(ctx,{from:"2024-01-01",to:latest});
  assert.equal(auto.resolved_interval,"week");
  const wide=await marketTrends(ctx,{from:"2019-01-01",to:latest});
  assert.equal(wide.resolved_interval,"month");
  const full=await marketTrends(ctx,{range:"all",to:latest});
  assert.equal(full.resolved_interval,"month");
  assert.ok(full.bars[0]!.start_date < wide.bars[0]!.start_date);

  const flow=await moneyFlow(ctx,{date:latest,horizon:"next_day"});
  assert.equal(flow.latest_flow_date,latest);
  closeTo(flow.kpis.total_net,3007219519.61);
  // 两融披露可在收盘后补录：独立从原库核对最近一个三所完整披露日，而不固化某次同步的结果。
  const archive=new DatabaseSync(source.sqlite,{readOnly:true});
  try {
    const expected=archive.prepare(`SELECT trade_date, SUM(net_minor)/100.0 AS net_yuan
      FROM margin_flow_daily WHERE trade_date<=? AND scope_id IN ('SSE','SZSE','BSE')
      AND buy_minor IS NOT NULL AND net_minor IS NOT NULL
      GROUP BY trade_date HAVING COUNT(DISTINCT scope_id)=3 ORDER BY trade_date DESC LIMIT 1`).get(latest);
    assert.ok(expected,"应有不晚于所选日的沪深京完整两融披露");
    assert.equal(flow.kpis.margin_date,expected.trade_date);
    assert.equal(flow.kpis.margin_net,expected.net_yuan);
  } finally { archive.close(); }
  assert.equal(flow.tiers.rows.length,4);
  assert.equal(flow.trend_20d.length,20);
  assert.ok(flow.correlation.points.length>0 && flow.correlation.points.every(p=>p.date<latest && !p.is_selected));
  const industry=flow.industries[0]?.name;
  assert.ok(industry);
  const sector=await moneyFlow(ctx,{date:latest,industry});
  assert.equal(sector.drilldown?.series_5d.length,5);
  assert.ok(sector.drilldown?.top_buy.length);
  assert.ok(sector.drilldown.top_buy.some(stock=>stock.name && stock.name!==stock.symbol));
  const szFlow=await moneyFlow(ctx,{date:latest,market:"SZSE"});
  assert.equal(szFlow.correlation.scatter_benchmark.code,"399001.SZ");
  closeTo(szFlow.kpis.index_pct,100*(10599.24/10701.06-1));

  const cal=macroCalendar(ctx,{month:"2026-12",pit_day:latest});
  closeTo(cal.unlock_banner.amount_yi,4672.5005901475);
  const january=macroCalendar(ctx,{month:"2026-01",pit_day:latest});
  closeTo(january.unlock_banner.amount_yi,3063.23);
  const pit=macroCalendar(ctx,{pit_day:pivot});
  assert.equal(pit.unlock_banner.amount_yi,null);
  assert.ok(pit.meta.gaps.length>0);
  for(const e of [...Object.values(pit.month_days).flat(),...pit.upcoming_30d,...pit.tbd_items]) assert.ok(e.available_from && e.available_from<=pivot);
  const snap=await agentSnapshot(ctx,{scope:"portfolio"},sig);
  assert.equal(snap.read_only,true);
  assert.ok(snap.portfolio && !snap.sync);
  assert.deepEqual(fs.readdirSync(ctx.dataRoot),[]);
  assert.deepEqual(trackedFiles(),before);
});

test("中证500 chart selects its own live endpoint instead of the default benchmark", {skip:process.platform==="win32"}, async t=>{
  const {ctx,root}=fixture(t,`#!/bin/sh
[ "$4" = "sh000905" ] || exit 1
printf '%s' '[["2026-12-04",100,105,99,104]]'
`);
  const trend=await marketTrends({...ctx,python:path.join(root,".venv/bin/python")},{index:"000905",from:"2026-12-04",to:"2026-12-04"});
  assert.deepEqual(trend.index,{code:"000905",name:"中证500",source:"live_endpoint"});
  assert.equal(trend.bars.at(-1)?.close,104);
});

test("分档补充记录限定交易日，原归档优先，不把行业汇总写进逐股表", t => {
  const { ctx, sqlite } = fixture(t, "unused");
  const db = new DatabaseSync(sqlite);
  db.exec("CREATE TABLE market_money_flow_daily(trade_date,dimension,scope_id,super_net_minor,large_net_minor); CREATE TABLE vra_review_close(trade_date,kind,payload)");
  db.prepare("INSERT INTO market_money_flow_daily VALUES (?,?,?,?,?)").run("2026-12-07","national","ALL_A",100,200);
  for (const day of ["2026-12-07","2026-12-08","2026-12-09"]) {
    db.prepare("INSERT INTO vra_review_close VALUES (?,?,?)").run(day,"funds",JSON.stringify({ALL_A:{net_minor:700,super_net_minor:200,large_net_minor:300}}));
  }
  db.close();
  const reader = new LegacyData(ctx);
  try {
    const rows = marketFlows(reader,"2026-12-07","2026-12-08");
    assert.equal(largeNet(rows.get(key("2026-12-07","ALL_A"))),3);
    assert.equal(largeNet(rows.get(key("2026-12-08","ALL_A"))),5);
    assert.equal(rows.has(key("2026-12-09","ALL_A")),false);
  } finally { reader.close(); }
});

test("行业补充明细供板块、行业和个股下钻复用，完整原档优先", async t => {
  const {ctx,sqlite}=fixture(t,"unused");
  const db=new DatabaseSync(sqlite);
  db.exec(`INSERT INTO index_daily VALUES ('000001.SH','2026-12-07');
    CREATE TABLE stock_money_flow_daily(trade_date,symbol,scope_id,board,industry,net_minor,super_net_minor,large_net_minor,
      super_amount_minor,large_amount_minor,small_amount_minor,retail_amount_minor,return_pct);
    CREATE TABLE vra_stock_flow AS SELECT * FROM stock_money_flow_daily WHERE 0;
    INSERT INTO stock_money_flow_daily VALUES ('2026-12-04','sh600001','SSE_A','SSE_MAIN_A','旧原档',300,100,200,500,500,0,0,1);
    INSERT INTO vra_stock_flow VALUES ('2026-12-04','sh600001','SSE_A','SSE_MAIN_A','旧补充',900,400,500,900,900,0,0,2),
      ('2026-12-07','sh600001','SSE_A','SSE_MAIN_A','新行业',800,300,500,900,900,0,0,2)`);
  db.close();
  const past=await moneyFlow(ctx,{date:"2026-12-04"});
  assert.deepEqual(past.industries.map(r=>r.name),["旧原档"]);
  assert.equal(past.latest_detail_date,"2026-12-04");
  const next=await moneyFlow(ctx,{date:"2026-12-07",market:"SSE",industry:"新行业"});
  assert.equal(next.latest_detail_date,"2026-12-07");
  assert.equal(next.industries[0]?.large_net,8);
  assert.equal(next.boards[0]?.large_net,8);
  assert.equal(next.drilldown?.top_buy[0]?.symbol,"sh600001");
  const other=await moneyFlow(ctx,{date:"2026-12-07",market:"SZSE"});
  assert.equal(other.industries.length,0);
  assert.equal(other.latest_detail_date,null);
});

test("原档资金保留；逐日披露价差与单边证据，待重试不改净额",async t=>{
  const {ctx,sqlite}=fixture(t,"unused");
  const db=new DatabaseSync(sqlite);
  db.exec(`INSERT INTO index_daily VALUES ('000001.SH','2026-12-07');
    CREATE TABLE market_money_flow_daily(trade_date,dimension,scope_id,net_minor,super_net_minor,large_net_minor,super_in_minor,super_out_minor);
    INSERT INTO market_money_flow_daily VALUES ('2026-12-04','market','SSE_A',100,50,50,600,550),('2026-12-07','market','SSE_A',300,100,200,900,800);
    CREATE TABLE stock_money_flow_daily(trade_date,symbol,scope_id,board,industry,net_minor,super_net_minor,large_net_minor,
        super_amount_minor,large_amount_minor,small_amount_minor,retail_amount_minor,return_pct);
    INSERT INTO stock_money_flow_daily VALUES
      ('2026-12-04','sh600001','SSE_A','SSE_MAIN_A','行业',100,50,50,600,600,0,0,-50),
      ('2026-12-07','sh600001','SSE_A','SSE_MAIN_A','行业',300,100,200,900,900,0,0,2);
    CREATE TABLE sina_flow_quality(trade_date,scope_id,traded_count,price_differences,tencent_compared,tencent_differences,
        same_day_sides,side_amount_differences,valuation_snapshot_id,source_through);
    INSERT INTO sina_flow_quality VALUES ('2026-12-07','SSE_A',1,1,1,0,0,0,41,'2026-12-08T03:00:00Z');
    CREATE TABLE sina_flow_session(trade_date,completed,retry_for);
    INSERT INTO sina_flow_session VALUES ('2026-12-07',1,'2026-12-07');`);
  db.close();
  const past=await moneyFlow(ctx,{date:'2026-12-04',market:'SSE',industry:'行业'});
  assert.equal(past.flow_quality,null);
  assert.match(past.plain_summary.source_note ?? '',/差异数未知/);
  assert.equal(past.drilldown?.top_buy[0]?.return_pct,null);
  assert.equal(past.tiers.rows[0]?.inflow,null);
  const current=await moneyFlow(ctx,{date:'2026-12-07',market:'SSE',industry:'行业',signal:'gross_in'});
  assert.equal(current.kpis.large_net,3);
  assert.equal(current.drilldown?.top_buy[0]?.return_pct,2);
  assert.equal(current.flow_quality?.price_compared,1);
  assert.equal(current.flow_quality?.price_differences,1);
  assert.equal(current.flow_quality?.tencent_differences,0); // real agreement
  assert.equal(current.flow_quality?.side_amount_differences,null); // no comparison
  assert.match(current.plain_summary.source_note ?? '',/与东财收盘价不同/);
  assert.ok(current.meta.gaps.includes(current.plain_summary.source_note!));
  assert.match(current.meta.gaps.join('；'),/差异原因未确定.*0\/1.*待重试/);
  assert.ok(current.tiers.rows.every(r=>r.inflow===null && r.outflow===null));
  assert.deepEqual(current.correlation.points,[]);
  const review=await dailyReview(ctx,{date:'2026-12-07',market:'SSE'});
  assert.equal(review.kpi.large_net,3);
  assert.match(review.kpi.flow_note ?? '',/资金.*未独立核实.*1\/1/);
  const trends=await marketTrends(ctx,{from:'2026-12-04',to:'2026-12-07',market:'SSE',overlays:'flow'});
  assert.match(trends.meta.gaps.join('；'),/1\/2 个交易日.*其中 1 日有差异/);
});

test("funds reads committed rows during a spilling transaction, invalidates on commit, and survives rollback", async t => {
  let writer: DatabaseSync | undefined;
  t.after(()=>writer?.close());
  const {ctx,sqlite}=fixture(t,"unused");
  const db=writer=new DatabaseSync(sqlite);
  db.exec(`PRAGMA journal_mode=WAL; PRAGMA cache_size=5; PRAGMA cache_spill=ON;
    INSERT INTO index_daily VALUES ('000001.SH','2026-12-07');
    CREATE TABLE market_money_flow_daily(trade_date,dimension,scope_id,net_minor,super_net_minor,large_net_minor);
    CREATE TABLE stock_money_flow_daily(trade_date,symbol,scope_id,board,industry,net_minor,super_net_minor,large_net_minor,
      super_amount_minor,large_amount_minor,small_amount_minor,retail_amount_minor,return_pct);
    INSERT INTO market_money_flow_daily VALUES ('2026-12-04','market','SSE_A',100,50,50),('2026-12-07','market','SZSE_A',300,100,200);
    INSERT INTO stock_money_flow_daily VALUES ('2026-12-04','sh600001','SSE_A','SSE_MAIN_A','行业',100,50,50,600,600,0,0,1),
      ('2026-12-07','sz000001','SZSE_A','SZSE_MAIN_A','行业',300,100,200,900,900,0,0,2);
    CREATE TABLE spill(bytes);
    WITH RECURSIVE n(i) AS (VALUES (1) UNION ALL SELECT i+1 FROM n WHERE i<100) INSERT INTO spill SELECT zeroblob(4096) FROM n;`);
  const read = async (date: string, market: string, value: number, symbol: string) => {
    const flow = await moneyFlow(ctx,{date,market,industry:"行业"});
    assert.equal(flow.meta.available,true);
    assert.equal(flow.meta.resolved_date,date);
    assert.equal(flow.kpis.total_net,value);
    assert.equal(flow.kpis.large_net,value);
    assert.equal(flow.boards[0]?.large_net,value);
    assert.equal(flow.industries[0]?.large_net,value);
    assert.equal(flow.drilldown?.top_buy[0]?.symbol,symbol);
    assert.equal(flow.drilldown?.top_buy[0]?.large_net,value);
  };
  const prior = () => read("2026-12-04","SSE",1,"sh600001");
  const other = (value: number) => read("2026-12-07","SZSE",value,"sz000001");
  const revise = () => db.exec(`BEGIN IMMEDIATE;
    UPDATE market_money_flow_daily SET net_minor=net_minor+500,large_net_minor=large_net_minor+500 WHERE scope_id='SZSE_A';
    UPDATE stock_money_flow_daily SET net_minor=net_minor+500,large_net_minor=large_net_minor+500 WHERE scope_id='SZSE_A';
    UPDATE spill SET bytes=randomblob(4096);`);
  await prior();
  revise();
  await other(3); // first access to this date/market, after the transaction spilled
  await prior();
  db.exec("ROLLBACK");
  await other(3);
  revise();
  await other(3);
  // Commit between two distinct SELECTs of the same logical view read.
  const pinned=new LegacyData(ctx,true);
  try {
    assert.equal(pinned.all("SELECT net_minor FROM market_money_flow_daily WHERE scope_id=?",["SZSE_A"])[0]?.net_minor,300);
    db.exec("COMMIT");
    assert.equal(pinned.all("SELECT net_minor FROM stock_money_flow_daily WHERE scope_id=?",["SZSE_A"])[0]?.net_minor,300);
  } finally { pinned.close(); }
  await other(8); // unchanged query key and TTL, but a newer committed snapshot
  await prior();
  const missing=await moneyFlow(ctx,{date:"2026-12-07",market:"BSE",industry:"行业"});
  assert.equal(missing.meta.available,true);
  assert.equal(missing.kpis.total_net,null);
  assert.deepEqual(missing.industries,[]);
  assert.ok(missing.meta.gaps.includes("所选交易日缺少市场四档资金归档"));
});

// Opt-in: a local backup of market.sqlite with the three-day --audit-close applied.
test("audited archive: funds page HTTP and scoped Agent HTTP expose the same independent comparison", {skip:!process.env.VRA_TEST_AUDITED_FLOW_DB}, async t=>{
  const ctx=context(t), file=path.resolve(process.env.VRA_TEST_AUDITED_FLOW_DB!);
  const root=path.join(ctx.dataRoot,'market');
  fs.mkdirSync(path.join(root,'data'),{recursive:true});
  fs.symlinkSync(file,path.join(root,'data/market.sqlite'),'file');
  useRoot(t,root);
  const before=fs.statSync(file);
  // Isolated test-only server and grant; never read real authorization or start sync.
  const token='public-view-test-bearer', marketToken='a'.repeat(64);
  const grants=path.join(ctx.dataRoot,'agent-grants');
  fs.mkdirSync(grants);
  fs.writeFileSync(path.join(grants,createHash('sha256').update(marketToken).digest('hex')+'.json'),JSON.stringify({scope:'market'}));
  const server=createApiServer(ctx,{token}).listen(0,'127.0.0.1');
  await once(server,'listening');
  t.after(()=>new Promise<void>(resolve=>server.close(()=>resolve())));
  const base=`http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const get=async(date:string)=>{
    const r=await fetch(base+'/view/money_flow?date='+date,{headers:{authorization:`Bearer ${token}`}});
    assert.equal(r.status,200);
    return await r.json() as Awaited<ReturnType<typeof moneyFlow>>;
  };
  for (const [day,compared,different] of [['2026-12-07',5578,2650],['2026-12-08',5579,1610],['2026-12-09',5580,3104]] as const) {
    const r=await get(day), sameDay=day==='2026-12-07';
    assert.equal(r.meta.resolved_date,day);
    assert.equal(r.flow_quality?.price_compared,compared);
    assert.equal(r.flow_quality?.price_differences,different);
    assert.equal(r.flow_quality?.tencent_compared,sameDay ? compared : 0);
    assert.equal(r.flow_quality?.tencent_differences,sameDay ? 0 : null);
    assert.equal(r.flow_quality?.same_day_sides,sameDay ? compared : 0);
    assert.equal(r.flow_quality?.side_amount_differences,sameDay ? 5528 : null);
    assert.ok(r.tiers.rows.every(x=>sameDay ? x.inflow!==null && x.outflow!==null : x.inflow===null && x.outflow===null));
    const note=r.plain_summary.source_note!;
    assert.match(note,new RegExp(`${different}/${compared}.*与东财收盘价不同，差异原因未确定`));
    assert.match(note,sameDay ? /腾讯.*0 只不一致/ : /没有可用的腾讯/);
    assert.ok(r.meta.gaps.includes(note));
    const agent=await fetch(base+'/local-op/market',{method:'POST',headers:{authorization:`Bearer ${marketToken}`,'content-type':'application/json'},
      body:JSON.stringify({scope:'money_flow',date:day})});
    assert.equal(agent.status,200);
    const snap=await agent.json() as Awaited<ReturnType<typeof agentSnapshot>>;
    assert.equal(snap.portfolio,undefined);
    assert.deepEqual(snap.money_flow?.flow_quality,r.flow_quality);
    assert.equal(snap.money_flow?.plain_summary.source_note,note);
    assert.ok(snap.money_flow?.meta.gaps.includes(note));
    assert.equal(snap.money_flow?.kpis.large_net,r.kpis.large_net);
  }
  const after=fs.statSync(file);
  assert.equal(after.mtimeMs,before.mtimeMs);
  assert.equal(after.size,before.size);
});

test("absent archive returns explicit missing-data gaps and creates nothing",async t=>{
  const ctx=context(t);
  useRoot(t,path.join(ctx.dataRoot,"absent"));
  const r=await agentSnapshot(ctx,{scope:"all"},sig);
  assert.equal(r.sync?.available,false);
  assert.equal(r.daily_review?.kpi?.turnover,null);
  assert.ok(r.daily_review?.meta.gaps.length);
  assert.deepEqual(r.trends?.bars,[]);
  assert.equal(r.money_flow?.kpis.large_net,null);
  assert.equal(r.calendar?.unlock_banner.amount_yi,null);
  assert.equal(triggerMarketSync(ctx,"all").accepted,false);
  assert.deepEqual(fs.readdirSync(ctx.dataRoot),[]);
  await assert.rejects(()=>runViewAction(ctx,"agent_snapshot",{},sig),/没有写动作/);
});

test("incremental sync is single-flight and persists per-task results without running writers",async t=>{
  const {ctx,root,sqlite}=fixture(t,"not a real executable");
  const other=context(t), alias=path.join(other.dataRoot,"alias");
  fs.mkdirSync(path.join(alias,"data"),{recursive:true});
  fs.symlinkSync(sqlite,path.join(alias,"data/market.sqlite"));
  fs.symlinkSync(path.join(root,"stock_market"),path.join(alias,"stock_market"),"junction");
  fs.symlinkSync(path.join(root,".venv"),path.join(alias,".venv"),"junction");
  const d=new LegacyData(ctx);
  assert.deepEqual(d.all("CREATE TABLE should_not_write (x)"),[]);
  assert.match(d.gaps.join(" "),/查询不可用/);
  d.close();

  let release!: (r:ProcessResult)=>void;
  const barrier=new Promise<ProcessResult>(resolve=>{release=resolve;});
  const calls:string[][]=[];
  const ok={code:0,stdout:"archived",stderr:"",timedOut:false};
  const runner=async(file:string,args:string[],options:{cwd:string})=>{
    assert.equal(file,path.join(root,".venv/bin/python"));
    assert.equal(options.cwd,ctx.repoRoot);
    calls.push(args);
    if(calls.length===1) return barrier;
    return calls.length===2 ? {...ok,code:2,stderr:"mock failure"} : ok;
  };
  const now=new Date("2026-12-07T08:00:00Z");
  const first=triggerMarketSync(ctx,"market_close",{runner,now,scheduledDay:latest});
  assert.equal(first.accepted,true);
  assert.equal(first.status.running,true);
  assert.equal(marketSyncStatus(ctx).current_scope,"market_close");
  assert.equal(triggerMarketSync(other,"post_disclosure",{runner,now}).already_running,true);
  process.env.VRA_MARKET_ROOT=alias;
  try {
    assert.equal(marketSyncStatus(other).current_scope,"market_close");
    assert.equal(triggerMarketSync(other,"post_disclosure",{runner,now}).already_running,true);
  } finally { process.env.VRA_MARKET_ROOT=root; }
  release(ok);
  for(let i=0;i<100 && marketSyncStatus(ctx).running;i++) await delay(10);
  assert.deepEqual(calls[0]?.slice(-2),[latest,"2026-12-05"]);
  assert.equal(calls.length,6);
  assert.equal(calls[5]?.[1],"stock_market.review_queue");
  assert.equal(calls[4]?.[2],"--day");
  assert.ok(calls[4]?.includes("--replay-snapshots"));
  const after=marketSyncStatus(ctx);
  assert.equal(after.running,false);
  assert.equal(after.last_run_at,now.toISOString());
  assert.match(after.last_error ?? "",/宽度/);
  assert.equal(after.last_ok_at,null);
  assert.deepEqual(after.tasks.map(x=>x.status),["ok","failed","ok","ok","ok","ok"]);
  assert.deepEqual(fs.readdirSync(path.join(root,"data/.vra-sync")),["market.sqlite.state.sqlite"]);
  assert.deepEqual(fs.readdirSync(ctx.dataRoot),["fixture"]);

  calls.length=0;
  const next=triggerMarketSync(ctx,"post_disclosure",{runner:async(_file,args)=>{calls.push(args);return ok;},now:new Date("2026-12-07T00:30:00Z"),scheduledDay:latest});
  assert.equal(next.accepted,true);
  for(let i=0;i<100 && marketSyncStatus(ctx).running;i++) await delay(10);
  assert.equal(marketSyncStatus(ctx).last_error,null);
  assert.ok(marketSyncStatus(ctx).last_ok_at);
  assert.equal(calls[1]?.at(-1),"2026-12-04");
  assert.deepEqual(calls[2]?.slice(-3),["--as-of",latest,"--no-render"]);

  // Exit 3 means a confirmed non-session, not a successful refresh.
  const lastOk=marketSyncStatus(ctx).last_ok_at;
  calls.length=0;
  const skipped=triggerMarketSync(ctx,"market_close",{runner:async(_file,args)=>{calls.push(args);return {...ok,code:3};},now});
  assert.equal(skipped.accepted,true);
  for(let i=0;i<100 && marketSyncStatus(ctx).running;i++) await delay(10);
  assert.equal(calls.length,1);
  assert.equal(marketSyncStatus(ctx).last_ok_at,lastOk);
  assert.deepEqual(marketSyncStatus(ctx).tasks.map(x=>x.status),["skipped","skipped","skipped","skipped","skipped","skipped"]);
  assert.deepEqual(fs.readdirSync(path.join(root,"data/.vra-sync")),["market.sqlite.state.sqlite"]);
  assert.deepEqual(fs.readdirSync(ctx.dataRoot),["fixture"]);
});

test("dead owner cannot be reclaimed while an orphaned writer group is alive",{skip:process.platform==="win32"},async t=>{
  const {ctx,root,sqlite}=fixture(t,"unused");
  const store=path.join(root,"data/.vra-sync/market.sqlite.state.sqlite"), mark=path.join(root,"group");
  const source=`import { claimSync } from ${JSON.stringify(new URL("../src/finance/legacy/sync_lock.ts",import.meta.url).href)};
    import { runProcess } from ${JSON.stringify(new URL("../src/finance/legacy/db.ts",import.meta.url).href)};
    import fs from 'node:fs';
    const lease=claimSync(${JSON.stringify(store)},()=>({current_scope:'market_close'}));
    let group;
    const result=await runProcess('/bin/sh',['-c','sleep 20 </dev/null >/dev/null 2>&1 &'],{
      cwd:${JSON.stringify(root)},timeout:5000,recordWorker(pid){lease.recordWorker(pid);group=pid;}
    });
    if(result.code!==0) throw Error(JSON.stringify(result));
    fs.writeFileSync(${JSON.stringify(mark)},String(group));
    setInterval(()=>{},1000);`;
  const owner=spawn(process.execPath,["--input-type=module","-e",source],{stdio:"inherit"});
  const exit=once(owner,"exit");
  let group=0;
  try {
    await until(()=>fs.existsSync(mark),"fixture writer did not exit its leader");
    group=Number(fs.readFileSync(mark,"utf8"));
    assert.ok(group<0 && processAlive(group));
    assert.equal(processAlive(-group),false,"group leader already exited");
    owner.kill("SIGKILL");
    await exit;
    assert.equal(processAlive(owner.pid!),false);
    assert.equal(marketSyncStatus(ctx).running,true);
    assert.equal(claimSync(store,()=>({})),null);
    assert.equal(triggerMarketSync({ ...ctx,dataRoot:path.join(root,"other") },"all").already_running,true);
    process.kill(group,"SIGKILL");
    await until(()=>!processAlive(group),"orphaned worker group did not drain");
    const competitor=`import { claimSync } from ${JSON.stringify(new URL("../src/finance/legacy/sync_lock.ts",import.meta.url).href)};
      process.on('message',msg=>{
        if(msg==='start') {
          const lease=claimSync(${JSON.stringify(store)},()=>({}));
          process.send(Boolean(lease));
          process.once('message',()=>{lease?.finish({});process.disconnect();});
        }
      });`;
    const contenders=Array.from({length:2},()=>spawn(process.execPath,["--input-type=module","-e",competitor],{stdio:["ignore","inherit","inherit","ipc"]}));
    const exits=contenders.map(child=>once(child,"exit"));
    try {
      const results=contenders.map((child,i)=>Promise.race([once(child,"message"),exits[i]!.then(()=>assert.fail("claimant exited before reporting"))]));
      contenders.forEach(child=>child.send("start"));
      assert.deepEqual((await Promise.all(results.map(async r=>(await r)[0]))).sort(),[false,true],"exactly one claimant may reap the stale lease");
      contenders.forEach(child=>child.send("finish"));
      assert.deepEqual(await Promise.all(exits),[[0,null],[0,null]]);
    } finally {
      contenders.forEach(child=>{if(child.exitCode===null && child.signalCode===null) child.kill("SIGKILL");});
      await Promise.all(exits);
    }
    assert.equal(marketSyncStatus(ctx).running,false);
    assert.ok(fs.existsSync(sqlite));
  } finally {
    if (group && processAlive(group)) process.kill(group,"SIGKILL");
    if (owner.exitCode===null && owner.signalCode===null) owner.kill("SIGKILL");
    await exit;
  }
});

test("legacy responses normalize persisted tasks and nullable event fields to the wire contract",async t=>{
  const {ctx,sqlite}=fixture(t,"#!/bin/sh\nexit 0\n");
  const lease=claimSync(syncStore(sqlite)!,()=>({}))!;
  lease.finish({running:true,tasks:[
    {id:"disclosure",label:"披露",status:"running",started_at:"2026-12-07T10:00:00Z"},
    {id:"invalid",label:"无效状态",status:"not_in_contract"},
  ]});
  const status=marketSyncStatus(ctx);
  assert.deepEqual(status.tasks,[{id:"disclosure",label:"披露",status:"failed",started_at:"2026-12-07T10:00:00Z",
    finished_at:null,exit_code:null,summary:"上一进程中断"}]);
  assert.ok(status.gaps.includes("同步状态包含无法读取的任务记录"));

  const db=new DatabaseSync(sqlite);
  try {
    db.exec(`CREATE TABLE source_snapshot(snapshot_id,source_url);
      CREATE TABLE event_market(event_id,calendar_code,reaction_date,reaction_phase);
      CREATE TABLE market_event(event_id,title,category,issuer,summary,published_local_date,published_at_utc,effective_date,snapshot_id);
      INSERT INTO market_event VALUES(1,'公告','规则','交易所','','2026-12-04',NULL,NULL,NULL),
        (2,NULL,'规则','交易所','','2026-12-04',NULL,NULL,NULL);`);
  } finally { db.close(); }
  const review=await dailyReview(ctx,{date:"2026-12-04"});
  assert.deepEqual(review.style_compare.rows.map(x=>x.key),["HS300","CSI1000","SPREAD"]);
  assert.deepEqual(review.events.slots.find(x=>x.slot==="unverified")?.items,[{event_id:1,title:"公告",category:"规则",issuer:"交易所",
    summary:"",published_local_date:"2026-12-04",published_at_utc:null,effective_date:null,reaction_date:null,reaction_phase:"uncertain",source_url:null}]);
  assert.ok(review.meta.gaps.includes("部分公告的必填字段无法读取"));
});

test("HTTP accepts immediately; all three scheduled slots wait, fail truthfully and retry without blocking the five existing jobs",{skip:process.platform==="win32"},async t=>{
  const {ctx,root}=fixture(t,`#!/bin/sh
while [ -f "$VRA_MARKET_ROOT/hold" ]; do sleep 0.02; done
if [ -f "$VRA_MARKET_ROOT/fail" ]; then exit 2; fi
printf '%s\\n' done
`);
  const store=path.join(root,"data/.vra-sync/market.sqlite.state.sqlite");
  const hold=()=>fs.writeFileSync(path.join(root,"hold"),""), release=()=>fs.unlinkSync(path.join(root,"hold"));
  const token="test-local-api-token-not-a-credential";
  const server=createApiServer(ctx,{token}).listen(0,"127.0.0.1");
  t.after(()=>new Promise<void>((resolve,reject)=>server.close(e=>e ? reject(e) : resolve())));
  await once(server,"listening");
  const port=(server.address() as AddressInfo).port;
  hold();
  try {
    const res=await fetch(`http://127.0.0.1:${port}/view/market_sync`,{
      method:"POST",headers:{Authorization:`Bearer ${token}`,"Content-Type":"application/json"},
      body:JSON.stringify({scope:"post_disclosure"}),signal:AbortSignal.timeout(3000),
    });
    assert.equal(res.status,200,await res.clone().text());
    const httpResult=await res.json();
    assert.equal(httpResult.accepted,true);
    assert.equal(httpResult.status.running,true);
    assert.equal(marketSyncStatus(ctx).last_ok_at,null);
    assert.equal(marketSyncStatus(ctx).running,true);
  } finally { release(); }
  await until(()=>!marketSyncStatus(ctx).running,"HTTP fixture did not complete");

  const originals=FINANCE_SCHEDULE.jobs.filter(j=>!j.id.startsWith("legacy_sync_"));
  const slots=FINANCE_SCHEDULE.jobs.filter(j=>j.id.startsWith("legacy_sync_"));
  assert.equal(originals.length,5);
  assert.equal(slots.length,3);
  const ran:string[]=[];
  const def:ScheduleDef={...FINANCE_SCHEDULE,beat:undefined,gate:async()=>({status:"open"}),
    jobs:[...slots,...originals.map(j=>({...j,run:async()=>{ran.push(j.id);return {messages:[]};}}))]};
  const overview=(id:string)=>notifyOverview(ctx,{def}).jobs.find(j=>j.id===id)!;
  let minute=0;
  const nextTick=()=>tick(ctx,{def,now:new Date(Date.UTC(2026,11,7,10,31+10*minute++))});
  for (const [i,job] of slots.entries()) {
    // Keep later slots disabled in the test until their turn; test the real callbacks in order.
    def.jobs=[...slots.slice(0,i+1),...def.jobs.filter(j=>!j.background)];
    const busy=claimSync(store,previous=>previous)!;
    try {
      const report=await nextTick();
      assert.equal(report.ran.find(j=>j.id===job.id)?.status,"running");
      await until(()=>overview(job.id).status==="blocked","busy slot was not deferred");
      assert.equal(overview(job.id).last_day,null);
    } finally {
      busy.finish({});
    }
    fs.writeFileSync(path.join(root,"fail"),"");
    hold();
    try {
      await nextTick();
      await until(()=>marketSyncStatus(ctx).running,"slot did not start its held writer");
      assert.equal(overview(job.id).status,"running");
      assert.equal(overview(job.id).last_day,null);
      assert.deepEqual(ran,originals.map(j=>j.id));
      if (i===0) {
        const peer=spawnSync(process.execPath,["--input-type=module","-e",`
          import { notifyOverview,tick } from ${JSON.stringify(new URL("../src/notify.ts",import.meta.url).href)};
          import { FINANCE_SCHEDULE } from ${JSON.stringify(new URL("../src/finance/schedule.ts",import.meta.url).href)};
          const ctx=${JSON.stringify(ctx)}, id=${JSON.stringify(job.id)}, def={...FINANCE_SCHEDULE,beat:undefined,jobs:FINANCE_SCHEDULE.jobs.filter(j=>j.background)};
          console.log(JSON.stringify({ overview:notifyOverview(ctx,{def}).jobs.find(j=>j.id===id),report:await tick(ctx,{def,now:new Date('2026-12-07T10:42:00Z')}) }));
        `],{encoding:"utf8",timeout:3000});
        assert.equal(peer.status,0,peer.stderr);
        const cross=JSON.parse(peer.stdout);
        assert.equal(cross.overview.status,"running");
        assert.deepEqual(cross.report.due,[],"another tick must not claim any job in the active lane");
      }
    } finally { release(); }
    await until(()=>overview(job.id).status==="failed","writer failure not propagated");
    assert.match(overview(job.id).note ?? "",/第 1 次失败/);
    assert.equal(overview(job.id).last_day,null);
    fs.unlinkSync(path.join(root,"fail"));
    await nextTick();
    await until(()=>overview(job.id).status==="ok","slot did not succeed on retry");
    assert.equal(overview(job.id).last_day,latest);
  }
  assert.equal((await nextTick()).due.length,0);
});

test("calendar PIT returns only revisions and unlock snapshots visible on the cutoff",t=>{
  const ctx=context(t), root=path.join(ctx.dataRoot,"fixture");
  useRoot(t,root);
  fs.mkdirSync(path.join(root,"data"),{recursive:true});
  fs.writeFileSync(path.join(root,"data/calendar-unlocks.json"),JSON.stringify({
    "2025-06-08":{"2025-06":50e10}, "2025-06-04":{"2025-06":20e10}, "2025-06-05":{"2025-07":30e10},
    "2025-06-07":{"2025-07":40e10}, "2025-06-06":{"2025-06":null},
  }));
  const db=new DatabaseSync(path.join(root,"data/market.sqlite"));
  db.exec(`CREATE TABLE event_calendar_entry(event_key,event_group,calendar_date,kind,issuer,content);
    CREATE TABLE event_calendar_revision(event_key,observed,known_day,source,payload);
    CREATE TABLE event_calendar_meta(key,value);
    CREATE TABLE event_calendar_check(source,checked,note);`);
  const insert=db.prepare("INSERT INTO event_calendar_revision VALUES(?,?,?,?,?)");
  const first={day:pivot,title:"First release",country:"中国",url:"https://www.example.org/first"};
  const future={...first,title:"Future enrichment"};
  insert.run("changed","2025-06-05T10:00:00Z",pivot,"fixture",JSON.stringify(first));
  insert.run("changed","2025-06-05T17:00:00Z",pivot,"fixture",JSON.stringify(future)); // 01:00 Beijing next day
  insert.run("notvisible","2025-06-09T10:00:00Z",pivot,"fixture",JSON.stringify({...first,localDate:pivot,precision:"local-date",country:"美国"}));
  insert.run("test-host","2025-06-05T10:00:00Z",pivot,"fixture",JSON.stringify({...first,url:"https://blsmon1.bls.gov/event"}));
  db.prepare("INSERT INTO event_calendar_entry VALUES(?,?,?,?,?,?)").run("changed","",pivot,"","",JSON.stringify(future));
  db.close();
  const r=macroCalendar(ctx,{pit_day:pivot});
  assert.deepEqual(r.month_days[pivot]?.map(e=>e.title),["First release"]);
  assert.equal(r.month_days[pivot]?.[0]?.revisions.length,1);
  assert.equal(r.unlock_banner.snapshot_date,"2025-06-05");
  assert.equal(r.unlock_banner.amount_yi,20);
  const withdrawn=macroCalendar(ctx,{month:"2025-06",pit_day:"2025-06-07"});
  assert.equal(withdrawn.unlock_banner.snapshot_date,"2025-06-07");
  assert.equal(withdrawn.unlock_banner.amount_yi,null);
  assert.equal(macroCalendar(ctx,{month:"2025-06",pit_day:"2025-06-08"}).unlock_banner.amount_yi,50);
});

test("calendar preview materializes only day candidates plus linked revision histories and matches full PIT", t=>{
  const ctx=context(t), root=path.join(ctx.dataRoot,"fixture"); useRoot(t,root);
  fs.mkdirSync(path.join(root,"data"),{recursive:true});
  const db=new DatabaseSync(path.join(root,"data/market.sqlite"));
  db.exec(`CREATE TABLE event_calendar_entry(event_key TEXT PRIMARY KEY,event_group,calendar_date,kind,issuer,content);
    CREATE TABLE event_calendar_revision(event_key,observed,known_day,source,payload,PRIMARY KEY(event_key,observed));
    CREATE TABLE event_calendar_meta(key,value); CREATE TABLE event_calendar_check(source,checked,note);`);
  const e=db.prepare("INSERT INTO event_calendar_entry VALUES(?,?,?,?,?,?)"), r=db.prepare("INSERT INTO event_calendar_revision VALUES(?,?,?,?,?)");
  const day="2025-06-05", other="2025-07-15";
  const payload=(title:string, date=day, extra:Record<string,unknown>={})=>JSON.stringify({day:date,title,country:"中国",known:day,time:"10:00",url:"https://example.org/event",...extra});
  db.exec("BEGIN");
  for(let i=0;i<1000;i++) {const key=`unrelated-${i}`; e.run(key,"",other,"","",payload(key,other));r.run(key,"2025-06-01T01:00:00Z","2025-06-01","fixture",payload(key,other));}
  e.run("moved","",other,"","",payload("moved later",other));
  r.run("moved","2025-06-04T01:00:00Z","2025-06-04","fixture",payload("original day"));
  r.run("moved","2025-06-06T01:00:00Z","2025-06-06","fixture",payload("moved later",other));
  r.run("revision-only","2025-06-04T01:00:00Z","2025-06-04","fixture",payload("revision only"));
  e.run("entry-only","",day,"","",JSON.stringify({title:"entry fallback date",known:day,time:"09:00"}));
  r.run("superseded","2025-06-04T01:00:00Z","2025-06-04","fixture",payload("must hide",day,{linked:"replacement"}));
  r.run("replacement","2025-06-04T02:00:00Z","2025-06-04","fixture",payload("other day replacement",other));
  r.run("not-yet-superseded","2025-06-04T01:00:00Z","2025-06-04","fixture",payload("still visible",day,{linked:"future-replacement"}));
  r.run("future-replacement","2025-06-06T01:00:00Z","2025-06-06","fixture",payload("future replacement",other));
  e.run("invalid","",other,"","","malformed json");
  db.exec("COMMIT");db.close();
  const full=macroCalendar(ctx,{month:"2025-06",pit_day:day}).month_days[day] ?? [];
  assert.equal(full.length,4); assert.ok(full.some(x=>x.title==="original day"));
  assert.ok(!full.some(x=>x.title==="must hide")); assert.ok(full.some(x=>x.title==="still visible"));
  const d=new LegacyData(ctx);let rows=0;
  const original=d.all.bind(d);d.all=(...args)=>{const out=original(...args);if(args[0].includes("event_calendar_"))rows+=out.length;return out;};
  try {
    assert.deepEqual(calendarPreview(d,day),{calendar_day_count:full.length,calendar_top3:full.slice(0,3).map(({event_key,title,country,topic,time,status,url})=>({event_key,title,country,topic,time,status,url}))});
    assert.ok(rows<50,`preview materialized ${rows} rows for one day`);
    // Reuse the open reader after a WAL commit: a date unrelated in the first
    // request becomes a candidate, and an external linked revision becomes
    // visible. A TTL-only preview cache would miss both changes.
    const writer=new DatabaseSync(d.paths.sqlite);writer.exec("PRAGMA journal_mode=WAL");
    writer.prepare("INSERT INTO event_calendar_revision VALUES(?,?,?,?,?)").run("unrelated-1","2025-06-05T03:00:00Z",day,"fixture",payload("moved onto day"));
    writer.prepare("INSERT INTO event_calendar_revision VALUES(?,?,?,?,?)").run("future-replacement","2025-06-04T02:00:00Z","2025-06-04","fixture",payload("visible replacement",other));
    writer.close();
    const revised=macroCalendar(ctx,{month:"2025-06",pit_day:day}).month_days[day] ?? [];
    assert.ok(revised.some(x=>x.title==="moved onto day")); assert.ok(!revised.some(x=>x.title==="still visible"));
    assert.deepEqual(calendarPreview(d,day),{calendar_day_count:revised.length,calendar_top3:revised.slice(0,3).map(({event_key,title,country,topic,time,status,url})=>({event_key,title,country,topic,time,status,url}))});
  } finally {d.close();}
  // Replace the database inode after closing the reader. Candidate keys and
  // detailed rows must not be reused across the replacement.
  closeIdleLegacyReaders();
  const file=d.paths.sqlite, next=file+".next";
  const checkpoint=new DatabaseSync(file);checkpoint.exec("PRAGMA wal_checkpoint(TRUNCATE)");checkpoint.close();
  fs.copyFileSync(file,next);const replacement=new DatabaseSync(next);
  replacement.prepare("DELETE FROM event_calendar_revision WHERE event_key=?").run("moved");
  replacement.exec("PRAGMA wal_checkpoint(TRUNCATE)");replacement.close();fs.renameSync(next,file);
  const reopened=new LegacyData(ctx);
  try {assert.equal(calendarPreview(reopened,day).calendar_day_count,3);} finally {reopened.close();}
});

test("daily review structure fallback reuses the wider request fundamentals instead of querying width again", async t=>{
  const {ctx}=fixture(t,"unused");
  const original=LegacyData.prototype.all;let widthCalls=0;
  LegacyData.prototype.all=function(...args) {
    if(args[2]==="行情宽度") widthCalls++;
    return original.apply(this,args);
  };
  try {
    const result=await dailyReview(ctx,{date:"2026-12-04"});
    assert.equal(result.meta.resolved_date,"2026-12-04");
    assert.equal(widthCalls,1,"fallback asked for a second overlapping width view");
  } finally {LegacyData.prototype.all=original;}
});

test("snapshot HTTP requires direct loopback Bearer and is not a built-in tool",async t=>{
  const ctx=context(t);
  useRoot(t,path.join(ctx.dataRoot,"absent"));
  const token="test-local-api-token-not-a-credential", bearer={Authorization:`Bearer ${token}`};
  const server=createApiServer(ctx,{token}).listen(0,"127.0.0.1");
  t.after(()=>new Promise<void>((resolve,reject)=>server.close(e=>e ? reject(e) : resolve())));
  await once(server,"listening");
  const port=(server.address() as AddressInfo).port, route="/view/agent_snapshot?scope=portfolio";
  const request=(headers:http.OutgoingHttpHeaders={},method="GET",path=route)=>new Promise<{status:number;body:string;headers:http.IncomingHttpHeaders}>((resolve,reject)=>{
    const req=http.request({hostname:"127.0.0.1",port,path,headers,method},res=>{
      let body=""; res.setEncoding("utf8").on("data",s=>body+=s).on("end",()=>resolve({status:res.statusCode!,body,headers:res.headers}));
    });
    req.once("error",reject);
    req.end();
  });
  const result=await request(bearer);
  assert.equal(result.status,200);
  assert.equal(result.headers["cache-control"],"no-store");
  assert.ok(JSON.parse(result.body).portfolio);
  assert.equal((await request()).status,401);
  assert.equal((await request({Cookie:`${API_COOKIE}=${token}`})).status,401);
  assert.equal((await request({Authorization:"Bearer incorrect"})).status,401);
  // Proxy traffic is never direct, even with an otherwise valid loopback authority.
  const proxied=await request({...bearer,Via:"1.1 vra-ui"});
  assert.equal(proxied.status,403);
  assert.deepEqual(JSON.parse(proxied.body),{error:"local_direct_required"});
  assert.equal((await request({...bearer,Host:"127.0.0.1:1"})).status,403);
  assert.equal((await request({...bearer,Origin:"http://127.0.0.1:1"})).status,403);
  assert.equal((await request({...bearer,Forwarded:"for=192.0.2.10"})).status,403);
  assert.equal((await request({...bearer,"X-Forwarded-Host":"ui.example.test"})).status,403);
  const fetchResult=await fetch(`http://127.0.0.1:${port}${route}`,{headers:bearer});
  assert.equal(fetchResult.status,200);
  assert.equal((await fetchResult.json()).read_only,true);
  assert.equal((await request({...bearer,"Content-Type":"application/json"},"POST")).status,400);
  await assert.rejects(runView(ctx,"agent_snapshot",{scope:"portfolio"},sig),/仅允许本机直连/);
  const index=await request(bearer,"GET","/tools");
  assert.equal(index.status,200);
  assert.doesNotMatch(index.body,/agent_snapshot/);
  assert.ok(assistantTools(ctx).every(tool=>tool.name!=="agent_snapshot"));
  assert.deepEqual(fs.readdirSync(ctx.dataRoot),[]);

  const symbol="600519", start="2025-06-04", end="2025-06-05";
  ledgerInsertMany(ctx,{kind:"trade",records:[
    {symbol,type:"buy",date:start,shares:100,price:10,fee:5},
    {symbol,type:"sell",date:end,shares:100,price:11,fee:5},
  ]});
  async function readonlyPortfolio() {
    const before=tree(ctx.dataRoot), res=await request(bearer);
    assert.equal(res.status,200);
    assert.deepEqual(tree(ctx.dataRoot),before);
    const {journal}=JSON.parse(res.body).portfolio;
    assert.ok(journal?.available && journal.inbox?.available,JSON.stringify(journal));
    return journal.inbox;
  }
  assert.equal((await readonlyPortfolio()).excursion_skipped,1);
  assert.equal(fs.existsSync(path.join(ctx.dataRoot,"mcp")),false);
  const endpoint="tx_kline", out_dir=path.join(ctx.dataRoot,"mcp","default"), raw_ref="raw/extracted_kline.json";
  fs.mkdirSync(path.join(out_dir,"raw"),{recursive:true});
  fs.writeFileSync(path.join(out_dir,raw_ref),JSON.stringify({rows:[{date:start,high:11,low:9},{date:end,high:13,low:10}]}));
  writeSnapshot(ctx.dataRoot,snapshotKey(endpoint,symbol,{period:"day",adjust:"",start,end}),{endpoint,symbol},
    {envelope:{evidence:[{raw_ref}]},out_dir},()=>true);
  const hit=await readonlyPortfolio();
  assert.equal(hit.excursion_skipped,0);
  assert.equal(hit.excursion_available,true);
  assert.equal(fs.existsSync(path.join(ctx.dataRoot,"mcp/default/fetch")),false);
});

test("legacy routes and the three Beijing-time slots are registered",()=>{
  const ids=new Set(listViews().map(v=>v.id));
  for(const id of ["market_sync","daily_review_legacy","market_trends","money_flow","macro_calendar","agent_snapshot"]) assert.ok(ids.has(id),id);
  assert.deepEqual(FINANCE_SCHEDULE.jobs.filter(j=>j.id.startsWith("legacy_sync")).map(j=>[j.id,j.at,j.defaultEnabled]),[
    ["legacy_sync_disclosure_am","08:30",true],["legacy_sync_close","16:00",true],["legacy_sync_disclosure_pm","18:30",true],
  ]);
});

test("已审计逐股归档只补历史缺口：宽度、行业五日和成交额榜可复算，未来日期拒绝", async t => {
  const { ctx, sqlite } = fixture(t, "#!/bin/sh\nexit 0\n");
  const db = new DatabaseSync(sqlite);
  const days = ["2025-06-02","2025-06-03","2025-06-04","2025-06-05","2025-06-06","2025-06-09"];
  try {
    for (const day of days) db.prepare("INSERT INTO calendar_day VALUES('SSE',?,'full')").run(day);
    db.exec(`CREATE TABLE market_daily(trade_date,scope_id,metric,value,status);
      CREATE TABLE market_breadth_daily(trade_date,scope_id,listed_count,up_count,down_count,flat_count,comparable_count,up_ratio);
      CREATE TABLE stock_money_flow_daily(trade_date,symbol,scope_id,board,industry,net_minor,super_net_minor,large_net_minor,
        super_amount_minor,large_amount_minor,small_amount_minor,retail_amount_minor,return_pct);
      CREATE TABLE sina_flow_quality(trade_date,scope_id,traded_count,price_differences,tencent_compared,tencent_differences,
        same_day_sides,side_amount_differences,valuation_snapshot_id,source_through);
      CREATE TABLE vra_review_close(trade_date,kind,payload,PRIMARY KEY(trade_date,kind));`);
    const metric = db.prepare("INSERT INTO market_daily VALUES(?,?,?,?,'observed')");
    const breadth = db.prepare("INSERT INTO market_breadth_daily VALUES(?,?,?,?,?,?,?,?)");
    const stock = db.prepare("INSERT INTO stock_money_flow_daily VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)");
    const quality = db.prepare("INSERT INTO sina_flow_quality VALUES(?,?,?,?,?,?,?,?,?,?)");
    for (const day of days) {
      for (const scope of ["SSE_A","SZSE_A","BSE_TOTAL"]) {
        metric.run(day,scope,"turnover",500_000_000_000);
        metric.run(day,scope,"total_cap",10_000_000_000_000);
        metric.run(day,scope,"float_cap",8_000_000_000_000);
        breadth.run(day,scope,12,null,null,null,null,null);
      }
      let n=0;
      for (const [scope,symbol] of [["SSE_A","sh600001"],["SSE_A","sh600002"],["SSE_A","sh600003"],["SSE_A","sh600004"],["SSE_A","sh600005"],["SSE_A","sh600006"],
        ["SZSE_A","sz000001"],["SZSE_A","sz000002"],["SZSE_A","sz000003"],["SZSE_A","sz000004"],["SZSE_A","sz000005"],["SZSE_A","sz000006"]] as const) {
        n++;
        stock.run(day,symbol,scope,scope,"测试行业",100,40,60,1_000_000_000,1_000_000_000,1_000_000_000,1_000_000_000,n);
      }
      stock.run(day,"sh600007","SSE_A","SSE_A","未分类",100,40,60,1_000_000_000,1_000_000_000,1_000_000_000,1_000_000_000,6.5);
      for (const [scope,count] of [["SSE_A",7],["SZSE_A",6]] as const)
        quality.run(day,scope,count,0,0,0,0,0,1,"2025-06-10T00:00:00Z");
    }
    db.prepare("INSERT INTO vra_review_close VALUES(?,?,?)").run("2025-06-09","shortline_facts",JSON.stringify({
      date:"2025-06-09",limit_up:53,limit_down:7,broken:21,broken_rate:0.284,highest_board:5,boards:{1:38,2:10,3:3,4:1,5:1},
      promotion_base:95,promotion_promoted:10,promotion_rate:0.105,money_effect_sample:108,
      money_effect_median_ret:-0.56,deep_loss5:12,dragon_rows:69,dragon_stocks:59,fetched_at:"2025-06-09T15:40:00+08:00",
    }));
  } finally { db.close(); }

  const review = await dailyReview(ctx, { date: "2025-06-09", market: "ALL" });
  assert.equal(review.stock_dist.source, "stock_archive");
  assert.equal(review.stock_dist.counts_source, "stock_archive");
  const sse = review.market_compare.find(x => x.market === "SSE")!;
  assert.equal(sse.up_count, 7);
  assert.equal(sse.down_count, 0);
  assert.equal(sse.comparable_count, 7);
  assert.equal(review.stock_dist.rows.find(x => x.scope === "HS_ALL")?.median_pct, 6.5);
  assert.equal(review.kpi.median_pct, 6.5);
  assert.ok(review.industry_perf.day_top.length > 0);
  assert.ok(review.industry_perf.day_top[0]!.ew_5d_pct !== null, "五日等权需要 5 个交易日的同口径行业窗口");
  assert.equal(review.history_flows.available, true);
  assert.equal(review.history_flows.unclassified, 1);
  assert.equal(review.history_flows.turnover_top.length, 13);
  assert.equal(review.history_flows.turnover_top.some(x => x.symbol === "sh600007" && x.industry === null), true);
  assert.equal(review.history_flows.net_outflow.length, 0, "单向上涨市场不能把最小的正流入列为流出");
  assert.match(review.industry_perf.note, /未分类 1 只/);
  assert.equal(review.history_flows.buckets.length, 23);
  assert.equal(review.history_flows.buckets.find(x => x.key === 11)!.count, null);
  assert.equal(review.history_flows.bucket_covered, 13);
  assert.equal(review.history_flows.limit_pool_available, true);
  assert.equal(review.history_flows.bucket_exclusive, false);
  assert.equal(review.history_flows.limit_pool_scope, "ALL_A");
  assert.equal(review.history_flows.buckets.find(x => x.key === 5)!.count, 1, "5% 应落在 5~6 档");
  assert.equal(review.history_flows.buckets.find(x => x.key === 10)!.count, 3, "10/11/12% 应落在 >9% 档，不冒充涨停");
  assert.equal(review.shortline_history.available, true);
  assert.equal(review.shortline_history.limit_up, 53);
  assert.equal(review.shortline_history.dragon_stocks, 59);
  assert.deepEqual(review.shortline_history.boards.map(x => [x.board, x.count]), [[1,38],[2,10],[3,3],[4,1],[5,1]]);
  assert.equal(review.meta.gaps.some(g => /本地 PIT/.test(g)), true);
  const structureDir = path.join(path.dirname(sqlite), "raw/daily-structure");
  fs.mkdirSync(structureDir, {recursive:true});
  const singleDayFile = path.join(structureDir, "2025-06-09.json");
  fs.writeFileSync(singleDayFile, JSON.stringify({windows:{"2025-06-09":{sectors:[["测试行业",12,9,100]]}}}));
  const singleDay = await dailyReview(ctx, {date:"2025-06-09",market:"ALL"});
  assert.equal(singleDay.industry_perf.day_top[0]?.ew_day_pct, 9);
  assert.equal(singleDay.industry_perf.cum5_top[0]?.ew_5d_pct, review.industry_perf.cum5_top[0]?.ew_5d_pct);
  assert.match(singleDay.industry_perf.note, /连续五个交易日/);
  fs.unlinkSync(singleDayFile);
  invalidateLegacyCache();
  const partialDb = new DatabaseSync(sqlite);
  partialDb.exec("DELETE FROM sina_flow_quality WHERE trade_date='2025-06-04'");
  partialDb.close();
  const partial = await dailyReview(ctx, { date: "2025-06-09", market: "ALL" });
  assert.equal(partial.industry_perf.day_top[0]!.ew_5d_pct, null, "缺一天审计不能让整窗五日等权通过");
  assert.match(partial.industry_perf.note, /4\/5/);

  const scopeDb = new DatabaseSync(sqlite);
  scopeDb.exec("DELETE FROM sina_flow_quality WHERE trade_date='2025-06-09' AND scope_id='SZSE_A'");
  scopeDb.close();
  const checkDb = new DatabaseSync(sqlite);
  assert.equal(checkDb.prepare("SELECT count(*) n FROM sina_flow_quality WHERE trade_date='2025-06-09' AND scope_id='SZSE_A'").get()!.n, 0);
  checkDb.close();
  const oneScope = await dailyReview(ctx, { date: "2025-06-09", market: "ALL" });
  assert.equal(oneScope.market_compare.find(x => x.market === "SSE")!.up_count, 7, "SSE 自己的审计仍可用");
  assert.equal(oneScope.market_compare.find(x => x.market === "SZSE")!.up_count, null, "SZSE 缺审计不能借 SSE 的");
  assert.equal(oneScope.industry_perf.day_top[0]?.ew_5d_pct ?? null, null, "单所缺审计不能让沪深行业窗口通过");
  await assert.rejects(dailyReview(ctx, { date: "2099-01-01" }), /未来日期/);
  await assert.rejects(dailyReview(ctx, { date: "2020-01-01" }), /早于归档起点/);
});

test("21档与涨跌停池分开展示；不做无个券交集的扣减，分所不混入全国池", () => {
  const keys = Array.from({length:23},(_,i)=>11-i);
  const counts: Record<number,number> = {11:0,10:8,9:0,8:0,7:0,6:0,5:0,4:0,3:0,2:0,1:0,0:0,"-1":0,"-2":0,"-3":0,"-4":0,"-5":0,"-6":0,"-7":0,"-8":0,"-9":0,"-10":3,"-11":0};
  const flows = { available:true, stocks:11, buckets:keys.map(key=>({key,label:String(key),count:counts[key] ?? 0})),
    bucket_covered:11, bucket_unknown:0, bucket_scope:"ALL", bucket_sample:11, bucket_exclusive:false,
    limit_pool_scope:null, limit_pool_available:false, note:"base" };
  const all = applyPoolBuckets(flows, {available:true,date:"2026-12-09",limit_up:5,limit_down:2}, "ALL", "2026-12-09");
  assert.equal(all.bucket_exclusive, false, "没有个券交集证据，不能宣称互斥");
  assert.equal(all.limit_pool_available, true);
  assert.equal(all.limit_pool_scope, "ALL_A");
  assert.equal(all.buckets.find(x=>x.key===11)!.count, 0, "独立池不塞进21档");
  assert.equal(all.buckets.find(x=>x.key===10)!.count, 8, "不按数量误扣 >9% 档");
  assert.equal(all.buckets.find(x=>x.key===-10)!.count, 3, "不按数量误扣 <-9% 档");
  assert.equal(all.buckets.reduce((n,b)=>n+b.count,0), 11);
  const sse = applyPoolBuckets(flows, {available:true,date:"2026-12-09",limit_up:5,limit_down:2}, "SSE", "2026-12-09");
  assert.equal(sse.bucket_exclusive, false);
  assert.equal(sse.limit_pool_scope, null);
  assert.equal(sse.buckets.find(x=>x.key===10)!.count, 8);
});

test("含 ALL_A 的 flow_day 按三所严格校验且命中不扫逐股；单日坏缓存在按日回退", async t => {
  const { ctx, sqlite } = fixture(t, "#!/bin/sh\nexit 0\n");
  const day = "2026-12-09", other = "2026-12-08";
  const db = new DatabaseSync(sqlite);
  db.exec(`CREATE TABLE market_daily(trade_date,scope_id,metric,value,status);
    CREATE TABLE market_breadth_daily(trade_date,scope_id,listed_count,up_count,down_count,flat_count,comparable_count,up_ratio);
    CREATE TABLE stock_money_flow_daily(trade_date,symbol,scope_id,industry,return_pct,super_amount_minor,large_amount_minor,small_amount_minor,retail_amount_minor);
    CREATE TABLE sina_flow_quality(trade_date,scope_id,traded_count);
    CREATE TABLE vra_review_close(trade_date,kind,payload,PRIMARY KEY(trade_date,kind));
    CREATE TABLE review_fact_revision(trade_date,version,PRIMARY KEY(trade_date));`);
  const q = db.prepare("INSERT INTO sina_flow_quality VALUES(?,?,?)");
  for (const scope of ["ALL_A","SSE_A","SZSE_A","BSE_TOTAL"]) q.run(day, scope, 2);
  q.run(other, "ALL_A", 2); q.run(other, "SSE_A", 2);
  const s = db.prepare("INSERT INTO stock_money_flow_daily VALUES(?,?,?,?,?,?,?,?,?)");
  for (const [scope, syms, rate] of [[ "SSE_A",["sh600001","sh600002"],1],["SZSE_A",["sz000001","sz000002"],-1],["BSE_TOTAL",["bj830001","bj830002"],0]] as const) {
    for (const sym of syms) s.run(day,sym,scope,"测试行业",rate,100,100,100,100);
  }
  // other day exists only for per-day fallback; no flow_day cache row.
  s.run(other,"sh600001","SSE_A","测试行业",2,100,100,100,100);
  s.run(other,"sh600002","SSE_A","测试行业",2,100,100,100,100);
  const breadth = { SSE_A:{covered:2,up:1,down:1,flat:0,median:1,above3:0,below3:0},
    SZSE_A:{covered:2,up:1,down:1,flat:0,median:-1,above3:0,below3:0},
    BSE_TOTAL:{covered:2,up:0,down:0,flat:2,median:0,above3:0,below3:0} };
  const payload = {schema:1,date:day,revision:0,breadth,industries:[{industry:"测试行业",stock_count:6,ew_day_pct:0,amount:600}],
    combinedMedian:0,auditedScopes:["SSE_A","SZSE_A","BSE_TOTAL"],validScopes:["SSE_A","SZSE_A","BSE_TOTAL"],unknownCount:0,unknownAmount:0};
  db.prepare("INSERT INTO vra_review_close VALUES(?,?,?)").run(day,"flow_day",JSON.stringify(payload));
  db.close();
  let d = new LegacyData(ctx,false);
  const hit = flowArchive(d, day, day).get(day)!;
  assert.equal(hit.breadth.get("SSE_A")!.covered, 2);
  assert.equal(hit.breadth.get("BSE_TOTAL")!.flat, 2);
  const f = fundamentals(d, day, day);
  assert.equal(f.breadth(day, "SSE_A")!.up_count, 1, "ALL_A 不能使三所缓存校验失败");
  d.close();
  // Force recompute by deleting the cache row; stock rows are still present.
  let db2 = new DatabaseSync(sqlite);
  db2.prepare("DELETE FROM vra_review_close WHERE trade_date=? AND kind='flow_day'").run(day);
  db2.close();
  d = new LegacyData(ctx,false); const recomputed = flowArchive(d, day, day).get(day)!; d.close();
  assert.deepEqual(recomputed.validScopes, hit.validScopes);
  assert.equal(recomputed.breadth.get("SSE_A")!.covered, hit.breadth.get("SSE_A")!.covered);
  assert.equal(recomputed.breadth.get("SSE_A")!.median_pct, hit.breadth.get("SSE_A")!.median_pct);
  assert.equal(recomputed.industries.length, hit.industries.length);
  // A malformed industry row invalidates the whole day rather than silently
  // dropping one industry and returning a partial list as complete.
  db2 = new DatabaseSync(sqlite);
  const badIndustry = { ...payload, industries: [{ ...payload.industries[0], amount: null }] };
  db2.prepare("INSERT INTO vra_review_close VALUES(?,?,?) ON CONFLICT(trade_date,kind) DO UPDATE SET payload=excluded.payload").run(day,"flow_day",JSON.stringify(badIndustry));
  db2.close();
  d = new LegacyData(ctx,false); const recovered = flowArchive(d, day, day).get(day)!; d.close();
  assert.equal(recovered.industries.length, 1, "损坏行业行必须回退重算，不能静默截掉");
  // Reinsert valid cache, then delete all stock rows: a cache hit must not scan them.
  db2 = new DatabaseSync(sqlite);
  db2.prepare("INSERT INTO vra_review_close VALUES(?,?,?) ON CONFLICT(trade_date,kind) DO UPDATE SET payload=excluded.payload").run(day,"flow_day",JSON.stringify(payload));
  db2.prepare("DELETE FROM stock_money_flow_daily WHERE trade_date=?").run(day);
  // The DELETE trigger bumps revision; reset it to the prepared cache's
  // revision to test the cache-hit/no-scan path in isolation.
  db2.prepare("DELETE FROM review_fact_revision WHERE trade_date=?").run(day);
  db2.close();
  d = new LegacyData(ctx,false); const cached = flowArchive(d, day, day).get(day)!;
  const cachedFund = fundamentals(d, day, day);
  d.close();
  assert.equal(cached.breadth.get("SSE_A")!.covered, 2);
  assert.equal(cached.industries[0]!.industry, "测试行业");
  assert.equal(cachedFund.breadth(day, "SSE_A")!.up_count, 1, "fundamentals 也命中且不扫已删逐股");
  // one day has cache, the other must be computed independently, not discard the window.
  d = new LegacyData(ctx,false); const both = flowArchive(d, other, day); d.close();
  console.log("BOTH_DEBUG", [...both.keys()], [...both.entries()].map(([k,v])=>[k,[...v.breadth.keys()]]));
  assert.equal(both.get(day)!.breadth.get("SSE_A")!.covered, 2, "cached day survives");
  assert.equal(both.get(other)!.breadth.get("SSE_A")!.covered, 2, "missing day falls back per-day");
});

test("每日复盘请求意图与上海日一致，历史模块不受库尾追加影响", async t => {
  const {ctx,sqlite}=fixture(t,"#!/bin/sh\nexit 0\n");
  t.mock.timers.enable({apis:["Date"],now:new Date("2026-12-11T02:00:00Z")});
  const sql=new DatabaseSync(sqlite);
  sql.exec(`DELETE FROM calendar_day; DELETE FROM index_daily;
    ALTER TABLE index_daily ADD open_points; ALTER TABLE index_daily ADD high_points;
    ALTER TABLE index_daily ADD low_points; ALTER TABLE index_daily ADD close_points;
    ALTER TABLE index_daily ADD previous_close_points;
    CREATE TABLE vra_review_close(trade_date,kind,payload,PRIMARY KEY(trade_date,kind));
    CREATE TABLE stock_money_flow_daily(trade_date,symbol,scope_id,board,industry,net_minor,super_net_minor,large_net_minor,
        super_amount_minor,large_amount_minor,small_amount_minor,retail_amount_minor,return_pct);
    CREATE TABLE sina_flow_quality(trade_date,scope_id,traded_count,price_differences,tencent_compared,tencent_differences,
        same_day_sides,side_amount_differences,valuation_snapshot_id,source_through);`);
  const insert=sql.prepare("INSERT INTO index_daily VALUES('000001.SH',?,10,12,9,11,10)");
  const calendar=sql.prepare("INSERT INTO calendar_day VALUES('SSE',?,'full')");
  const session=(day:string)=>{calendar.run(day);insert.run(day);};
  const facts=sql.prepare("INSERT INTO vra_review_close VALUES(?,'shortline_facts',?)");
  const days=["2026-12-04","2026-12-07","2026-12-08","2026-12-09"];
  const withoutNav=(r:Awaited<ReturnType<typeof dailyReview>>)=>{
    const {calendar_nav,meta,...modules}=r;
    const {db_latest_day,...rest}=meta;
    return {...modules,meta:rest};
  };
  session(days[0]!);
  for(const [i,day] of days.slice(0,-1).entries()) {
    facts.run(day,JSON.stringify({date:day,limit_up:i===0?0:5,limit_down:i===0?0:null,
      highest_board:i===0?0:2,boards:i===0?{}:{1:3,2:2},dragon_rows:i===0?0:6,dragon_stocks:i===0?0:null}));
    if(i>0) {
      sql.prepare("INSERT INTO stock_money_flow_daily VALUES(?, 'sh600001','SSE_A','SSE_A','测试',0,0,0,100,100,100,100,0)").run(day);
      sql.prepare("INSERT INTO sina_flow_quality VALUES(?, 'SSE_A',1,0,0,0,0,0,1,?)").run(day,day);
    }
    const markets=["ALL","SSE","SZSE","BSE"];
    const before=await Promise.all(markets.map(market=>dailyReview(ctx,{date:day,market})));
    const tail=before[0]!;
    assert.equal(tail.meta.is_historical,true);
    assert.equal(tail.meta.db_latest_day,day);
    assert.equal(tail.shortline_history.limit_up,i===0?0:5);
    assert.equal(tail.shortline_history.dragon_rows,i===0?0:6);
    assert.equal(tail.history_flows.available,i>0);
    assert.equal(tail.history_flows.buckets.find(b=>b.key===0)?.count,i>0?1:null);
    assert.equal(tail.history_flows.buckets.find(b=>b.key===1)?.count,i>0?0:null);
    assert.equal(tail.shortline_history.boards_complete,true);
    assert.equal(tail.trend_indices.rows.find(r=>r.code==="000001.SH")?.close,11);
    const sse=before[1]!;
    assert.equal(sse.shortline_history.limit_up,null);
    assert.equal(sse.shortline_history.dragon_rows,null);
    session(days[i+1]!);
    for(const [j,market] of markets.entries()) {
      const after=await dailyReview(ctx,{date:day,market});
      assert.deepEqual(withoutNav(after),withoutNav(before[j]!));
    }
  }
  const weekend=await dailyReview(ctx,{date:"2026-12-06"});
  assert.equal(weekend.meta.resolved_date,"2026-12-04");
  assert.equal(weekend.meta.is_historical,true);
  assert.equal(weekend.shortline_history.limit_up,0);
  const missing=await dailyReview(ctx,{date:"2026-12-09"});
  assert.equal(missing.shortline_history.available,false);
  const lag=await dailyReview(ctx,{date:"2026-12-10"});
  assert.equal(lag.meta.is_historical,true);
  assert.equal(lag.meta.resolved_date,"2026-12-09");
  for(const date of [undefined,"2026-12-11"]) {
    const live=await dailyReview(ctx,date?{date}:{});
    assert.equal(live.meta.is_historical,false);
    assert.equal(live.trend_indices.rows.length,0);
  }
  await assert.rejects(dailyReview(ctx,{date:"2026-12-12"}),/未来/);
  sql.close();
});

test("普通市场同步入口重放现有收盘快照并去重，无需手工指定回补日", async t=>{
  const {ctx,sqlite}=fixture(t,"#!/bin/sh\nexit 0\n");
  const snapshots=path.join(ctx.dataRoot,"snapshots");
  fs.mkdirSync(snapshots);
  for(const day of ["2026-12-04","2026-12-07"]) {
    const fields: Record<string, [string,number][]> = {
      cn_shortline_daily:[["limit_up_count",1],["ladder_highest",1],["promotion_base",0],["promotion_promoted",0],["loss_deep5_count",0],["money_effect_sample",1],["money_effect_median_ret",0]],
      em_limit_up_sentiment:[["limit_up_count",1],["limit_down_count",0],["break_board_count",0]],
      em_zt_pool:[["limit_up_pool_count",1],["pool_limit_days",1]],
      em_yzt_pool:[["yesterday_limit_up_pool_count",1],["pool_change_pct",0]],
      em_daily_dragon_tiger:[["dragon_tiger_market_count",0],["dragon_tiger_market_stocks",0]],
    };
    fs.mkdirSync(path.join(snapshots,"raw"),{recursive:true});
    for(const [script,values] of Object.entries(fields)) {
      const raw_ref = "raw/"+script+"-"+day+".json";
      fs.writeFileSync(path.join(snapshots,raw_ref),JSON.stringify({day,values}));
      fs.writeFileSync(path.join(snapshots,script+"-"+day+".json"),JSON.stringify({
        payload:{envelope:{script,status:"ok",fetched_at:day+"T16:00:00+08:00",extra:{date:day},evidence:values.map(([field,value])=>({field,value,period:day,raw_ref}))}},
      }));
    }
  }
  const calls: string[]=[];
  const runner:typeof import("../src/finance/legacy/db.ts").runProcess=async (_file,args,opts)=>{
    if(args[1]!=="stock_market.review_facts") return {code:0,stdout:"mock unrelated sync",stderr:"",timedOut:false};
    const run=spawnSync(path.join(repoRoot,"runtime/python/bin/python3"),args,{cwd:repoRoot,env:opts.env,encoding:"utf8"});
    calls.push(run.stdout);
    return {code:run.status,stdout:run.stdout,stderr:run.stderr,timedOut:false};
  };
  for(let round=0;round<2;round++) {
    assert.equal(triggerMarketSync(ctx,"market_close",{runner,now:new Date("2026-12-07T08:00:00Z"),scheduledDay:latest}).accepted,true);
    await until(()=>!marketSyncStatus(ctx).running,"sync did not conclude");
    const result=JSON.parse(calls[round]!);
    assert.equal(result.replay.written,round===0?2:0);
    assert.deepEqual(result.rolling.attempted,[]);
  }
  const db=new DatabaseSync(sqlite);
  assert.equal(db.prepare("SELECT count(*) n FROM vra_review_close WHERE kind='shortline_facts'").get()?.n,2);
  db.close();
});

test("historical Sina-history-roster flowQualityNote uses independent roster wording instead of Eastmoney", async t => {
  const {ctx,sqlite}=fixture(t,"unused");
  const db=new DatabaseSync(sqlite);
  db.exec(`INSERT INTO index_daily VALUES ('000001.SH','2026-12-07');
    CREATE TABLE source_snapshot(snapshot_id INTEGER PRIMARY KEY, provider TEXT);
    INSERT INTO source_snapshot VALUES (99,'Sina-history-roster');
    CREATE TABLE market_money_flow_daily(trade_date,dimension,scope_id,net_minor,super_net_minor,large_net_minor);
    INSERT INTO market_money_flow_daily VALUES ('2026-12-07','market','SSE_A',300,100,200);
    CREATE TABLE stock_money_flow_daily(trade_date,symbol,scope_id,board,industry,net_minor,super_net_minor,large_net_minor,
      super_amount_minor,large_amount_minor,small_amount_minor,retail_amount_minor,return_pct);
    INSERT INTO stock_money_flow_daily VALUES ('2026-12-07','sh600001','SSE_A','SSE_MAIN_A','银行',300,100,200,900,900,0,0,2.5);
    CREATE TABLE sina_flow_quality(trade_date,scope_id,traded_count,price_differences,tencent_compared,tencent_differences,
      same_day_sides,side_amount_differences,valuation_snapshot_id,source_through);
    INSERT INTO sina_flow_quality VALUES ('2026-12-07','SSE_A',10,4,0,0,0,0,99,'2026-12-12T00:00:00Z');`);
  db.close();
  const res=await moneyFlow(ctx,{date:'2026-12-07',market:'SSE',industry:'银行'});
  const note=res.plain_summary.source_note ?? '';
  assert.match(note,/以独立历史名册为准.*4\/10.*与独立收盘价不同.*日内高低区间核验/);
  assert.doesNotMatch(note,/东财/);
});

test("publicHistory exposes extended free_pool_summary fields and tolerates legacy schema", async t => {
  const {ctx,sqlite}=fixture(t,"unused");
  const db=new DatabaseSync(sqlite);
  db.exec(`CREATE TABLE free_pool_summary(
    trade_date TEXT NOT NULL, provider TEXT NOT NULL, limit_up INTEGER NOT NULL, limit_down INTEGER NOT NULL,
    broken INTEGER NOT NULL, highest_board INTEGER, first_base INTEGER, first_promoted INTEGER, listed_match INTEGER,
    artifact_sha256 TEXT NOT NULL, multi_board_count INTEGER, yesterday_size INTEGER, returned_size INTEGER,
    mean_return_pct REAL, median_return_pct REAL, deep_loss5 INTEGER, PRIMARY KEY(trade_date,provider));
    INSERT INTO free_pool_summary VALUES('2024-12-31','BaoStock',45,6,12,5,40,8,1,'sha',10,50,48,1.85,1.2,4);`);
  db.close();
  const d=new LegacyData(ctx);
  try {
    const pub = publicHistory(d, "2024-12-31");
    assert.ok(pub);
    assert.equal(pub.pools.length, 1);
    const p = pub.pools[0]!;
    assert.equal(p.provider, "BaoStock");
    assert.equal(p.multi_board_count, 10);
    assert.equal(p.yesterday_size, 50);
    assert.equal(p.returned_size, 48);
    assert.equal(p.mean_return_pct, 1.85);
    assert.equal(p.median_return_pct, 1.2);
    assert.equal(p.deep_loss5, 4);
  } finally { d.close(); }
});

test("moneyFlow reads sector_daily_stats and security_name_span with exact parity when stock_money_flow_daily is pruned", async t => {
  const {ctx,sqlite}=fixture(t,"unused");
  const db=new DatabaseSync(sqlite);
  db.exec(`INSERT INTO index_daily VALUES ('000001.SH','2026-12-07');
    CREATE TABLE market_money_flow_daily(trade_date,dimension,scope_id,net_minor,super_net_minor,large_net_minor);
    INSERT INTO market_money_flow_daily VALUES ('2026-12-07','market','ALL_A',900,650,350);
    CREATE TABLE stock_money_flow_daily(trade_date,symbol,scope_id,board,industry,net_minor,super_net_minor,large_net_minor,
      super_amount_minor,large_amount_minor,small_amount_minor,retail_amount_minor,return_pct);
    CREATE TABLE sina_flow_quality(trade_date,scope_id,traded_count,price_differences,tencent_compared,tencent_differences,
      same_day_sides,side_amount_differences,valuation_snapshot_id,source_through);
    INSERT INTO sina_flow_quality VALUES ('2026-12-07','ALL_A',3,0,0,0,3,0,1,'2026-12-08T00:00:00Z');
    CREATE TABLE security_name_span(symbol TEXT, security_name TEXT, valid_from TEXT, valid_to TEXT, source_provider TEXT, source_sha256 TEXT, PRIMARY KEY(symbol,valid_from));
    INSERT INTO security_name_span VALUES ('sh600001','浦发银行','2020-01-01','2026-12-31','SSE','sha');
    CREATE TABLE sector_daily_stats(
      trade_date TEXT, market_scope TEXT, dimension TEXT, scope_id TEXT,
      stock_count INTEGER, traded_count INTEGER, net_minor INTEGER, super_net_minor INTEGER, large_net_minor INTEGER,
      amount_minor INTEGER, covered INTEGER, positive INTEGER, top3_minor INTEGER,
      comparable INTEGER, up_count INTEGER, ew_return_pct REAL, top_buy_json TEXT, top_sell_json TEXT,
      PRIMARY KEY(trade_date,market_scope,dimension,scope_id));
    INSERT INTO sector_daily_stats VALUES (
      '2026-12-07','ALL_A','industry','银行',4,3,900,650,350,5700,3,2,1300,3,2,1.333333,
      '[{"symbol":"sh600001","large_net":9,"return_pct":2,"amount":30}]',
      '[{"symbol":"sh600002","large_net":-3,"return_pct":-1,"amount":15}]'
    );
    INSERT INTO sector_daily_stats VALUES (
      '2026-12-07','ALL_A','board','SSE_MAIN_A',3,2,500,400,200,4500,2,1,900,2,1,0.5,NULL,NULL
    );`);
  db.close();
  const res = await moneyFlow(ctx, { date: "2026-12-07", market: "ALL", industry: "银行" });
  assert.equal(res.latest_detail_date, "2026-12-07");
  assert.equal(res.boards.length, 1);
  assert.equal(res.boards[0]!.name, "沪市主板");
  assert.equal(res.industries.length, 1);
  assert.equal(res.industries[0]!.name, "银行");
  assert.equal(res.industries[0]!.large_net, 10);
  assert.equal(res.industries[0]!.total_net, 9);
  assert.ok(res.drilldown);
  assert.equal(res.drilldown.top_buy[0]!.symbol, "sh600001");
  assert.equal(res.drilldown.top_buy[0]!.name, "浦发银行");
  assert.equal(res.drilldown.top_sell[0]!.symbol, "sh600002");
});

test("marketSyncAct validates years (1..10) and storage (compact|full) strictly", t => {
  const {ctx}=fixture(t,"unused");
  assert.throws(() => marketSyncAct(ctx, { scope: "range", years: 0 }), /回溯年限必须为 1 到 10 的整数/);
  assert.throws(() => marketSyncAct(ctx, { scope: "range", years: 11 }), /回溯年限必须为 1 到 10 的整数/);
  assert.throws(() => marketSyncAct(ctx, { scope: "range", years: 2.5 }), /回溯年限必须为 1 到 10 的整数/);
  assert.throws(() => marketSyncAct(ctx, { scope: "range", years: 3, storage: "invalid" }), /存储模式必须为 compact 或 full/);
});

test("marketSyncAct prune_preview and prune_apply enforce validation, lock exclusion, and sync-prefs downgrade", async t => {
  const { ctx, sqlite } = fixture(t, "unused");
  // 1. Validation checks
  assert.throws(() => marketSyncAct(ctx, { action: "prune_preview" }), /必须且只能指定保留年限/);
  assert.throws(() => marketSyncAct(ctx, { action: "prune_preview", keep_years: 0 }), /保留年限必须为 1 到 9 的整数/);
  assert.throws(() => marketSyncAct(ctx, { action: "prune_preview", keep_years: 10 }), /保留年限必须为 1 到 9 的整数/);
  assert.throws(() => marketSyncAct(ctx, { action: "prune_preview", keep_years: 3, cold_stock_only: true }), /必须且只能指定保留年限/);
  assert.throws(() => marketSyncAct(ctx, { action: "prune_apply", keep_years: 3 }), /confirm=true/);
  assert.throws(() => marketSyncAct(ctx, { action: "prune_apply", keep_years: 3, confirm: false }), /confirm=true/);

  // Seed sync-prefs.json with years=8
  const syncFile = syncStore(sqlite)!;
  fs.mkdirSync(path.dirname(syncFile), { recursive: true });
  const prefsFile = path.join(path.dirname(syncFile), "sync-prefs.json");
  fs.writeFileSync(prefsFile, JSON.stringify({ years: 8, storage: "compact" }), "utf8");

  const fakeRunner = async (_cmd: string, args: string[]): Promise<ProcessResult> => {
    if (args.includes("--preview")) {
      return {
        code: 0, timedOut: false, stderr: "",
        stdout: JSON.stringify({
          mode: "keep_years", keep_years: 3, cutoff_day: "2023-12-04", ma_buffer_day: "2022-11-10",
          latest_day: "2026-12-04", days_to_delete: 500, total_rows_to_delete: 12000,
          table_counts: { market_daily: 12000 }, dated_names_files_to_delete: 0, dated_names_bytes: 0,
          current_db_bytes: 10485760, estimated_reclaim_bytes: 5242880, skipped_days: {}, has_deletable_data: true,
        }),
      };
    }
    return {
      code: 0, timedOut: false, stderr: "",
      stdout: JSON.stringify({
        mode: "keep_years", keep_years: 3, before_bytes: 10485760, after_bytes: 4194304,
        reclaimed_bytes: 6291456, cutoff_day: "2023-12-04", ma_buffer_day: "2022-11-10",
        deleted_days: 500, deleted_rows_by_table: { market_daily: 12000 }, deleted_dated_names: 0, vacuumed: true,
      }),
    };
  };

  // 2. Preview succeeds
  const preview = await marketSyncAct(ctx, { action: "prune_preview", keep_years: 3 }, { runner: fakeRunner }) as Record<string, unknown>;
  assert.equal(preview.mode, "keep_years");
  assert.equal(preview.days_to_delete, 500);
  assert.equal(preview.has_deletable_data, true);

  // 3. Lock exclusion: while sync lock is held, prune_apply rejects with already_running
  const heldLease = claimSync(syncFile, () => ({ running: true, current_scope: "all", last_run_at: new Date().toISOString(), tasks: [] }));
  assert.ok(heldLease);
  await assert.rejects(
    async () => marketSyncAct(ctx, { action: "prune_apply", keep_years: 3, confirm: true }, { runner: fakeRunner }),
    (err: unknown) => err instanceof Error && "code" in err && (err as { code: string }).code === "already_running",
  );
  heldLease.finish({ running: false, current_scope: null, last_run_at: new Date().toISOString(), tasks: [] });

  // 4. Apply succeeds and auto-downgrades sync-prefs.json years from 8 -> 3
  const applied = await marketSyncAct(ctx, { action: "prune_apply", keep_years: 3, confirm: true }, { runner: fakeRunner }) as {
    accepted: boolean;
    result: Record<string, unknown>;
    status: { prefs: { years: number; storage: string } };
  };
  assert.equal(applied.accepted, true);
  assert.equal(applied.result.reclaimed_bytes, 6291456);
  assert.equal(applied.status.prefs.years, 3);
  const savedPrefs = JSON.parse(fs.readFileSync(prefsFile, "utf8")) as { years: number; storage: string };
  assert.equal(savedPrefs.years, 3);
  assert.equal(savedPrefs.storage, "compact");
});

test("compressed vra_review_close ZLIB blobs decode transparently in dailyReview", async t => {
  const { ctx, sqlite } = fixture(t, "unused");
  const db = new DatabaseSync(sqlite);
  db.exec(`
    CREATE TABLE vra_review_close(trade_date TEXT, kind TEXT, payload TEXT, PRIMARY KEY(trade_date, kind)) WITHOUT ROWID;
    INSERT INTO index_daily VALUES ('000001.SH', '2026-12-07');
  `);
  const marginObj = {
    schema: 2,
    kind: "margin_balance",
    date: "2026-12-07",
    balance: 18500.25,
    financing_balance: 18400.15,
    securities_balance: 100.1,
    financing_buy: 1200.5,
    financing_net_buy: 45.2,
    financing_float_pct: 2.31,
    source_window: ["2026-11-01", "2026-12-07"],
    status: "complete",
    padding: "压缩测试重复内容".repeat(40),
  };
  const encoded = encodePayload(marginObj);
  assert.ok(Buffer.isBuffer(encoded), "expected payload to be ZLIB compressed");
  db.prepare("INSERT INTO vra_review_close VALUES (?, ?, ?)").run("2026-12-07", "margin_balance", encoded);
  db.close();

  const rev = await dailyReview(ctx, { date: "2026-12-07", market: "ALL" });
  const m = rev.margin_history as { balance?: number; source_window?: [string, string] | null } | undefined;
  assert.ok(m);
  assert.equal(m.balance, 18500.25);
  assert.deepEqual(m.source_window, ["2026-11-01", "2026-12-07"]);
});

test("moneyFlow reads sector_daily_stats v2 dictionary and compressed top_flows_blob with drilldown parity", async t => {
  const { ctx, sqlite } = fixture(t, "unused");
  const db = new DatabaseSync(sqlite);
  db.exec(`
    INSERT INTO index_daily VALUES ('000001.SH', '2026-12-07');
    CREATE TABLE market_money_flow_daily(trade_date,dimension,scope_id,net_minor,super_net_minor,large_net_minor);
    INSERT INTO market_money_flow_daily VALUES ('2026-12-07','national','ALL_A',900,650,350);
    CREATE TABLE stock_money_flow_daily(trade_date,symbol,scope_id,board,industry,net_minor,super_net_minor,large_net_minor,
      super_amount_minor,large_amount_minor,small_amount_minor,retail_amount_minor,return_pct);
    CREATE TABLE security_name_span(symbol TEXT NOT NULL, security_name TEXT NOT NULL, valid_from TEXT NOT NULL, valid_to TEXT,
      source_provider TEXT NOT NULL, source_sha256 TEXT, PRIMARY KEY(symbol, valid_from)) WITHOUT ROWID;
    INSERT INTO security_name_span VALUES ('sh600001','浦发银行','2026-12-01','2026-12-31','test',NULL);
    INSERT INTO security_name_span VALUES ('sh600002','华夏银行','2026-12-01','2026-12-31','test',NULL);
    CREATE TABLE sector_dict(
      sector_id INTEGER PRIMARY KEY AUTOINCREMENT,
      dimension TEXT NOT NULL,
      scope_id TEXT NOT NULL,
      UNIQUE(dimension, scope_id)
    );
    INSERT INTO sector_dict(sector_id, dimension, scope_id) VALUES (1, 'board', 'SSE_MAIN_A'), (2, 'industry', '银行');
    CREATE TABLE sector_daily_stats(
      trade_date TEXT NOT NULL, market_scope_id INTEGER NOT NULL, sector_id INTEGER NOT NULL,
      stock_count INTEGER NOT NULL, traded_count INTEGER NOT NULL, net_minor INTEGER, super_net_minor INTEGER,
      large_net_minor INTEGER, amount_minor INTEGER, covered INTEGER, positive INTEGER, top3_minor INTEGER,
      comparable INTEGER, up_count INTEGER, ew_return_pct REAL, top_flows_blob BLOB,
      PRIMARY KEY(trade_date, market_scope_id, sector_id)
    ) WITHOUT ROWID;
    INSERT INTO sector_daily_stats VALUES ('2026-12-07', 0, 1, 2, 2, 900, 650, 350, 5700, 2, 1, 900, 2, 1, 1.5, NULL);
  `);
  const topFlowsBlob = Buffer.concat([
    ZLIB_MAGIC,
    deflateSync(Buffer.from(JSON.stringify([
      [["sh600001", 9.0, 2.0, 30.0]],
      [["sh600002", -3.0, -1.0, 15.0]],
    ]), "utf8"), { level: 6 }),
  ]);
  assert.ok(Buffer.isBuffer(topFlowsBlob));
  db.prepare(
    "INSERT INTO sector_daily_stats VALUES ('2026-12-07', 0, 2, 2, 2, 900, 650, 350, 5700, 2, 1, 900, 2, 1, 1.5, ?)",
  ).run(topFlowsBlob);
  db.close();

  const res = await moneyFlow(ctx, { date: "2026-12-07", market: "ALL", industry: "银行" });
  assert.equal(res.latest_detail_date, "2026-12-07");
  assert.equal(res.boards.length, 1);
  assert.equal(res.boards[0]!.name, "沪市主板");
  assert.equal(res.industries.length, 1);
  assert.equal(res.industries[0]!.name, "银行");
  assert.equal(res.industries[0]!.large_net, 10);
  assert.equal(res.industries[0]!.total_net, 9);
  assert.ok(res.drilldown);
  assert.equal(res.drilldown.top_buy.length, 1);
  assert.equal(res.drilldown.top_buy[0]!.symbol, "sh600001");
  assert.equal(res.drilldown.top_buy[0]!.name, "浦发银行");
  assert.equal(res.drilldown.top_buy[0]!.large_net, 9);
  assert.equal(res.drilldown.top_sell.length, 1);
  assert.equal(res.drilldown.top_sell[0]!.symbol, "sh600002");
  assert.equal(res.drilldown.top_sell[0]!.name, "华夏银行");
});

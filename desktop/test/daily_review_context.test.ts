import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";
import { chatStream } from "../src/verticals/finance/lib/llm.ts";
import { backend } from "../src/verticals/finance/lib/backend.ts";
import { TIER_PROMPT_RULES, tiersSummary } from "../src/verticals/finance/lib/reviewTiers.ts";
import { parseReview, reviewLines } from "../src/verticals/finance/lib/marketReview.ts";

test("全球指数失败进入可见状态与 AI 摘要，不静默消失", async () => {
  const text = fs.readFileSync(new URL("../src/verticals/finance/pages/DailyReview.tsx", import.meta.url), "utf8");
  const source = ts.createSourceFile("DailyReview.tsx", text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const expressions = new Map<string, ts.Expression>();
  function visit(n: ts.Node): void {
    if (ts.isVariableDeclaration(n) && n.initializer) expressions.set(n.name.getText(source), n.initializer);
    ts.forEachChild(n, visit);
  }
  visit(source);
  const compile = (name: string) => ts.transpileModule(`(${expressions.get(name)!.getText(source)})`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  let globalErr: string | null = null;
  let globalDone = false;
  let pageMeta: unknown = { business_date: "2026-09-03" };
  let requests = 0;
  const pageOpts: unknown[] = [];
  let releasePage!: (v: { blocks: never[] }) => void;
  const pagePromise = new Promise<{ blocks: never[] }>(resolve => { releasePage = resolve; });
  const fetchingRef = { current: false };
  const noop = () => {};
  const load = vm.runInNewContext(compile("loadPage"), {
    Error, String, Promise,
    fetchingRef, reviewLoading: false, mode: "live",
    api: { globalIndices: async () => { throw new Error("全球指数未接入"); } },
    backend: { reviewDashboard: (opts: unknown) => { requests++; pageOpts.push(opts); return pagePromise; } },
    setGlobalIdx: noop,
    setGlobalDone: (v: boolean) => { globalDone = v; }, setGlobalErr: (v: string | null) => { globalErr = v; },
    setPageErr: noop, setPageMeta: (v: unknown) => { pageMeta = v; }, setOvDone: noop,
  }) as (refresh?: boolean, view?: string) => Promise<void>;
  const first = load();
  assert.equal(pageMeta, null, "刷新开始必须撤下旧业务日，不能等新请求返回才清理");
  await load();
  assert.equal(requests, 1, "前一轮尚未结束时重复刷新不能叠加请求");
  releasePage({ blocks: [] });
  await first;
  assert.equal(fetchingRef.current, false, "各请求结束后可以重新刷新");
  assert.equal(JSON.stringify(pageOpts[0]), JSON.stringify({ mode: "live" }), "默认看今天:盘中打开就是此刻的市场");
  await load(true, "close");
  assert.equal(JSON.stringify(pageOpts[1]), JSON.stringify({ refresh: true }), "切到上一个交易日 = 不带 mode;刷新带 refresh");
  assert.equal(globalDone, true);
  assert.match(globalErr!, /全球指数未接入/);
  const summaryCtx = {
    pageMeta: null, globalIdx: [], globalErr, globalDone, dataReady: true, ovDone: true, pageErr: null,
    ctx: undefined, R: parseReview(null), reviewLines, bizDay: null, tiers: null, tiersErr: "", tiersSummary,
  };
  const summary = vm.runInNewContext(compile("dataSummary"), summaryCtx);
  assert.match(summary, /【海外指数】.*未接入/);
  assert.match(summary, /【缺口】这一屏没取到/, "整屏没取到要写缺口,不能留空");

  // 有这一屏时:各块的事实行 + 没取到的块写缺口 + 换了备源的块写口径
  const meta = {
    query: "review", title: "每日复盘", mixed_ages: false,
    context: { review_date: "2026-10-08", review_reason: "收盘后", session_phase: "closed", live: false, live_available: false, realtime_matches_review_day: true },
    blocks: [
      { id: "margin", title: "两融余额", status: "failed", error: "上交所接口超时" },
      { id: "board_flow", title: "板块资金", status: "ok", note: "净额口径", via_fallback: { note: "东财没取到,换新浪行业资金流", primary_status: "failed" },
        envelope: { status: "ok", evidence: [] } },
    ],
  };
  const s2 = vm.runInNewContext(compile("dataSummary"), { ...summaryCtx, pageMeta: meta, ctx: meta.context, R: parseReview(meta as never), bizDay: "2026-10-08" });
  assert.match(s2, /【业务日】2026-10-08/);
  assert.match(s2, /【缺口】两融余额 这次没取到/);
  assert.match(s2, /【备用来源·板块资金】东财没取到,换新浪/);
  assert.match(s2, /【读法·板块资金】净额口径/);
  assert.doesNotMatch(text, /\{globalIdx\.length > 0 &&\s*\(/, "面板不再以有数据为显示前提；状态标签仍可以检查数据是否为空");
});

test("复盘按钮通过真实 chatStream 发出一次页面数据，并保留业务日、缺口与读法", async () => {
  // 执行页面本身的回调，避免在测试中重抄一份提示词而掩盖调用方回归。
  const source = ts.createSourceFile("DailyReview.tsx", fs.readFileSync(new URL(
    "../src/verticals/finance/pages/DailyReview.tsx", import.meta.url), "utf8"), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const callbacks: ts.Expression[] = [];
  function visit(node: ts.Node): void {
    if (ts.isVariableDeclaration(node) && node.name.getText(source) === "runReview" && node.initializer) callbacks.push(node.initializer);
    ts.forEachChild(node, visit);
  }
  visit(source);
  assert.equal(callbacks.length, 1);
  const compiled = ts.transpileModule(`(${callbacks[0]!.getText(source)})`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const summary = "业务日：2026-09-04\n上涨：1234家\n【缺口】资金流未取到\n【读法·行情】样本范围受限";
  const messages: string[] = [];
  const errors: unknown[] = [];
  const loading: boolean[] = [];
  const days: unknown[] = [];
  const original = backend.chat;
  backend.chat = async (message) => {
    messages.push(message);
    return { reply: "客观复盘", redacted: 0 } as Awaited<ReturnType<typeof backend.chat>>;
  };
  try {
    const run = vm.runInNewContext(compiled, {
      dataSummary: summary, hasLlm: () => true, chatStream, TIER_PROMPT_RULES,
      dataReady: true, fetchingRef: { current: false }, reviewLoading: false,
      setReviewErr: (error: unknown) => errors.push(error), setNeedConfig: () => {},
      setReviewLoading: (value: boolean) => loading.push(value), setReview: () => {},
      bizDay: "2026-10-09", setReviewDay: (d: unknown) => days.push(d),
    }) as () => Promise<void>;
    await run();
    assert.deepEqual(errors, [null]);
    assert.deepEqual(loading, [true, false]);
    assert.deepEqual(days, ["2026-10-09"], "记下这份复盘按哪个业务日写的");
    assert.equal(messages.length, 1);
    assert.equal(messages[0]!.split(summary).length - 1, 1, "页面摘要在最终消息里只能出现一次");
    assert.match(messages[0]!, /不要就它下任何结论/);
    assert.match(messages[0]!, /引用数字时带上它的读法护栏/);
    assert.equal(messages[0]!.split(TIER_PROMPT_RULES).length - 1, 1, "分档顺序和写法要求在提示词里");
  } finally { backend.chat = original; }
});

test("加载中或刷新当帧不能发起复盘；全部结束后可分析带缺口的快照", async () => {
  const text = fs.readFileSync(new URL("../src/verticals/finance/pages/DailyReview.tsx", import.meta.url), "utf8");
  const source = ts.createSourceFile("DailyReview.tsx", text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const expressions = new Map<string, ts.Expression>();
  function visit(node: ts.Node): void {
    if (ts.isVariableDeclaration(node) && node.initializer) expressions.set(node.name.getText(source), node.initializer);
    ts.forEachChild(node, visit);
  }
  visit(source);
  const compile = (key: string) => ts.transpileModule(`(${expressions.get(key)!.getText(source)})`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  for (const [dataReady, fetching, reviewing] of [[false, true, false], [true, true, false], [true, false, true], [true, false, false]]) {
    let sent = 0;
    const noop = () => {};
    const run = vm.runInNewContext(compile("runReview"), {
      dataReady, fetchingRef: { current: fetching }, reviewLoading: reviewing,
      hasLlm: () => true, dataSummary: "【缺口】资金未取得", chatStream: async () => { sent++; }, TIER_PROMPT_RULES,
      setReviewErr: noop, setNeedConfig: noop, setReviewLoading: noop, setReview: noop, bizDay: "2026-10-09", setReviewDay: noop,
    }) as () => Promise<void>;
    await run();
    assert.equal(sent, dataReady && !fetching && !reviewing ? 1 : 0);
  }
  const flags = { globalDone: true, ovDone: true, tiersReady: true };
  for (const key of Object.keys(flags)) {
    assert.equal(vm.runInNewContext(compile("dataReady"), { ...flags, [key]: false }), false, key);
  }
  assert.equal(vm.runInNewContext(compile("dataReady"), flags), true);
  // 分档:有业务日时等那一天的取完;业务日没拿到时跟着页面那块走
  const tr = (ctx: Record<string, unknown>) => vm.runInNewContext(compile("tiersReady"), ctx);
  assert.equal(tr({ bizDay: "2026-10-08", tiersFor: "2026-10-08", ovDone: true }), true);
  assert.equal(tr({ bizDay: "2026-10-08", tiersFor: "2026-09-30", ovDone: true }), false, "上一轮别的日子的分档不算");
  assert.equal(tr({ bizDay: "2026-10-08", tiersFor: null, ovDone: true }), false);
  assert.equal(tr({ bizDay: null, tiersFor: null, ovDone: true }), true);
  assert.equal(tr({ bizDay: null, tiersFor: null, ovDone: false }), false);
  assert.match(text, /disabled=\{reviewLoading \|\| !dataReady\}/);
});

test("历史复盘摘要带上恢复的指数/资金事实与未归档缺口，不把缺口说成 0", () => {
  const text = fs.readFileSync(new URL("../src/verticals/finance/pages/DailyReview.tsx", import.meta.url), "utf8");
  const source = ts.createSourceFile("DailyReview.tsx", text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const expressions = new Map<string, ts.Expression>();
  function visit(n: ts.Node): void {
    if (ts.isVariableDeclaration(n) && n.initializer) expressions.set(n.name.getText(source), n.initializer);
    ts.forEachChild(n, visit);
  }
  visit(source);
  const compiled = ts.transpileModule(`(${expressions.get("dataSummary")!.getText(source)})`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const legacy = {
    meta: { available: true, resolved_date: "2026-12-09", db_latest_day: "2026-12-10", requested_date: "2026-12-09",
      is_historical: true, sync_last_ok_at: null, gaps: ["涨跌家数来自新浪逐股归档"] },
    market: "ALL", calendar_nav: { min_date: null, max_date: null, prev_date: null, next_date: null },
    kpi: { turnover: 1433090815198, turnover_chg: -137266776181, turnover_ma20_ratio: 0.86, median_pct: -1.3758,
      above3_pct: 4.84, below3_pct: 13.4, style_spread_1d_pp: 0.509, style_spread_5d_pp: 0.67,
      large_net: -8373604877, large_net_ratio_pct: -0.58, total_net: -29508734376, total_cap: null, float_cap: null,
      turnover_rate_pct: null, turnover_ma20: null, large_net_ratio_pct: -0.58, total_net_ratio_pct: null },
    indices: [], market_compare: [], stock_dist: { rows: [], note: null }, style_compare: { rows: [], note: null },
    trend_indices: { rows: [{ code: "399317", name: "国证A指", close: 5837.57, change_pct: -0.65, r5: -2.15,
      r20: -4.61, r60: -15.45, r250: -11.23, ytd: -14.77, off_high_pct: -24.8, ma20: 5798.96, ma60: null, ma250: null,
      above_ma20: true, above_ma60: null, above_ma250: null }], note: "覆盖 5/5 个指数" },
    history_flows: { available: true, source: "stock_archive", amount_source: "sina_moneyflow", return_source: "eastmoney_change_rate",
      stocks: 5580, industries: 84, unclassified: 0, unclassified_amount: null, amount: 1425214764170, classified_amount: 1425214764170, turnover: 1433090815198, amount_coverage_pct: 99.45, classified_coverage_pct: 99.45, valid_scopes: ["SSE_A","SZSE_A","BSE_TOTAL"],
      bucket_covered: 5580, bucket_unknown: 0, bucket_scope: "ALL", bucket_sample: 5580, bucket_exclusive: false,
      limit_pool_scope: "ALL_A", limit_pool_available: true,
      net_inflow: [{ industry: "软件", stock_count: 361, total_net: 2491289716, large_net: 3486082647, amount: 1, ew_day_pct: -0.68 }],
      net_outflow: [{ industry: "计算机", stock_count: 666, total_net: -7004378969, large_net: -3243427989, amount: 1, ew_day_pct: -1.15 }],
      turnover_top: [{ symbol: "sz300308", name: "中际旭创", amount: 12399631510, return_pct: -2.99, industry: "计算机" }],
      note: "历史资金 note" },
    shortline_history: { available: true, date: "2026-12-09", limit_up: 53, limit_down: 7, broken: 21,
      broken_rate: 0.284, highest_board: 5, boards: [{board:1,count:38},{board:2,count:10},{board:3,count:3},{board:4,count:1},{board:5,count:1}],
      promotion_base: 95, promotion_promoted: 10, promotion_rate: 0.105, money_effect_sample: 108,
      money_effect_avg_ret: 0.869444, money_effect_median_ret: -0.565, deep_loss5: 12, dragon_rows: 69, dragon_stocks: 59,
      fetched_at: "2026-12-09T21:51:38+08:00", note: "压缩事实" },
    margin_history: { date: "2026-12-09", scopes: 3, buy: 100, repay: 90, net: 1873333656,
      balance: 2227864692011, financing: 2197255436799, short: 30609255212, financingBuy: 135736113925,
      floatPct: 2.490618, chg5: -5000005038, chg20: -74429647458, netBuy5: -5021213351, series: [],
      status: "observed", market: "CN", market_label: "全市场（沪深京）", unit: "CNY", source: "eastmoney",
      source_label: "东方财富数据中心 RPTA_RZRQ_LSHJ", source_url: null, source_window: ["2025-11-28","2026-12-09"],
      fetched_at: "2026-12-10T23:18:19+08:00", as_of: "2026-12-09", missing: [], missing_days: 0,
      coverage: { archived: 60, expected: 60 }, note: "两融 note" },
    valuation_history: { date: "2026-12-09", pe: 13.76, dy: 3.01, peCalc: 15.04, dyCalc: 2.69, y10: 1.5368,
      y10Date: "2026-12-09", ey: 7.27, dySpread: 1.47, eySpread: 5.73, series: [], status: "observed", market: "CN",
      market_label: "沪深300（跨沪深两市）", index_code: "000300", index_name: "沪深300", unit_pe: "倍", unit_yield: "%",
      source: "csindex+chinabond", source_label: "中证指数官网（总股本口径）+ 中债国债收益率曲线", source_url: null,
      source_window: ["2026-11-13","2026-12-10"], fetched_at: "2026-12-10T23:18:20+08:00", as_of: "2026-12-09",
      revision: 1, missing: [], missing_days: 49, coverage: { archived: 11, expected: 60 }, note: "估值 note" },
    industry_perf: { day_top: [], day_bottom: [], cum5_top: [], cum5_bottom: [], top_turnover_industry: null, note: "测试" },
    connect: { rows: [], note: null }, events: { calendar_day_count: 0, calendar_top3: [], slots: [] },
  };
  const globals = {
    dataReady: true, isHistorical: true, pageMeta: null, pageErr: null, ctx: undefined, globalIdx: [], globalErr: null,
    globalDone: true, reviewLines: () => [], R: {}, bizDay: null, tiers: null, tiersErr: "", tiersSummary: () => [],
    legacy,
  };
  const summary = vm.runInNewContext(compiled, globals) as string;
  assert.match(summary, /【历史指数中长期位置·归档】国证A指/);
  assert.match(summary, /【历史行业资金·金额新浪\/涨跌幅东财】/);
  assert.match(summary, /【历史成交额居前·金额新浪\/涨跌幅东财】中际旭创/);
  assert.match(summary, /涨停 53/);
  assert.match(summary, /平均 0\.87%/);
  assert.match(summary, /中位 -0\.56%/);
  assert.match(summary, /21档\+独立池/);
  assert.match(summary, /不宣称互斥/);
  assert.match(summary, /【缺口】历史逐日池只有/);
  assert.match(summary, /【历史两融·全市场（沪深京）】2026-12-09 两融余额 22278.65 亿/);
  assert.match(summary, /融资净买入 18.73 亿/);
  const missingScope = { ...legacy, margin_history: { ...legacy.margin_history,
    balance: null, financing: null, net: null, buy: null, repay: null, scopes: 1,
    flow_sources: {net:"missing",buy:"missing",repay:"missing"},
    flow_note: "三所披露覆盖 1/3（缺 SZSE/BSE）；融资净买入三所有效字段 1/3，缺可信全国值，留空。",
    note: "该日无两融余额；三所披露覆盖 1/3（缺 SZSE/BSE）" } };
  const partialSummary = vm.runInNewContext(compiled, {...globals,legacy:missingScope}) as string;
  assert.match(partialSummary,/融资净买入 —/); assert.match(partialSummary,/缺 SZSE\/BSE/);
  const fallbackSummary = vm.runInNewContext(compiled, {...globals,legacy:{...missingScope,margin_history:{...missingScope.margin_history,
    net:1873333656, flow_sources:{net:"national",buy:"missing",repay:"missing"},
    flow_note:"三所披露覆盖 1/3（缺 SZSE/BSE）；融资净买入改按同日东财全国汇总。"}}}) as string;
  assert.match(fallbackSummary,/融资净买入 18.73 亿/);assert.match(fallbackSummary,/同日东财全国汇总/);
  assert.doesNotMatch(fallbackSummary,/三所融资净买入 18\.73 亿/);
  assert.match(summary, /【历史沪深300估值·跨沪深两市】2026-12-09 市盈率 13.76 倍/);
  assert.match(summary, /10 年国债 1.5368%/);
  const retained = {
    ...legacy,
    valuation_history: {
      ...legacy.valuation_history,
      status: "partial",
      retained_metrics: ["treasury_10y_percent"],
      errors: { treasury_10y_percent: "TimeoutError: bond" },
      metric_states: { treasury_10y_percent: "retained" },
    },
  };
  const retainedSummary = vm.runInNewContext(compiled, { ...globals, legacy: retained }) as string;
  assert.match(retainedSummary, /本次采集失败\/缺行：10 年国债（TimeoutError: bond）/);
  assert.match(retainedSummary, /已保留同一交易日上次成功值/);
});

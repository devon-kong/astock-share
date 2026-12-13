import assert from "node:assert/strict";
import test from "node:test";
import { createElement } from "react";
import { textOf, withRenderer } from "./helpers/render.ts";

const legacy = {
  meta: { available: true, db_latest_day: "2026-12-10", requested_date: "2026-12-09", resolved_date: "2026-12-09",
    is_historical: true, sync_last_ok_at: null, gaps: [] },
  market: "ALL",
  calendar_nav: { min_date: "2014-12-01", max_date: "2026-12-10", prev_date: "2026-12-08", next_date: "2026-12-10" },
  kpi: { turnover: null, turnover_chg: null, turnover_chg_pct: null, turnover_ma20: null, turnover_ma20_ratio: null,
    total_cap: null, float_cap: null, turnover_rate_pct: null, large_net: null, large_net_ratio_pct: null,
    total_net: null, total_net_ratio_pct: null, median_pct: null, above3_pct: null, below3_pct: null,
    style_spread_1d_pp: null, style_spread_5d_pp: null },
  indices: [], market_compare: [{ market: "SSE", label: "沪市A股", up_ratio_pct: null, rep_index_code: "000001.SH",
    rep_index_name: "上证综指", rep_index_pct: -0.12, turnover: 686449000000, turnover_chg: -57270000000,
    turnover_chg_pct: -7.7, turnover_share_pct: 47.9, listed_count: 2319, comparable_count: null,
    up_count: null, down_count: null, flat_count: null }],
  stock_dist: { source: "stock_archive", counts_source: null, return_source: "eastmoney_change_rate", amount_source: "sina_moneyflow", rows: [], note: "中位数来自东财同日估值表 CHANGE_RATE。" },
  style_compare: { rows: [{ key: "HS300", label: "沪深300", day_pct: null, cum_5d_pct: null },
    { key: "CSI1000", label: "中证1000", day_pct: null, cum_5d_pct: null },
    { key: "SPREAD", label: "300 减 1000（百分点）", day_pct: null, cum_5d_pct: null }], note: "部分风格指数缺少所需的当日或前五日收盘。" },
  trend_indices: { rows: [{ code: "399317", name: "国证A指", close: 5837.57, change_pct: -0.65, r5: -2.15,
    r20: -4.61, r60: -15.45, r250: -11.23, ytd: -14.77, off_high_pct: -24.8, ma20: 5798.96, ma60: 5900,
    ma250: 6200, above_ma20: true, above_ma60: false, above_ma250: false }],
    note: "历史指数中长期位置来自 SQLite 指数日线归档。" },
  history_flows: { available: true, source: "stock_archive", amount_source: "sina_moneyflow", return_source: "eastmoney_change_rate",
    stocks: 5580, industries: 84, unclassified: 2, unclassified_amount: 1300000000,
    amount: 1425214764170, classified_amount: 1423900000000, turnover: 1433090815198, amount_coverage_pct: 99.45, classified_coverage_pct: 99.36,
    valid_scopes: ["SSE_A","SZSE_A","BSE_TOTAL"],
    net_inflow: [{ industry: "软件", stock_count: 361, total_net: 2491289716, large_net: 3486082647, amount: 1, ew_day_pct: -0.68 }],
    net_outflow: [{ industry: "计算机", stock_count: 666, total_net: -7004378969, large_net: -3243427989, amount: 1, ew_day_pct: -1.15 }],
    turnover_top: [{ symbol: "sz300308", name: "中际旭创", amount: 12399631510, return_pct: -2.99, industry: "计算机" }, { symbol: "sh688845", name: "未知样本", amount: 1000000000, return_pct: -2.1, industry: null }],
    buckets: [
      { key: 11, label: "涨停", count: 0 }, { key: 10, label: "涨>9%", count: 59 }, { key: 9, label: "涨8~9%", count: 10 },
      { key: 8, label: "涨7~8%", count: 11 }, { key: 7, label: "涨6~7%", count: 12 }, { key: 6, label: "涨5~6%", count: 13 },
      { key: 5, label: "涨4~5%", count: 14 }, { key: 4, label: "涨3~4%", count: 15 }, { key: 3, label: "涨2~3%", count: 16 },
      { key: 2, label: "涨1~2%", count: 17 }, { key: 1, label: "涨0~1%", count: 18 }, { key: 0, label: "平", count: 106 },
      { key: -1, label: "跌0~1%", count: 20 }, { key: -2, label: "跌1~2%", count: 21 }, { key: -3, label: "跌2~3%", count: 22 },
      { key: -4, label: "跌3~4%", count: 23 }, { key: -5, label: "跌4~5%", count: 24 }, { key: -6, label: "跌5~6%", count: 25 },
      { key: -7, label: "跌6~7%", count: 26 }, { key: -8, label: "跌7~8%", count: 27 }, { key: -9, label: "跌8~9%", count: 28 },
      { key: -10, label: "跌>9%", count: 29 }, { key: -11, label: "跌停", count: 0 }],
    bucket_covered: 5580, bucket_unknown: 0, limit_pool_available: false,
    note: "逐股金额/净额来源新浪资金表；涨跌幅来源东财同日估值表 CHANGE_RATE（独立日行情）。" },
  industry_perf: { day_top: [], day_bottom: [], cum5_top: [], cum5_bottom: [], top_turnover_industry: null, note: "测试" },
  connect: { rows: [], note: null },
  events: { calendar_day_count: 0, calendar_top3: [], slots: [] },
};

test("历史宽度缺口标明数据源，部分覆盖不拿当日归档冒充东财分所家数", async () => {
  await withRenderer(async (r) => {
    const { MarketStructureSection } = await r.load("/src/verticals/finance/components/legacy/DailyReviewLegacyBlocks.tsx");
    const html = r.html(MarketStructureSection, {
      legacy,
      liveDay: "2026-12-10",
      liveBreadth: { date: "2026-12-10", up: 4558, down: 722, flat: 106,
        exchanges: [{ market: "SH", up: null, down: null, flat: null, amount: 803781370000 }] },
      liveStyle: { day: "2026-12-10", hs300: { day: 0.53, cum5: -1.06 }, csi1000: { day: 1.18, cum5: -2.02 },
        d1: -0.65, d5: 0.96 },
    } as never);
    const text = textOf(html);
    assert.match(text, /东财分所涨跌家数未取到（部分覆盖）/);
    assert.match(text, /分所涨跌家数留空/);
    assert.match(text, /4558\/722/);
    assert.match(text, /\+0\.53%/);
    assert.match(text, /300 减 1000（百分点） -0\.65 pp \+0\.96 pp/);
  });
});

test("历史指数中长期位置与逐股资金榜单渲染可复算数值", async () => {
  await withRenderer(async (r) => {
    const { HistoricalIndexTrendSection, HistoricalFlowSection } = await r.load("/src/verticals/finance/components/legacy/DailyReviewLegacyBlocks.tsx");
    const indexText = textOf(r.html(HistoricalIndexTrendSection, { legacy } as never));
    assert.match(indexText, /历史指数中长期位置/);
    assert.match(indexText, /5,837\.57/);
    assert.match(indexText, /上 \/ 下 \/ 下/);
    assert.match(indexText, /历史指数中长期位置来自 SQLite 指数日线归档/);
    const flowText = textOf(r.html(HistoricalFlowSection, { legacy } as never));
    assert.match(flowText, /历史行业资金/);
    assert.match(flowText, /净流入居前/);
    assert.match(flowText, /\+24\.9 亿/);
    assert.match(flowText, /中际旭创/);
    assert.match(flowText, /124\.0 亿/);
    assert.match(flowText, /该日龙虎榜披露读数未归档/);
    assert.match(flowText, /未分类/);
  });
});

test("历史复盘独立列出公开样本、真实零、候选覆盖和口径差异", async () => {
  await withRenderer(async r => {
    const { HistoricalFlowSection } = await r.load("/src/verticals/finance/components/legacy/DailyReviewLegacyBlocks.tsx");
    const sample = { day: "2018-05-22", pools: [{ provider: "BaoStock", limit_up: 33, limit_down: 0, broken: 9,
      highest_board: 4, first_base: 11, first_promoted: null, listed_match: 0 }],
      coverage: { matched: 1500, active: 2500, absent: 600, differences: 300, empty_trades: 100 } };
    const render = (day: string) => textOf(r.html(HistoricalFlowSection, { legacy: { ...legacy,
      meta: { ...legacy.meta, resolved_date: day }, public_history: sample } } as never));
    const result = render(sample.day);
    assert.match(result, /沪深非 ST/);
    assert.match(result, /跌停 0/);
    assert.match(result, /1 进 2 — \/ 11/);
    assert.match(result, /价格不同 300/);
    assert.match(result, /未完全核对/);
    assert.doesNotMatch(render("2018-05-23"), /独立样本/);
  });
});

test("历史回看顶部 KPI 卡：东财原池缺口显式展示公开复算口径、沪深300展示中证历史口径，且同步面板支持 1-10 年与精简模式", async (t) => {
  await withRenderer(async (r) => {
    const { MemoryRouter } = await r.load("react-router-dom");
    const { AiPageProvider } = await r.load("/src/core/ai/pageContext.tsx");
    const { DailyReview } = await r.load("/src/verticals/finance/pages/DailyReview.tsx");
    t.mock.timers.enable({ apis: ["Date"], now: new Date("2026-12-12T08:00:00Z") });
    const histLegacy = {
      ...legacy,
      meta: { ...legacy.meta, requested_date: "2024-12-31", resolved_date: "2024-12-31", is_historical: true },
      shortline_history: {
        available: false, date: "2024-12-31", limit_up: null, limit_down: null, broken: null, broken_rate: null,
        highest_board: null, boards: [], promotion_base: null, promotion_promoted: null, promotion_rate: null,
        money_effect_sample: null, money_effect_avg_ret: null, money_effect_median_ret: null, deep_loss5: null,
        dragon_rows: null, dragon_stocks: null, dragon_detail_pointer: null, dragon_detail_available: false,
        fetched_at: null, note: "无东财原池",
      },
      public_history: {
        day: "2024-12-31",
        pools: [{
          provider: "BaoStock" as const, limit_up: 45, limit_down: 6, broken: 15, highest_board: 5,
          first_base: 40, first_promoted: 8, listed_match: 1,
          multi_board_count: 10, yesterday_size: 50, returned_size: 48,
          mean_return_pct: 1.85, median_return_pct: 1.2, deep_loss5: 4,
        }],
        coverage: null,
      },
      valuation_history: {
        date: "2024-12-31", pe: null, dy: null, peCalc: null, dyCalc: null,
        pe_fallback: 13.10, dy_fallback: 2.38, valuation_caliber: "csindex_perf_fallback" as const,
        y10: 1.68, y10Date: "2024-12-31", ey: null, dySpread: null, eySpread: null, series: [],
        status: "partial" as const, market: "CN" as const, market_label: "沪深300（跨沪深两市）",
        index_code: "000300", index_name: "沪深300", unit_pe: "倍", unit_yield: "%",
        source: "csindex_perf", source_label: "中证历史", source_url: null, source_window: null,
        fetched_at: null, as_of: "2024-12-31", revision: 1, missing: [], missing_days: 0,
        coverage: { archived: 0, expected: 1 }, note: "中证历史",
      },
    };
    const html = r.html(() => createElement(
      MemoryRouter,
      { initialEntries: ["/daily-review?date=2024-12-31"] },
      createElement(AiPageProvider, null, createElement(DailyReview, { initialLegacy: histLegacy as never })),
    ), {});
    const text = textOf(html);
    // 1. Shortline 3 KPI cards show BaoStock fallback values + explicit non-Eastmoney label
    assert.match(text, /45 \/ 6/);
    assert.match(text, /5 板/);
    assert.match(text, /2 板及以上 10 只/);
    assert.match(text, /平均 \+1\.85% \/ 中位 \+1\.20%/);
    assert.match(text, /BaoStock 沪深非ST复算 · 非东财原池/);
    // 2. CSI 300 KPI card shows perf fallback values + explicit subtitle
    assert.match(text, /13\.1 倍/);
    assert.match(text, /股息率 2\.38%/);
    assert.match(text, /中证历史\(PE-TTM\/全收益股息\) · 中债/);
    // 3. Split button: 日常增量同步 primary button directly visible + 历史与存储 panel (1-10Y backfill + 1-9Y/cold-stock prune, no danger confirm before preview)
    assert.match(text, /日常增量同步/);
    assert.match(text, /历史与存储/);
    assert.match(text, /历史回溯补拉/);
    assert.match(text, /近 1 年/);
    assert.match(text, /近 10 年/);
    assert.match(text, /精简模式（默认，个股按需拉取）/);
    assert.match(text, /完整审计模式/);
    assert.match(text, /已有日期不重复拉取，仅补缺失\/新增交易日/);
    assert.match(text, /按近 1 年增量补拉/);
    assert.match(text, /历史数据清理/);
    assert.match(text, /仅保留近 1 年/);
    assert.match(text, /仅保留近 9 年/);
    assert.match(text, /仅清理 5 日前逐股明细（保留全周期汇总与榜单）/);
    assert.match(text, /预览清理范围/);
    assert.doesNotMatch(text, /确认清理并回收空间/);
    // Ensure 日常增量同步 button appears outside <details>
    const detailsIdx = html.indexOf("<details");
    const dailySyncIdx = html.indexOf("日常增量同步");
    assert.ok(dailySyncIdx > -1 && detailsIdx > -1 && dailySyncIdx < detailsIdx, "日常增量同步主按钮应位于下拉面板外层");
  });
});

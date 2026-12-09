import assert from "node:assert/strict";
import test from "node:test";
import { textOf, withRenderer } from "./helpers/render.ts";

test("日期控件显示完整日期，收盘梯队拒绝显示其他交易日的内容", async () => {
  await withRenderer(async r => {
    const { TradingDatePicker, validPickerDate } = await r.load("/src/verticals/finance/components/ui/TradingDatePicker.tsx");
    const html = r.html(TradingDatePicker, { label: "复盘交易日", value: "2026-12-09", onChange() {} });
    assert.match(html, /aria-label="复盘交易日"/);
    assert.match(html, /value="2026-12-09"/);
    assert.equal(validPickerDate("22222-12-09"), false);
    assert.equal(validPickerDate("2026-02-30"), false);
    assert.equal(validPickerDate("2028-02-29", undefined, "2028-02-29"), true);
    const { CloseLadder } = await r.load("/src/verticals/finance/shortline/WatchClose.tsx");
    const text = textOf(r.html(CloseLadder, { day: "2026-12-09",
      panel: { state: "done", result: { date: "2026-12-08" } } }));
    assert.match(text, /收盘梯队 · 2026-12-09/);
    assert.match(text, /缺少该交易日/);
    assert.doesNotMatch(text, /2026-12-08/);
    const names = textOf(r.html(CloseLadder, { day: "2026-12-09", panel: { state: "done", settled: true,
      result: { date: "2026-12-09", ladder: { available: true, levels: [{ boards: 1,
        stocks: [{ code: "600001", name: "首板样本", tags: [] }], fell: [] }] } } } }));
    assert.match(names, /首板样本/);
    assert.doesNotMatch(names, /名单见下方/);
  });
});

test("月 K 的事件标记与悬浮卡保留整月多个反应日的完整标题", async () => {
  await withRenderer(async r => {
    const { buildMarketTrendOption } = await r.load("/src/verticals/finance/lib/marketTrendOption.ts");
    const date = "2026-12-09";
    const events = [
      { date, reaction_date: "2026-12-01", count: 3, titles: ["第一条", "第二条", "第三条<完整标题>"], categories: ["公告"] },
      { date, reaction_date: date, count: 1, titles: ["另一反应日"], categories: ["会议"] },
    ];
    const { option } = buildMarketTrendOption({ data: { index: { code: "399317", name: "国证 A 指" },
      resolved_interval: "month", bars: [{ date, start_date: "2026-12-01", end_date: date, close: 10 }],
      overlays: { events } }, palette: {}, chartType: "kline", selectedDate: null, showEvents: true });
    const marker = option.series[0].markPoint.data[0];
    assert.equal(marker.value, 4);
    assert.equal(marker.eventBar, date);
    for (const contents of [marker.tooltip.formatter(), option.tooltip.formatter([{ dataIndex: 0 }])]) {
      assert.match(contents, /第三条&lt;完整标题&gt;/);
      assert.match(contents, /另一反应日/);
    }
  });
});

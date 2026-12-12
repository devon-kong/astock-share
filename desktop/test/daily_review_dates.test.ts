import assert from "node:assert/strict";
import test from "node:test";
import { createElement } from "react";
import { textOf, withRenderer } from "./helpers/render.ts";

test("日历跳转按北京时间识别今日；等业务日请求期间也隔离历史日期", async t => {
  await withRenderer(async r => {
    const { MemoryRouter } = await r.load("react-router-dom");
    const { AiPageProvider } = await r.load("/src/core/ai/pageContext.tsx");
    const { DailyReview } = await r.load("/src/verticals/finance/pages/DailyReview.tsx");
    t.mock.timers.enable({ apis: ["Date"], now: new Date("2026-12-08T16:01:00Z") });
    const show = (date: string, market?: string) => textOf(r.html(() => createElement(MemoryRouter, {
      initialEntries: [`/daily-review?date=${date}${market ? `&market=${market}` : ""}`],
    }, createElement(AiPageProvider, null, createElement(DailyReview))), {}));
    for (const date of ["2026-12-09"]) {
      const page = show(date);
      assert.doesNotMatch(page, /历史回看模式|历史日期不适用/);
      assert.match(page, /腾讯行情快照/);
      assert.match(page, /中证500 \(000905\)/);
    }
    const future = show("2026-12-10");
    assert.match(future, /不能查看未来日期/);
    assert.doesNotMatch(future, /腾讯行情快照/);
    for (const date of ["2026-12-08", "2026-12-07", "2025-06-05"]) {
      const page = show(date);
      assert.match(page, /历史回看模式/);
      assert.match(page, /涨跌幅分档 · 21 档（不含涨跌停判定）/);
      assert.match(page, /没有可用的同日涨跌幅审计/);
      assert.doesNotMatch(page, /腾讯行情快照 · 非逐笔实时行情/);
    }
    const sse = show("2026-12-08", "SSE");
    assert.match(sse, /沪市复盘总览/);
    assert.match(sse, /沪市成交额/);
    const bse = show("2014-12-01", "BSE");
    assert.match(bse, /北交所复盘总览/);
  });
});

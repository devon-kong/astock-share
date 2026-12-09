import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { readCloseIndustry, readReviewClose, saveReviewClose } from "../src/finance/review_snapshot.ts";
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

import fs from "node:fs";
import path from "node:path";
import { atomicWrite } from "../fsutil.ts";
import { pageQuery, ServiceError, type PageResult, type ServiceContext } from "../service.ts";
import { localClock } from "../notify.ts";

const file = (ctx: ServiceContext) => path.join(ctx.dataRoot, "shortline", "review-close.json");
type Snapshot = { version: 1; day: string; saved_at: string; page: PageResult };
const usable = (p: PageResult, day: string) => p?.query === "review" && p.context?.review_date === day
  && p.context?.is_today_trading_day === true && ["closed", "post_close"].includes(String(p.context?.session_phase))
  && Array.isArray(p.blocks) && p.blocks.some(b => b.status === "ok");

export function readReviewClose(ctx: ServiceContext, now = new Date()): Snapshot | null {
  const { day, hm } = localClock(now, "Asia/Shanghai");
  if (hm < "15:35") return null;
  try {
    const s = JSON.parse(fs.readFileSync(file(ctx), "utf8")) as Snapshot;
    return s.version === 1 && s.day === day && usable(s.page, day) ? s : null;
  } catch { return null; }
}

export function saveReviewClose(ctx: ServiceContext, page: PageResult, now = new Date()) {
  const { day, hm } = localClock(now, "Asia/Shanghai");
  if (hm < "15:35" || !usable(page, day)) return;
  const previous = readReviewClose(ctx, now);
  const available = (p: PageResult) => p.blocks.filter(b => b.status === "ok" || b.status === "partial").length;
  if (previous && available(page) < available(previous.page)) return;
  atomicWrite(file(ctx), JSON.stringify({ version: 1, day, saved_at: now.toISOString(), page } satisfies Snapshot));
}

export function readCloseIndustry(ctx: ServiceContext, day: string | undefined, now = new Date()) {
  const saved = readReviewClose(ctx, now);
  if (!saved || saved.day !== day) return null;
  const block = saved.page.blocks.find(b => b.id === "board_flow");
  const rows = block?.envelope?.evidence;
  if (!block || !["ok", "partial"].includes(block.status) || !Array.isArray(rows)
    || !rows.length || rows.some(row => row?.period !== day)) return null;
  return block;
}

export async function reviewDashboard(ctx: ServiceContext, body: Record<string, unknown>, signal: AbortSignal) {
  if (body.action !== "load") throw new ServiceError("bad_request", "请选择加载复盘");
  const stored = body.refresh === true ? null : readReviewClose(ctx);
  if (stored) return { ...stored.page, close_saved_at: stored.saved_at };
  const page = await pageQuery(ctx, { query: "review", refresh: body.refresh === true,
    mode: body.mode === "live" ? "live" : undefined, signal });
  signal.throwIfAborted();
  saveReviewClose(ctx, page);
  return page;
}

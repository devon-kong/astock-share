import fs from "node:fs";
import path from "node:path";
import { execFile } from "node:child_process";
import { atomicWrite } from "../fsutil.ts";
import { pageQuery, ServiceError, type PageResult, type ServiceContext } from "../service.ts";
import { localClock } from "../notify.ts";
import { legacyPaths } from "./legacy/db.ts";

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

const factsInflight = new Map<string, Promise<void>>();
const factsDirty = new Set<string>();
let jobSeq = 0;
const factsDir = (ctx: ServiceContext) => path.join(ctx.dataRoot, "shortline", "facts-pending");
const factsStatus = (ctx: ServiceContext) => path.join(ctx.dataRoot, "shortline", "facts-status.json");
const jobKey = (ctx: ServiceContext, day: string) => `${ctx.dataRoot}\0${day}`;
const latestInput = (ctx: ServiceContext, day: string) => path.join(factsDir(ctx), `${day}.json`);

function evidenceFields(block: Record<string, unknown>, fields: Set<string>): Record<string, unknown>[] {
  const env = (block.envelope ?? {}) as Record<string, unknown>;
  const evidence = Array.isArray(env.evidence) ? env.evidence : [];
  return evidence.filter((e): e is Record<string, unknown> => Boolean(e && typeof e === "object" && fields.has(String((e as Record<string, unknown>).field))));
}

function pageDatesOk(page: PageResult, day: string): boolean {
  const zt = (page.blocks ?? []).find(b => b.id === "zt_pool");
  const extra = zt?.envelope?.extra;
  const ztDate = extra && typeof extra === "object" ? String((extra as Record<string, unknown>).date ?? "") : "";
  return !ztDate || ztDate === day;
}

function compactCloseInput(page: PageResult, day: string, now: Date): { version: 1; day: string; saved_at: string; page: unknown } | null {
  const blocks = new Map((page.blocks ?? []).map(b => [b.id, b as unknown as Record<string, unknown>]));
  const sentiment = blocks.get("sentiment"), zt = blocks.get("zt_pool"), yzt = blocks.get("yzt"), dragon = blocks.get("dragon");
  if (!sentiment || !zt || !["ok", "partial"].includes(String(sentiment.status))) return null;
  const ztExtra = (zt.envelope as Record<string, unknown> | undefined)?.extra;
  const ztDate = ztExtra && typeof ztExtra === "object" ? String((ztExtra as Record<string, unknown>).date ?? "") : "";
  // Never fabricate the pool date from the save day. A mismatched zt date is a
  // mixed package and must be retried/fixed, not silently relabelled.
  if (!ztDate || ztDate !== day) return null;
  const compact = (id: string, fields: string[]) => {
    const b = blocks.get(id); if (!b) return null;
    const env = (b.envelope ?? {}) as Record<string, unknown>;
    return { id, title: b.title, status: b.status, envelope: {
      ...env, evidence: evidenceFields(b, new Set(fields)), extra: env.extra,
    }};
  };
  const compactBlocks = [
    compact("sentiment", ["limit_up_count","break_board_count","limit_down_count"]),
    compact("zt_pool", ["limit_up_pool_count","pool_limit_days"]),
    compact("yzt", ["yesterday_limit_up_pool_count","pool_change_pct"]),
    compact("dragon", ["dragon_tiger_market_count","dragon_tiger_market_stocks"]),
  ].filter(Boolean);
  return { version: 1, day, saved_at: now.toISOString(), page: { query: "review", context: page.context, blocks: compactBlocks } };
}

function writeFactsStatus(ctx: ServiceContext, value: Record<string, unknown>): void {
  try { atomicWrite(factsStatus(ctx), JSON.stringify({ ...value, at: new Date().toISOString() })); } catch { /* diagnostic only */ }
}

function pendingDays(ctx: ServiceContext): string[] {
  try {
    return fs.readdirSync(factsDir(ctx)).filter(x => /^\d{4}-\d{2}-\d{2}\.json$/.test(x)).map(x => x.slice(0, -5));
  } catch { return []; }
}

function finishStatus(ctx: ServiceContext): void {
  const pending = pendingDays(ctx).length;
  writeFactsStatus(ctx, { pending, ...(factsInflight.size ? { in_flight: factsInflight.size } : {}) });
}

function runFactsJob(ctx: ServiceContext, day: string): Promise<void> {
  const key = jobKey(ctx, day);
  const existing = factsInflight.get(key);
  if (existing) return existing;
  const latest = latestInput(ctx, day);
  let content: Buffer;
  try { content = fs.readFileSync(latest); } catch { return Promise.resolve(); }
  const copy = path.join(factsDir(ctx), `.run-${day}-${process.pid}-${jobSeq++}.json`);
  try { fs.writeFileSync(copy, content); } catch { return Promise.resolve(); }
  const p = legacyPathsFor(ctx);
  const job = new Promise<void>((resolve) => {
    execFile(p.python, ["-m", "stock_market.review_facts", "--day", day, "--close-json", copy, "--db", p.sqlite],
      { cwd: ctx.repoRoot, timeout: 15_000, maxBuffer: 256_000 }, (err) => {
        factsInflight.delete(key);
        let same = false;
        try { same = fs.existsSync(latest) && fs.readFileSync(latest).equals(content); } catch { /* keep */ }
        try { fs.unlinkSync(copy); } catch { /* already gone */ }
        if (err) {
          writeFactsStatus(ctx, { last_error: err.message.slice(0, 500), pending: pendingDays(ctx).length, day });
          // Keep latest input; next save/retry starts a fresh job.
          resolve();
          return;
        }
        if (same && !factsDirty.delete(key)) {
          try { fs.unlinkSync(latest); } catch { /* already gone */ }
        } else {
          factsDirty.delete(key);
        }
        if (fs.existsSync(latest)) {
          // A newer same-day save arrived while this job ran, or the input was
          // not the one just processed. Persist it as the next job, not drop it.
          void runFactsJob(ctx, day).finally(resolve);
          return;
        }
        writeFactsStatus(ctx, { last_ok: new Date().toISOString(), pending: pendingDays(ctx).length });
        resolve();
      }).unref();
  });
  factsInflight.set(key, job);
  finishStatus(ctx);
  return job;
}

function legacyPathsFor(ctx: ServiceContext) {
  return legacyPaths(ctx.repoRoot, ctx);
}

export function retryPendingCloseFacts(ctx: ServiceContext): void {
  try {
    const p = legacyPathsFor(ctx);
    if (!fs.existsSync(p.sqlite)) return;
    fs.mkdirSync(factsDir(ctx), { recursive: true });
    for (const other of pendingDays(ctx)) {
      if (!factsInflight.has(jobKey(ctx, other))) void runFactsJob(ctx, other);
    }
  } catch { /* diagnostic/retry only */ }
}

function queueCloseFacts(ctx: ServiceContext, page: PageResult, day: string, now: Date): void {
  try {
    const p = legacyPathsFor(ctx);
    if (!fs.existsSync(p.sqlite)) return;
    const dir = factsDir(ctx);
    fs.mkdirSync(dir, { recursive: true });
    // Retry older pending days before validating the new page: a new-day page
    // whose zt extra date is still wrong must not block yesterday's retry.
    for (const other of pendingDays(ctx)) {
      if (other !== day && !factsInflight.has(jobKey(ctx, other))) void runFactsJob(ctx, other);
    }
    const input = compactCloseInput(page, day, now);
    if (!input) return;
    const pending = latestInput(ctx, day);
    // Always persist the latest package. If a job is in flight, it gets its own
    // immutable copy and this newer input is queued for the next run.
    atomicWrite(pending, JSON.stringify(input));
    const key = jobKey(ctx, day);
    if (factsInflight.has(key)) factsDirty.add(key);
    else void runFactsJob(ctx, day);
    finishStatus(ctx);
  } catch { /* page remains usable; retry next close */ }
}

export async function waitForCloseFacts(): Promise<void> {
  while (factsInflight.size) await Promise.allSettled([...factsInflight.values()]);
}


export function readCloseFactsStatus(ctx: ServiceContext): Record<string, unknown> | null {
  try { return JSON.parse(fs.readFileSync(factsStatus(ctx), "utf8")) as Record<string, unknown>; } catch { return null; }
}

export function saveReviewClose(ctx: ServiceContext, page: PageResult, now = new Date()) {
  const { day, hm } = localClock(now, "Asia/Shanghai");
  if (hm < "15:35") return;
  // Retry yesterday's pending/jobs even when today's page is rejected as a
  // mixed-date package; a bad new page must not strand an older day.
  retryPendingCloseFacts(ctx);
  if (!usable(page, day) || !pageDatesOk(page, day)) return;
  const previous = readReviewClose(ctx, now);
  const available = (p: PageResult) => p.blocks.filter(b => b.status === "ok" || b.status === "partial").length;
  if (previous && available(page) < available(previous.page)) return;
  atomicWrite(file(ctx), JSON.stringify({ version: 1, day, saved_at: now.toISOString(), page } satisfies Snapshot));
  queueCloseFacts(ctx, page, day, now);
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

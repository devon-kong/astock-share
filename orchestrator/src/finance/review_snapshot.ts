import { DatabaseSync } from "node:sqlite";
import fs from "node:fs";
import path from "node:path";
import { execFile } from "node:child_process";
import { atomicWrite } from "../fsutil.ts";
import { pageQuery, ServiceError, type PageResult, type ServiceContext } from "../service.ts";
import { localClock } from "../notify.ts";
import { legacyPaths } from "./legacy/db.ts";
import { decodePayloadJson } from "./legacy/payload_codec.ts";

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

function compactCloseInput(page: PageResult, day: string, now: Date) {
  const blocks = new Map((page.blocks ?? []).map(b => [b.id, b as unknown as Record<string, unknown>]));
  const compact = (id: string, fields: string[]) => {
    const b = blocks.get(id); if (!b || !["ok","partial"].includes(String(b.status))) return null;
    const env = (b.envelope ?? {}) as Record<string, unknown>;
    const evidence = evidenceFields(b, new Set(fields));
    if (!evidence.length || evidence.some(e => e.period !== day)) return null;
    const extra = env.extra as Record<string, unknown> | undefined;
    if (b.status === "partial" && (!(id === "zt_pool" || id === "yzt") || typeof extra?.rows_total !== "number" || extra.rows_total <= 0)) return null;
    if ((extra?.date && extra.date !== day) || (id === "zt_pool" && extra?.date !== day)) return null;
    return { id, title: b.title, status: b.status, envelope: {
      ...env, evidence, extra: env.extra,
    }};
  };
  const compactBlocks = [
    compact("sentiment", ["limit_up_count","break_board_count","limit_down_count"]),
    compact("zt_pool", ["limit_up_pool_count","pool_limit_days"]),
    compact("yzt", ["yesterday_limit_up_pool_count","pool_change_pct"]),
    compact("dragon", ["dragon_tiger_market_count","dragon_tiger_market_stocks"]),
  ].filter(b => b !== null);
  if (!compactBlocks.length) return null;
  return { version: 1 as const, day, saved_at: now.toISOString(), page: { query: "review", context: page.context, blocks: compactBlocks } };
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
    // Preserve independent same-day blocks even if the previous job failed.
    // An in-flight job reads its immutable copy while the latest input is merged.
    try {
      const old = JSON.parse(fs.readFileSync(pending,"utf8")) as NonNullable<ReturnType<typeof compactCloseInput>>;
      if (old.version === 1 && old.day === day) {
        const blocks = new Map(old.page.blocks.map(b=>[b.id,b]));
        for (const b of input.page.blocks) {
          if (blocks.get(b.id)?.status !== "ok" || b.status === "ok") blocks.set(b.id,b);
        }
        input.page.blocks = [...blocks.values()];
      }
    } catch { /* no readable same-day input */ }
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
  if (!usable(page, day)) return;
  queueCloseFacts(ctx, page, day, now);
  if (!pageDatesOk(page, day)) return;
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

// Only the current view may use later evidence. The immutable close packet retains its original cutoff.
export function withLateDragon(ctx: ServiceContext, saved: Snapshot, now = new Date()): PageResult {
  const { day, page } = saved;
  const block = page.blocks.find(b => b.id === "dragon");
  if (!block || block.status === "ok" || !/^\d{4}-\d{2}-\d{2}$/.test(day)
      || localClock(now, "Asia/Shanghai").day !== day) return page;
  try {
    const p = legacyPaths(ctx.repoRoot,ctx);
    const dir = path.join(p.root,"data","raw","shortline-sync",day);
    const read = (name: string) => {
      const filename = fs.realpathSync(path.join(dir,name));
      if (!filename.startsWith(fs.realpathSync(path.join(p.root,"data")) + path.sep)
          || fs.statSync(filename).size > 8_000_000) throw Error("原件不可读");
      return JSON.parse(fs.readFileSync(filename,"utf8"));
    };
    const env = read("fetch/em_daily_dragon_tiger.json");
    const fetched = Date.parse(env.fetched_at);
    if (!(fetched > Date.parse(saved.saved_at) && fetched <= now.getTime()) || env.status !== "ok"
        || env.script !== "em_daily_dragon_tiger" || !Array.isArray(env.evidence)
        || env.evidence.some((e: {period: string}) => e.period !== day)) return page;
    const db = new DatabaseSync(p.sqlite,{readOnly:true});
    let fact: Record<string, unknown> | null = null;
    try {
      const row = db.prepare("SELECT payload FROM vra_review_close WHERE trade_date=? AND kind='shortline_facts'").get(day) as { payload?: unknown } | undefined;
      fact = decodePayloadJson<Record<string, unknown>>(row?.payload);
    } finally { db.close(); }
    if (!fact) return page;
    const ref = fact.dragon_detail_pointer;
    if (!fact.dragon_detail_available || fact.date !== day || typeof ref !== "string"
        || !ref.startsWith("raw/shortline-sync/"+day+"/raw/") || !/^[a-zA-Z0-9_.-]+\.json$/.test(path.basename(ref))) return page;
    const local = "raw/"+path.basename(ref);
    if (!env.evidence.some((e: {raw_ref: string}) => e.raw_ref === local)) return page;
    const raw = read(local);
    const rows = raw.result?.data;
    if (!raw.success || raw.result?.pages !== 1 || !Array.isArray(rows) || !rows.length
        || rows.length !== raw.result.count || rows.length !== fact.dragon_rows
        || rows.some((r: {TRADE_DATE: string}) => r.TRADE_DATE.slice(0,10) !== day)
        || new Set(rows.map((r: {TRADE_ID: string}) => r.TRADE_ID)).size !== rows.length
        || new Set(rows.map((r: {SECURITY_CODE: string}) => r.SECURITY_CODE)).size !== fact.dragon_stocks) return page;
    const field = (key: string) => env.evidence.find((e: {field: string}) => e.field === key)?.value;
    if (field("dragon_tiger_market_count") !== fact.dragon_rows || field("dragon_tiger_market_stocks") !== fact.dragon_stocks) return page;
    return {...page,blocks: page.blocks.map(b => b !== block ? b : {
      id:b.id,title:b.title,status:"ok",cached:true,fetched_at:env.fetched_at,envelope:env,
    })};
  } catch { return page; }
}

export async function reviewDashboard(ctx: ServiceContext, body: Record<string, unknown>, signal: AbortSignal) {
  if (body.action !== "load") throw new ServiceError("bad_request", "请选择加载复盘");
  const stored = body.refresh === true ? null : readReviewClose(ctx);
  if (stored) return { ...withLateDragon(ctx,stored), close_saved_at: stored.saved_at };
  const page = await pageQuery(ctx, { query: "review", refresh: body.refresh === true,
    mode: body.mode === "live" ? "live" : undefined, signal });
  signal.throwIfAborted();
  saveReviewClose(ctx, page);
  return page;
}

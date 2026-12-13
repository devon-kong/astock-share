import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { JobDeferred, type JobContext, type JobResult } from "../../notify.ts";
import { ServiceError, type ServiceContext } from "../../service.ts";
import { LegacyData, accessible, chinaDay, choice, closeIdleLegacyReaders, invalidateLegacyCache, num, obj, runProcess, shiftDay, text, validDay } from "./db.ts";
import { retryPendingCloseFacts } from "../review_snapshot.ts";
import { claimSync, readSyncState } from "./sync_lock.ts";

const SCOPES = ["market_close", "post_disclosure", "all", "range"] as const;
export type SyncScope = typeof SCOPES[number];
const STORAGE_MODES = ["compact", "full"] as const;
export type SyncStorageMode = typeof STORAGE_MODES[number];
export type SyncPrefs = { years: number; storage: SyncStorageMode };
const DEFAULT_PREFS: SyncPrefs = { years: 1, storage: "compact" };

function prefsPath(syncFile: string | null): string | null {
  return syncFile ? path.join(path.dirname(syncFile), "sync-prefs.json") : null;
}

function readSyncPrefs(syncFile: string | null): SyncPrefs {
  const file = prefsPath(syncFile);
  if (!file) return { ...DEFAULT_PREFS };
  try {
    const raw = obj(JSON.parse(readFileSync(file, "utf8")));
    const y = typeof raw.years === "number" && Number.isInteger(raw.years) && raw.years >= 1 && raw.years <= 10
      ? raw.years : DEFAULT_PREFS.years;
    const s = raw.storage === "compact" || raw.storage === "full" ? raw.storage : DEFAULT_PREFS.storage;
    return { years: y, storage: s };
  } catch {
    return { ...DEFAULT_PREFS };
  }
}

function writeSyncPrefs(syncFile: string | null, prefs: SyncPrefs): void {
  const file = prefsPath(syncFile);
  if (!file) return;
  try {
    mkdirSync(path.dirname(file), { recursive: true });
    writeFileSync(file, JSON.stringify(prefs, null, 2), "utf8");
  } catch { /* non-fatal preference persistence */ }
}
type Task = { id: string; label: string; args: string[]; timeout: number };
type TaskSummary = { id: string; label: string; status: "ok" | "failed" | "skipped" | "running"; started_at: string | null; finished_at: string | null; exit_code: number | null; summary: string };
type StatusFile = { current_scope: SyncScope | null; last_run_at: string; last_ok_at: string | null; last_error: string | null; db_latest_day: string | null; running: boolean; tasks: TaskSummary[] };
const tables = [
  ["index_daily", "交易所指数", "trade_date"], ["benchmark_close_daily", "国证 A 指", "trade_date"],
  ["market_daily", "交易所成交与市值", "trade_date"], ["market_breadth_daily", "市场宽度", "trade_date"],
  ["stock_money_flow_daily", "逐股资金", "trade_date"], ["market_money_flow_daily", "市场与行业资金", "trade_date"],
  ["margin_flow_daily", "融资", "trade_date"], ["connect_daily", "互联互通", "trade_date"],
  ["market_event", "市场公告", "published_local_date"], ["event_calendar_entry", "官方大事日历", "calendar_date"],
] as const;

export function marketSyncStatus(ctx: ServiceContext, includeCoverage = true) {
  const d = new LegacyData(ctx);
  try {
    const { state,busy } = readSyncState(d.syncFile);
    const scope = SCOPES.find(s => s === state.current_scope) ?? null;
    const interrupted = !busy && state.running === true;
    const tasks = Array.isArray(state.tasks) ? state.tasks.flatMap((raw): TaskSummary[] => {
      const item = obj(raw), id = text(item.id), label = text(item.label);
      const { status } = item;
      if (!id || !label || (status !== "ok" && status !== "failed" && status !== "skipped" && status !== "running")) {
        d.gap("同步状态包含无法读取的任务记录");
        return [];
      }
      const wasInterrupted = interrupted && status === "running";
      return [{id,label,status:wasInterrupted ? "failed" : status,started_at:text(item.started_at),finished_at:text(item.finished_at),
        exit_code:num(item.exit_code),summary:wasInterrupted ? "上一进程中断" : text(item.summary) ?? ""}];
    }) : [];
    if (interrupted) d.gap("上一次同步进程中断");
    const coverage = includeCoverage && d.available ? tables.map(([table,label,date]) => {
      const r = d.all(`SELECT (SELECT min(${date}) FROM ${table}) AS min_date,
        (SELECT max(${date}) FROM ${table}) AS max_date,(SELECT count(*) FROM ${table}) AS n`, [],label,120_000)[0];
      return { table,label,min_date:text(r?.min_date),max_date:text(r?.max_date),rows:num(r?.n) ?? 0 };
    }) : [];
    const days = d.days();
    const prefs = readSyncPrefs(d.syncFile);
    return { available:d.available, legacy_root:d.paths.root,sqlite_exists:d.sqliteExists,unlocks_exists:d.unlocksExists,python_exists:d.pythonExists,
      db_latest_day:days.at(-1) ?? null,running:busy,current_scope:busy ? scope : null,last_run_at:text(state.last_run_at),last_ok_at:text(state.last_ok_at),
      last_error:interrupted ? "上一进程中断" : text(state.last_error),tasks,coverage,gaps:d.gaps,prefs };
  } finally { d.close(); }
}

// Reuse the verified legacy writers but limit writes to missing/recent sessions; the `full` CLI traverses the whole archive.
const marketClose = readFileSync(new URL("./market_close.py", import.meta.url), "utf8");
const closeMetrics = readFileSync(new URL("./close_metrics.py", import.meta.url), "utf8");
function withCloseFallback(primary: string) {
  return `import sys
try:
    exec(${JSON.stringify(primary)})
except Exception as primary_error:
    helpers = {"__name__": "close_metrics"}
    exec(${JSON.stringify(closeMetrics)}, helpers)
    helpers["collect"]("structure", sys.argv[-1])
    raise RuntimeError("当日市场汇总已补齐，完整行业归档仍有缺口") from primary_error`;
}
const stockFlow = `import sys
from contextlib import closing
from stock_market.money_flow import ROOT,connect_db,refresh
with closing(connect_db(ROOT/'data/market.sqlite')) as db, db:
    refresh(db,*sys.argv[1:3],rolling=len(sys.argv)==3,force=len(sys.argv)>3)`;
const financeCode = `
import sys
from stock_market.money_flow import financing,connect_db,ROOT
with connect_db(ROOT/'data/market.sqlite') as db:
    financing(db,sys.argv[1],sys.argv[2],True)
print('融资披露更新完成')
`;
const cmd = (id: string,label: string,args: string[],minutes: number): Task => ({id,label,args,timeout:minutes*60_000});
function taskPlan(scope: SyncScope, closeDay: string, latest: string | null, asOf: string, disclosureDay: string, flowLatest: string | null) {
  // This is incremental, not an archive bootstrap. Limit one run to a week of new exchange sessions.
  const floor = shiftDay(closeDay,-6);
  const since = (archived: string | null) => {
    const next = archived && archived < closeDay ? shiftDay(archived,1) : closeDay;
    return next < floor ? floor : next;
  };
  const start = since(latest);
  const close = [
    cmd("market_prices","指数、成交额和市值",["-c",marketClose,closeDay,start],8),
    cmd("daily_breadth","三所市场宽度",["-m","stock_market.daily_breadth",closeDay,"--apply"],5),
    cmd("daily_structure","市场结构与风格",["-c",withCloseFallback("import runpy; runpy.run_module('stock_market.daily_structure', run_name='__main__')"),closeDay],5),
    cmd("stock_flow","新浪四档和行业资金",["-c",stockFlow,since(flowLatest),closeDay],12),
  ];
  const disclosure = [
    cmd("margin","融资买入与净买入",["-c",financeCode,shiftDay(disclosureDay,-10),disclosureDay],6),
    cmd("connect_close","互联互通收盘",["-m","stock_market.connect_close",disclosureDay],5),
    cmd("event_calendar","中美官方大事与解禁快照",["-m","stock_market.event_calendar","--as-of",asOf,"--no-render"],12),
    // 两融余额与沪深300估值写 vra_review_close;首次/停机补源窗口内的缺日,
    // 平时回看 10 天。值、采集状态/错误按日去重，指标值 revision 只随源值变化。
    cmd("margin_valuation","两融余额与沪深300估值",["-m","stock_market.margin_valuation","sync","--day",disclosureDay,"--lookback","10"],8),
  ];
  return scope === "market_close" ? close : scope === "post_disclosure" ? disclosure : [...close,...disclosure];
}
type Options = {
  runner?: typeof runProcess;
  now?: Date;
  scheduledDay?: string;
  confirmedCloseDay?: string;
  flowDay?: string;
  years?: number;
  storage?: SyncStorageMode;
  signal?: AbortSignal;
};
function rangeTaskPlan(sqlitePath: string, years: number, storage: SyncStorageMode): Task[] {
  const modeLabel = storage === "compact" ? "精简模式" : "完整审计模式";
  return [
    cmd("range_fast", `快通道增量补齐（近 ${years} 年 · ${modeLabel}）`, [
      "-m", "stock_market.range_sync", "--db", sqlitePath, "--years", String(years), "--storage", storage, "--channel", "fast",
    ], 25),
    cmd("range_slow", `慢通道资金流增量补齐（近 ${years} 年 · ${modeLabel}）`, [
      "-m", "stock_market.range_sync", "--db", sqlitePath, "--years", String(years), "--storage", storage, "--channel", "slow",
    ], 45),
  ];
}
export function startMarketSync(ctx: ServiceContext, scope: SyncScope, opts: Options) {
  const old = marketSyncStatus(ctx);
  const response = (accepted: boolean,already_running: boolean,message: string,status = old, completion: Promise<string | null> | null = null) =>
    ({ result:{accepted,already_running,scope,message,status},completion });
  if (old.running) return response(false,true,"同步任务正在运行");
  const p = new LegacyData(ctx);
  let day: string;
  try {
    opts.signal?.throwIfAborted();
    if (!p.syncFile || !p.available || !p.pythonExists || !accessible(path.join(p.paths.codeRoot,"stock_market"),true)) return response(false,false,"旧库、Python 或同步模块不可用");
    const now = opts.now ?? new Date();
    const today = opts.scheduledDay ?? chinaDay(now);
    const hhmm = new Intl.DateTimeFormat("en-GB",{timeZone:"Asia/Shanghai",hour:"2-digit",minute:"2-digit",hourCycle:"h23"}).format(now);
    // Scheduler gates today's sessions; manual runs without a confirmed session use the archive unless it's a weekday after close.
    const afterClose = hhmm >= "15:00";
    const weekday = new Date(`${today}T00:00:00Z`).getUTCDay();
    const archived = p.session(afterClose ? today : shiftDay(today,-1)).day;
    const known = p.all("SELECT session FROM calendar_day WHERE calendar_code='SSE' AND day=?",[today],"交易日历")[0]?.session;
    const todayClosed = afterClose && (opts.scheduledDay || known === "full" || known === "half" || (!known && weekday > 0 && weekday < 6));
    day = opts.confirmedCloseDay ?? (todayClosed ? today : archived ?? "");
    const disclosureDay = opts.confirmedCloseDay ?? (scope === "all" || (afterClose && opts.scheduledDay) ? day : archived ?? day);
    if (!day) return response(false,false,"没有可同步的已收盘交易日");
    const flowLatest = old.coverage.find(table => table.table === "market_money_flow_daily")?.max_date ?? null;
    if (opts.flowDay) {
      const session = p.all("SELECT session FROM calendar_day WHERE calendar_code='SSE' AND day=?",[opts.flowDay],"交易日历")[0]?.session;
      if (opts.flowDay > day || (session !== "full" && session !== "half")) {
        return response(false,false,"请选择已收盘的交易日补取资金");
      }
    }
    const savedPrefs = readSyncPrefs(p.syncFile);
    const effectiveYears = opts.years ?? savedPrefs.years;
    const effectiveStorage: SyncStorageMode = opts.storage ?? savedPrefs.storage;
    if (opts.years !== undefined || opts.storage !== undefined) {
      writeSyncPrefs(p.syncFile, { years: effectiveYears, storage: effectiveStorage });
    }
    const gapDays = old.db_latest_day && day > old.db_latest_day
      ? Math.round((Date.parse(`${day}T00:00:00Z`) - Date.parse(`${old.db_latest_day}T00:00:00Z`)) / 86_400_000)
      : 0;
    const useRange = !opts.flowDay && (
      scope === "range"
      || opts.years !== undefined
      || (scope === "all" && (!old.db_latest_day || gapDays > 7))
    );
    const tasks = opts.flowDay
      ? [cmd("stock_flow",`${opts.flowDay} 逐股与行业资金`,["-c",stockFlow,opts.flowDay,opts.flowDay,"force"],12)]
      : useRange
        ? rangeTaskPlan(p.paths.sqlite, effectiveYears, effectiveStorage)
        : taskPlan(scope,day,old.db_latest_day,today,disclosureDay,flowLatest);
    if (!opts.flowDay && !useRange) tasks.push(cmd("review_facts","已收盘短线快照归档",["-m","stock_market.review_facts","--day",day,
      "--replay-snapshots",path.join(ctx.dataRoot,"snapshots"),"--saved-close",path.join(ctx.dataRoot,"shortline","review-close.json"),"--db",p.paths.sqlite,"--rolling"],8));
    if (!opts.flowDay && !useRange) tasks.push(cmd("review_quality","复盘逐项查缺",["-m","stock_market.review_queue","--through",day,"--shortline-root",ctx.dataRoot,
      ...(scope === "market_close" ? [] : ["--retry"])],15));
    const state: StatusFile = { current_scope:scope,last_run_at:now.toISOString(),last_ok_at:null,last_error:null,db_latest_day:old.db_latest_day,running:true,
      tasks:tasks.map(({id,label})=>({id,label,status:"skipped",started_at:null,finished_at:null,exit_code:null,summary:"等待运行"})) };
    const lease = claimSync(p.syncFile, previous => {
      state.last_ok_at=text(previous.last_ok_at);
      return state;
    });
    if (!lease) return response(false,true,"同步锁已被占用",marketSyncStatus(ctx));
    if (!opts.flowDay) retryPendingCloseFacts(ctx);
    const promise = (async () => {
      try {
        let nonTradingDay = false;
        for (const [i,t] of tasks.entries()) {
          const s = state.tasks[i]!;
          if (nonTradingDay && ["daily_breadth","daily_structure","stock_flow","review_facts","review_quality"].includes(t.id)) {
            s.summary = "指定日期不是 A 股交易日";
            continue;
          }
          const retry = nonTradingDay && archived && disclosureDay !== archived
            ? taskPlan("post_disclosure",archived,old.db_latest_day,today,archived,flowLatest).find(x => x.id === t.id)
            : undefined;
          Object.assign(s,{status:"running",started_at:new Date().toISOString(),summary:"运行中"});
          opts.signal?.throwIfAborted();
          lease.write(state);
          try {
            const r = await (opts.runner ?? runProcess)(p.paths.python,(retry ?? t).args,{cwd:p.paths.codeRoot,env:{...process.env,VRA_MARKET_ROOT:p.paths.root,PYTHONPATH:p.paths.codeRoot},timeout:t.timeout,signal:opts.signal,recordWorker:lease.recordWorker});
            const lingering = lease.workerAlive();
            const failed = r.timedOut || opts.signal?.aborted || lingering;
            nonTradingDay ||= !failed && t.id === "market_prices" && r.code === 3;
            Object.assign(s,{ status:failed ? "failed" : t.id === "market_prices" && nonTradingDay ? "skipped" : r.code === 0 ? "ok" : "failed",exit_code:r.code,summary:[r.timedOut ? "任务超时" : null,lingering ? "同步子进程组仍在运行" : null,r.stdout.trim(),r.stderr.trim()].filter(Boolean).join("\n").slice(-1800) || (r.code === 0 ? "完成" : "进程异常退出") });
          } catch (e) { Object.assign(s,{status:"failed",summary:String(e).slice(0,500)}); }
          s.finished_at = new Date().toISOString();
          if (s.status === "failed") state.last_error = state.tasks.filter(task => task.status === "failed").map(task => task.label).join("、") + "未完成";
          invalidateLegacyCache();
          lease.write(state);
          if (lease.workerAlive() || opts.signal?.aborted) break;
        }
        if (!state.last_error) {
          if (state.tasks.some(t => t.status === "ok")) state.last_ok_at = new Date().toISOString();
          else state.last_error = "没有已完成的同步任务";
        }
      } catch (e) { state.last_error = String(e).slice(0,500); }
      finally {
        try {
          invalidateLegacyCache();
          const fresh = new LegacyData(ctx);
          try { state.db_latest_day = fresh.days().at(-1) ?? null; } finally { fresh.close(); }
        } catch (e) { state.last_error = String(e).slice(0,500); }
        finally { state.running = false; state.current_scope = null; lease.finish(state); }
      }
      return state.last_error;
    })();
    return response(true,false,"同步已启动",{...old,running:true,current_scope:scope,last_run_at:state.last_run_at,last_ok_at:state.last_ok_at,last_error:null,prefs:{years:effectiveYears,storage:effectiveStorage},tasks:state.tasks.map(s => ({...s}))},promise);
  } finally { p.close(); }
}
export function triggerMarketSync(ctx: ServiceContext, scope: SyncScope, opts: Options = {}) {
  const { result,completion } = startMarketSync(ctx,scope,opts);
  void completion?.catch(e => console.error("历史数据同步状态写入失败",e));
  return result;
}
export async function marketSyncView(ctx: ServiceContext, q: Record<string,string> = {}) {
  return marketSyncStatus(ctx, q.coverage !== "0");
}
type PruneOpts = {
  mode: "prune_preview" | "prune_apply";
  keepYears?: number;
  coldStockOnly: boolean;
  keepHotDays?: number;
  runner?: typeof runProcess;
};

async function runMarketPrune(ctx: ServiceContext, opts: PruneOpts) {
  const p = new LegacyData(ctx);
  let syncFile: string | null;
  let sqlitePath: string;
  let pythonBin: string;
  let codeRoot: string;
  let marketRoot: string;
  try {
    if (!p.syncFile || !p.available || !p.pythonExists || !accessible(path.join(p.paths.codeRoot, "stock_market"), true)) {
      throw new ServiceError("sync_unavailable", "历史库、Python 或清理模块不可用");
    }
    syncFile = p.syncFile;
    sqlitePath = p.paths.sqlite;
    pythonBin = p.paths.python;
    codeRoot = p.paths.codeRoot;
    marketRoot = p.paths.root;
  } finally {
    p.close();
  }

  const args = [
    "-m", "stock_market.storage_compact", "prune",
    "--db", sqlitePath,
    ...(opts.coldStockOnly ? ["--cold-stock-only"] : ["--keep-years", String(opts.keepYears)]),
    ...(opts.keepHotDays !== undefined ? ["--keep-hot-days", String(opts.keepHotDays)] : []),
    opts.mode === "prune_apply" ? "--apply" : "--preview",
  ];
  const env = { ...process.env, VRA_MARKET_ROOT: marketRoot, PYTHONPATH: codeRoot };

  if (opts.mode === "prune_preview") {
    const r = await (opts.runner ?? runProcess)(pythonBin, args, { cwd: codeRoot, env, timeout: 120_000 });
    if (r.timedOut) throw new ServiceError("prune_timeout", "清理预览超时");
    if (r.code !== 0) {
      throw new ServiceError("prune_failed", (r.stderr.trim() || r.stdout.trim() || "清理预览失败").slice(0, 500));
    }
    try {
      return JSON.parse(r.stdout.trim()) as Record<string, unknown>;
    } catch {
      throw new ServiceError("prune_failed", "清理预览返回了无效 JSON");
    }
  }

  // prune_apply: acquire single-flight sync lock
  const now = new Date();
  let savedState: Record<string, unknown> = {};
  const lease = claimSync(syncFile, previous => {
    savedState = {
      ...previous,
      current_scope: null,
      last_run_at: now.toISOString(),
      last_error: null,
      running: true,
    };
    return savedState;
  });
  if (!lease) {
    throw new ServiceError("already_running", "同步或清理任务正在运行");
  }

  try {
    invalidateLegacyCache();
    closeIdleLegacyReaders();
    const r = await (opts.runner ?? runProcess)(pythonBin, args, {
      cwd: codeRoot,
      env,
      timeout: 30 * 60_000,
      recordWorker: lease.recordWorker,
    });
    if (r.timedOut) throw new ServiceError("prune_timeout", "历史数据清理超时");
    if (r.code !== 0) {
      throw new ServiceError("prune_failed", (r.stderr.trim() || r.stdout.trim() || "历史数据清理失败").slice(0, 500));
    }
    let result: Record<string, unknown>;
    try {
      result = JSON.parse(r.stdout.trim()) as Record<string, unknown>;
    } catch {
      throw new ServiceError("prune_failed", "历史数据清理返回了无效 JSON");
    }

    if (opts.keepYears !== undefined) {
      const prefs = readSyncPrefs(syncFile);
      if (prefs.years > opts.keepYears) {
        writeSyncPrefs(syncFile, { ...prefs, years: opts.keepYears });
      }
    }

    invalidateLegacyCache();
    const fresh = new LegacyData(ctx);
    try {
      savedState.db_latest_day = fresh.days().at(-1) ?? null;
    } finally {
      fresh.close();
    }
    savedState.running = false;
    lease.finish(savedState);
    return { accepted: true, result, status: marketSyncStatus(ctx) };
  } catch (err) {
    savedState.running = false;
    savedState.last_error = err instanceof Error ? err.message.slice(0, 500) : String(err).slice(0, 500);
    try {
      lease.finish(savedState);
    } catch { /* ignore lock release error if already released */ }
    throw err;
  }
}

export function marketSyncAct(ctx: ServiceContext, body: unknown, opts?: { runner?: typeof runProcess }) {
  const b = obj(body);
  if (b.action !== undefined) {
    if (b.action !== "prune_preview" && b.action !== "prune_apply") {
      throw new ServiceError("bad_request", "无效的同步操作");
    }
    if (b.cold_stock_only !== undefined && typeof b.cold_stock_only !== "boolean") {
      throw new ServiceError("bad_request", "cold_stock_only 必须为布尔值");
    }
    const coldStockOnly = b.cold_stock_only === true;
    const hasYears = b.keep_years !== undefined && b.keep_years !== null;
    if (coldStockOnly === hasYears) {
      throw new ServiceError("bad_request", "必须且只能指定保留年限 (1..9) 或仅清理逐股明细之一");
    }
    let keepYears: number | undefined;
    if (hasYears) {
      if (typeof b.keep_years !== "number" || !Number.isInteger(b.keep_years) || b.keep_years < 1 || b.keep_years > 9) {
        throw new ServiceError("bad_request", "保留年限必须为 1 到 9 的整数");
      }
      keepYears = b.keep_years;
    }
    if (b.action === "prune_apply" && b.confirm !== true) {
      throw new ServiceError("bad_request", "执行清理必须显式确认 confirm=true");
    }
    return runMarketPrune(ctx, {
      mode: b.action,
      keepYears,
      coldStockOnly,
      runner: opts?.runner,
    });
  }
  const v = b.scope;
  if (v !== undefined && (typeof v !== "string" || !SCOPES.includes(v as SyncScope))) throw new ServiceError("bad_request","无效的同步范围");
  const day = b.flow_date;
  if (day !== undefined && (v !== "market_close" || !validDay(day))) throw new ServiceError("bad_request","资金补取日期或范围无效");
  let years: number | undefined;
  if (b.years !== undefined) {
    if (typeof b.years !== "number" || !Number.isInteger(b.years) || b.years < 1 || b.years > 10) {
      throw new ServiceError("bad_request","回溯年限必须为 1 到 10 的整数");
    }
    years = b.years;
  }
  let storage: SyncStorageMode | undefined;
  if (b.storage !== undefined) {
    if (typeof b.storage !== "string" || !STORAGE_MODES.includes(b.storage as SyncStorageMode)) {
      throw new ServiceError("bad_request","存储模式必须为 compact 或 full");
    }
    storage = b.storage as SyncStorageMode;
  }
  const chosenScope = years !== undefined && v === undefined ? "range" : choice(v as string | undefined,SCOPES,"all");
  return triggerMarketSync(ctx,chosenScope,{flowDay:day as string | undefined,years,storage,runner:opts?.runner});
}
export async function legacySyncJob(j: JobContext, scope: Exclude<SyncScope,"all" | "range">): Promise<JobResult> {
  const { result, completion } = startMarketSync(j.ctx,scope,{ now:j.now,scheduledDay:j.day,signal:j.signal });
  if (result.already_running) throw new JobDeferred(result.message);
  if (!completion) throw new ServiceError("sync_unavailable",result.message);
  const failure = await completion;
  if (failure) throw new ServiceError("sync_failed",failure);
  return { messages:[],note:"同步已完成" };
}

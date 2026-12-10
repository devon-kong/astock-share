import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { DatabaseSync, type SQLInputValue, type SQLOutputValue } from "node:sqlite";
import { spawn } from "node:child_process";
import { serviceContext, ServiceError, type ServiceContext } from "../../service.ts";
import { readSyncState, syncStore } from "./sync_lock.ts";

export type Row = Record<string, SQLOutputValue>;
export type JsonObject = Record<string, unknown>;
export const obj = (v: unknown): JsonObject => v && typeof v === "object" && !Array.isArray(v) ? v as JsonObject : {};
export const text = (v: unknown): string | null => typeof v === "string" && v.trim() ? v : null;
export const num = (v: unknown): number | null => typeof v === "number" && Number.isFinite(v) ? v : null;
export const yuan = (v: unknown) => num(v) === null ? null : Number(v) / 100;
export const sum = (a: (number | null)[]): number | null => a.length && a.every(v => v !== null) ? (a as number[]).reduce((s,v) => s + v, 0) : null;
export const mean = (a: (number | null)[]) => div(sum(a), a.length);
export const div = (a: number | null, b: number | null) => a !== null && b !== null && b !== 0 ? a / b : null;
export const diff = (a: number | null, b: number | null) => a !== null && b !== null ? a - b : null;
export const pct = (a: number | null, b: number | null) => { const v = div(a,b); return v === null ? null : 100*v; };
export const change = (a: number | null, b: number | null) => pct(diff(a,b), b);
const chinaDateFormat = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit" });
export const chinaDay = (d = new Date()) => chinaDateFormat.format(d);
export const shiftDay = (day: string, n: number) => new Date(Date.parse(day + "T00:00:00Z") + n * 86_400_000).toISOString().slice(0,10);
export function validDay(s: unknown): s is string {
  return typeof s === "string" && /^\d{4}-\d{2}-\d{2}$/.test(s) && Number.isFinite(Date.parse(s)) && new Date(s).toISOString().slice(0,10) === s;
}
export function dayParam(v?: string): string | null {
  if (!v) return null;
  if (!validDay(v)) throw new ServiceError("bad_request", "日期须为有效的 YYYY-MM-DD");
  return v;
}
export function choice<T extends string>(v: string | undefined, values: readonly T[], fallback: T): T {
  if (!v) return fallback;
  if (!values.includes(v as T)) throw new ServiceError("bad_request", `不支持的参数，允许值：${values.join("、")}`);
  return v as T;
}
export function legacyPaths(repoRoot?: string, ctx = serviceContext({repoRoot})) {
  const root = path.resolve(process.env.VRA_MARKET_ROOT || path.join(ctx.dataRoot,"market"));
  const python = path.isAbsolute(ctx.python) ? ctx.python : (ctx.python.includes(path.sep) ? path.resolve(ctx.repoRoot,ctx.python) :
    (process.env.PATH ?? "").split(path.delimiter).map(dir => path.join(dir,ctx.python + (process.platform === "win32" && !ctx.python.endsWith(".exe") ? ".exe" : ""))).find(f => accessible(f,false,fs.constants.X_OK)) ?? ctx.python);
  const data = path.join(root, "data");
  return { root, sqlite: path.join(data,"market.sqlite"), unlocks: path.join(data,"calendar-unlocks.json"), coverage: path.join(data,"event-source-coverage.json"), structure: path.join(data,"raw/daily-structure"), duckdb: path.join(data,"raw/breadth/ashare_pit.duckdb"), python, codeRoot:ctx.repoRoot };
}
export function accessible(p: string, directory = false, mode = fs.constants.R_OK): boolean {
  try { fs.accessSync(p,mode); const st = fs.statSync(p); return directory ? st.isDirectory() : st.isFile(); } catch { return false; }
}

const cache = new Map<string, { until: number; value: unknown }>();
export function invalidateLegacyCache(): void { cache.clear(); }
export function cached<T>(key: string, fn: () => T, ttl = 25_000): T {
  const have = cache.get(key);
  if (have && have.until > Date.now()) return have.value as T;
  const value = fn();
  if (cache.size >= 240) cache.delete(cache.keys().next().value!);
  cache.set(key,{ until: Date.now() + ttl, value });
  return value;
}
// Cache completed reads only: one disconnected HTTP client must not cancel another client's subprocess.
export async function cachedRead<T>(key:string,fn:()=>Promise<T>,signal?:AbortSignal,ttl=25_000):Promise<T> {
  signal?.throwIfAborted();
  const have=cache.get(key);
  if(have && have.until>Date.now()) return have.value as T;
  const value=await fn();
  signal?.throwIfAborted();
  return cached(key,()=>value,ttl);
}
export function readJson(file: string): unknown {
  return cached(`json:${file}`, () => JSON.parse(fs.readFileSync(file,"utf8")) as unknown);
}

// data_version is local to a connection, so keep a reader between nearby requests.
// Do not cache across a reopen (including replacement of the main file).
interface MarketReader {
  db: DatabaseSync;
  id: number;
  identity: string;
  users: number;
  idle?: NodeJS.Timeout;
}
const readers = new Map<string, MarketReader>();
let readerId = 0;
function acquireReader(file: string): MarketReader {
  const { dev, ino } = fs.statSync(file, { bigint: true });
  const identity = `${dev}:${ino}`;
  let reader = readers.get(file);
  if (reader && reader.identity !== identity) {
    // The main file was replaced (offline compact/migration). Never serve the
    // old inode; close it now if idle, otherwise its last user closes it.
    if (reader.users === 0) closeReader(file, reader);
    reader = undefined;
  }
  if (!reader) {
    let db: DatabaseSync;
    try {
      // No CREATE, and no application writes. A read/write-capable handle lets
      // SQLite checkpoint and remove WAL sidecars on last close when permitted.
      db = new DatabaseSync(new URL("?mode=rw", pathToFileURL(file)));
    } catch {
      db = new DatabaseSync(file,{ readOnly: true });
    }
    try { db.exec("PRAGMA query_only=ON; PRAGMA busy_timeout=300"); }
    catch (e) { db.close(); throw e; }
    reader = {db, identity, id: ++readerId, users: 0};
    readers.set(file, reader);
  }
  clearTimeout(reader.idle);
  reader.users++;
  return reader;
}
function closeReader(file: string, reader: MarketReader): void {
  clearTimeout(reader.idle);
  if (readers.get(file) === reader) readers.delete(file);
  reader.db.close();
}
function releaseReader(file: string, reader: MarketReader): void {
  if (--reader.users !== 0) return;
  reader.idle = setTimeout(() => closeReader(file,reader), 25_000).unref();
}
// Flush idle handles before removing a disposable root (Windows locks open files).
export function closeIdleLegacyReaders(): void {
  for (const [file,reader] of readers) if (!reader.users) closeReader(file,reader);
}
function dataVersion(db: DatabaseSync) {
  return db.prepare("PRAGMA data_version").get()!.data_version;
}

export interface LegacyMeta {
  available: boolean;
  db_latest_day: string | null;
  requested_date: string | null;
  resolved_date: string | null;
  is_historical: boolean;
  sync_last_ok_at: string | null;
  gaps: string[];
}
export class LegacyData {
  readonly paths;
  readonly syncFile: string | null;
  readonly gaps: string[] = [];
  readonly sqliteExists: boolean;
  readonly pythonExists: boolean;
  readonly unlocksExists: boolean;
  private reader: MarketReader | null = null;
  private inSnapshot = false;
  private snapshotVersion: SQLOutputValue | undefined;
  readonly ctx: ServiceContext;
  // A pinned snapshot must be closed before the caller yields to async work.
  constructor(ctx: ServiceContext, snapshot = false) {
    this.ctx = ctx;
    this.paths = legacyPaths(ctx.repoRoot,ctx);
    this.syncFile = syncStore(this.paths.sqlite);
    this.sqliteExists = accessible(this.paths.sqlite);
    this.pythonExists = accessible(this.paths.python, false, fs.constants.X_OK);
    this.unlocksExists = accessible(this.paths.unlocks);
    if (!this.sqliteExists) this.gap("缺少可读的 data/market.sqlite");
    else {
      try {
        const { db } = this.reader = acquireReader(this.paths.sqlite);
        if (snapshot) {
          db.exec("BEGIN");
          this.inSnapshot = true;
        }
        // BEGIN is deferred. A real read pins the SQLite snapshot before its
        // version is sampled, including when all application queries are cached.
        db.prepare("SELECT name FROM sqlite_schema LIMIT 1").get();
        if (snapshot) this.snapshotVersion = dataVersion(db);
      } catch { this.close(); this.gap("历史 SQLite 无法读取"); }
    }
    if (!this.unlocksExists) this.gap("缺少 data/calendar-unlocks.json");
    if (!accessible(this.paths.coverage)) this.gap("缺少 data/event-source-coverage.json");
    if (!accessible(this.paths.structure,true)) this.gap("缺少 data/raw/daily-structure/");
    if (!this.pythonExists) this.gap("项目 Python 不可执行");
  }
  gap(s: string) { if (!this.gaps.includes(s)) this.gaps.push(s); }
  close() {
    const reader = this.reader;
    if (!reader) return;
    this.reader = null;
    try { if (this.inSnapshot) reader.db.exec("ROLLBACK"); }
    finally { releaseReader(this.paths.sqlite, reader); }
  }
  get available() { return this.reader !== null; }
  /** File identity used by narrow per-day facts; changes on replacement, not on WAL commit. */
  fileSignature(): string {
    try {
      const st = fs.statSync(this.paths.sqlite, { bigint: true });
      return `${st.dev}:${st.ino}:${st.size}:${st.mtimeNs}`;
    } catch { return "none"; }
  }
  /** Cache key that changes on commit (WAL included) and on database replacement. */
  cacheKey(): string {
    const reader = this.reader;
    if (!reader) return "none";
    try {
      const st = fs.statSync(this.paths.sqlite, { bigint: true });
      let wal = "0";
      try {
        const w = fs.statSync(`${this.paths.sqlite}-wal`, { bigint: true });
        wal = `${w.size}:${w.mtimeNs}`;
      } catch { /* no WAL */ }
      return `${st.dev}:${st.ino}:${st.size}:${st.mtimeNs}:${wal}:${String(dataVersion(reader.db))}`;
    } catch { return `reader:${reader.id}`; }
  }
  all(sql: string, args: SQLInputValue[] = [], label = "历史 SQLite 查询", ttl = 25_000): Row[] {
    const reader = this.reader;
    if (!reader) return [];
    // ONLY fixed application SQL; user arguments must be bound, never interpolated.
    try {
      const run = () => reader.db.prepare(sql).all(...args);
      if (!ttl) return run();
      const version = this.snapshotVersion ?? this.cacheKey();
      return cached(`sqlite:${reader.id}:${version}\0${sql}\0${JSON.stringify(args)}`,run,ttl);
    } catch { this.gap(`${label}不可用`); return []; }
  }
  days() {
    return this.all(`SELECT day FROM calendar_day WHERE calendar_code='SSE' AND session IN ('full','half')
      AND day <= (SELECT max(trade_date) FROM index_daily WHERE index_id='000001.SH') ORDER BY day`, [], "交易日历").map(r => String(r.day));
  }
  meta(requested: string | null, resolved: string | null, days = this.days()): LegacyMeta {
    const latest = days.at(-1) ?? null;
    return { available: this.available, db_latest_day: latest, requested_date: requested, resolved_date: resolved,
      is_historical: Boolean(resolved && latest && resolved < latest), sync_last_ok_at: text(readSyncState(this.syncFile).state.last_ok_at), gaps: this.gaps };
  }
  session(requested: string | null) {
    const days = this.days();
    const at = requested === null ? days.length - 1 : days.filter(d => d <= requested).length - 1;
    const day = at < 0 ? null : days[at] ?? null;
    if (requested && day && day !== requested) this.gap(`所选日期没有已收盘历史数据，回退至 ${day}`);
    if (!day && this.available) this.gap("所选日期前没有可用交易日");
    return { day, days, at, nav: { min_date: days[0] ?? null, max_date: days.at(-1) ?? null, prev_date: days[at-1] ?? null, next_date: at < 0 ? null : days[at+1] ?? null } };
  }
}

export interface ProcessResult { code: number | null; stdout: string; stderr: string; timedOut: boolean }
/** Keep a bounded tail for sync output, and kill the process group so workers cannot outlive a timed-out task. */
export function runProcess(file: string, args: string[], opts: { cwd: string; env?: NodeJS.ProcessEnv; timeout: number; max?: number; signal?: AbortSignal; recordWorker?: (signedPid: number) => void }): Promise<ProcessResult> {
  return new Promise(resolve => {
    if (opts.signal?.aborted) return resolve({ code:null,stdout:"",stderr:"已取消",timedOut:false });
    const detached = process.platform !== "win32";
    // The writer must not start until its identity is durable. If the parent dies
    // before committing the lease update, the pipe closes without permission to run.
    const gated = opts.recordWorker !== undefined;
    const command = gated && detached ? "/bin/sh" : file;
    const argv = !gated ? args : detached
      ? ["-c", 'IFS= read -r ready && [ "$ready" = go ] && exec "$@"', "sync", file, ...args]
      : ["-c", `import sys,runpy
if sys.stdin.readline() != 'go\\n': sys.exit(1)
mode, target, *args = sys.argv[1:]
sys.argv = [target if mode == '-m' else '-c', *args]
if mode == '-m': runpy.run_module(target, run_name='__main__', alter_sys=True)
else: exec(compile(target, '<string>', 'exec'), {'__name__':'__main__'})`, ...args];
    const child = spawn(command,argv,{ cwd:opts.cwd,env:{ ...(opts.env ?? process.env), PYTHONDONTWRITEBYTECODE:"1" },detached,stdio:[gated ? "pipe" : "ignore","pipe","pipe"],windowsHide:true });
    let stdout="", stderr="", timedOut=false, launchFailed=false;
    const max = opts.max ?? 8192;
    child.stdout?.setEncoding("utf8").on("data", (s: string) => { stdout = (stdout+s).slice(-max); });
    child.stderr?.setEncoding("utf8").on("data", (s: string) => { stderr = (stderr+s).slice(-max); });
    const stop = () => { try { if (detached && child.pid) process.kill(-child.pid,"SIGKILL"); else child.kill("SIGKILL"); } catch { /* already exited */ } };
    const timer = setTimeout(() => { timedOut=true; stop(); },opts.timeout);
    opts.signal?.addEventListener("abort",stop,{once:true});
    if (opts.signal?.aborted) stop();
    child.on("error", e => { launchFailed=true; stderr = e.message; });
    const stdin=child.stdin;
    if (gated && stdin) {
      stdin.on("error",e => { launchFailed=true; stderr += e.message; });
      child.once("spawn",() => {
        try {
          opts.recordWorker!(detached ? -child.pid! : child.pid!);
          if (!opts.signal?.aborted && !timedOut) stdin.end("go\n");
          else stdin.end();
        } catch (e) { launchFailed=true; stderr=String(e); stdin.end(); stop(); }
      });
    }
    child.on("close", code => { clearTimeout(timer); opts.signal?.removeEventListener("abort",stop); resolve({ code:launchFailed ? null : code,stdout,stderr,timedOut }); });
  });
}

const pitCode = `
import json,sys,duckdb
with duckdb.connect(sys.argv[1],read_only=True,config={'threads':2}) as db:
    mode, a, b, c = sys.argv[2:6]
    if mode == 'structure':
        rows = db.execute("""WITH eligible AS (
          SELECT b.security_id,b.trade_date,exchange,amount,tradestatus,
            CASE WHEN tradestatus=1 AND volume>0 AND trade_date>list_date AND isfinite(pctChg) THEN pctChg END ret
          FROM bars b JOIN security_master USING(security_id)
          WHERE trade_date BETWEEN ? AND ? AND adjustflag='3'
          AND (list_date IS NULL OR trade_date>=list_date) AND (delist_date IS NULL OR trade_date<=delist_date)
          AND NOT (symbol='302132' AND trade_date BETWEEN DATE '2025-01-01' AND DATE '2025-02-16')
          AND NOT (symbol='300114' AND trade_date>=DATE '2025-02-17')
          AND ((exchange='SSE' AND symbol LIKE '6%') OR (exchange='SZSE' AND left(symbol,1) IN ('0','3')))
        ), dates AS (
          SELECT s.trade_date, i.snap_date FROM (SELECT DISTINCT trade_date FROM eligible) s
          ASOF LEFT JOIN (SELECT DISTINCT snap_date FROM industry) i ON s.trade_date>=i.snap_date
        )
        SELECT 'breadth',CAST(trade_date AS VARCHAR),coalesce(exchange,'HS_ALL'),count(*),median(ret),
          count_if(ret>3),count_if(ret< -3),count_if(ret>0),count_if(ret<0),count_if(ret=0),sum(amount) FILTER (WHERE tradestatus=1)
          FROM eligible GROUP BY GROUPING SETS ((trade_date,exchange),(trade_date))
        UNION ALL
        SELECT 'industry',CAST(b.trade_date AS VARCHAR),coalesce(i.industry,''),count(*),avg(ret),sum(amount),NULL,NULL,NULL,NULL,NULL
          FROM eligible b JOIN dates d USING(trade_date) LEFT JOIN industry i ON i.security_id=b.security_id AND i.snap_date=d.snap_date
          WHERE ret IS NOT NULL GROUP BY 2,3""", [a,b]).fetchall()
    else:
        rows = db.execute("""SELECT cast(trade_date AS VARCHAR),open,high,low,close,preclose
          FROM index_daily WHERE baostock_code=? AND trade_date BETWEEN ? AND ? ORDER BY trade_date""", [a,b,c]).fetchall()
print(json.dumps(rows, allow_nan=False))
`;
async function pitLastDay(d: LegacyData, mode: "structure" | "index"): Promise<string | null> {
  const table = mode === "structure" ? "bars" : "index_daily";
  const key = `pit:last:${d.paths.duckdb}:${table}`;
  try {
    return await cachedRead(key, async () => {
      const r = await runProcess(d.paths.python, ["-c",
        `import duckdb,sys\nwith duckdb.connect(sys.argv[1],read_only=True) as db:\n print(db.execute("select max(trade_date) from ${table}").fetchone()[0])`,
        d.paths.duckdb], { cwd: d.paths.root, timeout: 4000, max: 200 });
      const value = r.code === 0 ? r.stdout.trim() : "";
      return validDay(value) ? value : null;
    });
  } catch { return null; }
}
export async function pitRows(d: LegacyData, mode: "structure" | "index", a: string, b = "", c = "", signal?:AbortSignal): Promise<unknown[][]> {
  if (!d.pythonExists || !accessible(d.paths.duckdb)) { d.gap("本地 PIT DuckDB 或 Python 不可用"); return []; }
  const last = await pitLastDay(d, mode);
  if (last && b && b > last) {
    d.gap(`本地 PIT ${mode === "structure" ? "结构库" : "指数日线"}仅覆盖至 ${last}，未覆盖所选日`);
    return [];
  }
  const key = `pit:${d.paths.duckdb}:${mode}:${a}:${b}:${c}`;
  const pending = cachedRead(key, async () => {
    const r = await runProcess(d.paths.python,["-c",pitCode,d.paths.duckdb,mode,a,b,c],{ cwd:d.paths.root,timeout:6000,max:3_000_000,signal });
    if (r.code !== 0) return null;
    try { const v: unknown = JSON.parse(r.stdout); return Array.isArray(v) ? v as unknown[][] : null; } catch { return null; }
  },signal);
  try { const r = await pending; if (r === null) d.gap(mode === "index" ? "本地 PIT 指数日线查询失败或超时" : "本地 PIT DuckDB 查询失败或超时"); return r ?? []; }
  catch { signal?.throwIfAborted(); d.gap("本地 PIT DuckDB 查询不可用"); return []; }
}

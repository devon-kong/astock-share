import fs from "node:fs";
import path from "node:path";
import { randomUUID } from "node:crypto";
import { DatabaseSync } from "node:sqlite";

// Realpath resolves both a symlinked archive root and a symlink to the DB itself.
// There is no writer if the database doesn't exist, so don't create anything in that case.
export function syncStore(sqlite: string): string | null {
  let target: string;
  try { target = fs.realpathSync.native(sqlite); } catch { return null; }
  return path.join(path.dirname(target), ".vra-sync", `${path.basename(target)}.state.sqlite`);
}

export function processAlive(pid: number | null): boolean {
  if (!pid) return false;
  try { process.kill(pid, 0); return true; }
  catch (e) { return (e as NodeJS.ErrnoException).code !== "ESRCH"; }
}

function checkStore(file: string, create = false) {
  const dir = path.dirname(file);
  if (create) fs.mkdirSync(dir,{ recursive:true,mode:0o700 });
  if (!fs.lstatSync(dir).isDirectory()) throw new Error("同步状态目录不安全");
  const stat = fs.lstatSync(file,{throwIfNoEntry:false});
  if (stat && (!stat.isFile() || stat.nlink !== 1)) throw new Error("同步状态文件不安全");
  if (create && !stat) {
    try { fs.closeSync(fs.openSync(file,"wx",0o600)); }
    catch (e) { if ((e as NodeJS.ErrnoException).code !== "EEXIST") throw e; }
    return checkStore(file);
  }
}

type LeaseRow = { token: string | null; owner: number | null; worker: number | null; status: string };
const readRow = (db: DatabaseSync) => db.prepare("SELECT token,owner,worker,status FROM sync_lease WHERE id=1").get() as LeaseRow | undefined;
const held = (row?: LeaseRow) => Boolean(row && (processAlive(row.owner) || processAlive(row.worker)));

export function readSyncState(file: string | null): { busy: boolean; state: Record<string, unknown> } {
  if (!file || !fs.existsSync(file)) return { busy:false,state:{} };
  try {
    checkStore(file);
    const db = new DatabaseSync(file,{ readOnly:true });
    try {
      db.exec("PRAGMA busy_timeout=300");
      const row = readRow(db);
      return { busy:held(row),state:row ? JSON.parse(row.status) as Record<string, unknown> : {} };
    } finally { db.close(); }
  } catch { return { busy:false,state:{} }; } // Actual acquisition always checks under the write transaction.
}

export function claimSync(file: string, initial: (previous: Record<string, unknown>) => unknown) {
  checkStore(file,true);
  const db = new DatabaseSync(file);
  const token = randomUUID();
  try {
    db.exec(`PRAGMA busy_timeout=1000;
      BEGIN IMMEDIATE;
      CREATE TABLE IF NOT EXISTS sync_lease (id INTEGER PRIMARY KEY, token TEXT, owner INTEGER, worker INTEGER, status TEXT NOT NULL)`);
    const row = readRow(db);
    if (held(row)) { db.exec("ROLLBACK"); return null; }
    const status = initial(row ? JSON.parse(row.status) as Record<string, unknown> : {});
    db.prepare("INSERT OR REPLACE INTO sync_lease VALUES (1,?,?,NULL,?)").run(token,process.pid,JSON.stringify(status));
    db.exec("COMMIT");
  } finally { db.close(); } // Also rolls back a failed acquisition; no orphaned reap guard.

  // The owner PID prevents reclaim during the batch. The signed worker PID (negative
  // for a POSIX process group) prevents reclaim even when only descendants survive.
  let worker: number | null = null;
  const update = (sql: string, ...args: (string | number | null)[]) => {
    checkStore(file);
    const db = new DatabaseSync(file);
    try {
      db.exec("PRAGMA busy_timeout=1000");
      if (db.prepare(sql).run(...args,token).changes !== 1) throw new Error("同步锁已失效");
    }
    finally { db.close(); }
  };
  return {
    recordWorker(pid: number) {
      if (processAlive(worker)) throw new Error("上一个同步子进程组仍在运行");
      update("UPDATE sync_lease SET worker=? WHERE token=?",pid);
      worker=pid;
    },
    workerAlive: () => processAlive(worker),
    write(status: unknown) { update("UPDATE sync_lease SET status=? WHERE token=?",JSON.stringify(status)); },
    finish(status: unknown) {
      // Keep the worker identity if it hasn't drained. The next acquisition can
      // reap it only once the whole group exits, in the same transaction as claim.
      update("UPDATE sync_lease SET status=?,token=NULL,owner=NULL,worker=? WHERE token=?",JSON.stringify(status),processAlive(worker) ? worker : null);
    },
  };
}

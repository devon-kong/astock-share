import fs from "node:fs";
import path from "node:path";
import { createHash } from "node:crypto";
import { DatabaseSync } from "node:sqlite";
import { inflateSync } from "node:zlib";

/** Open old logical evidence paths without exposing the physical object catalog. */
export function readMarketArchive(root: string, relative: string, digest: string, maximum: number): Buffer | null {
  const key = relative.replaceAll("\\", "/");
  if (!key.startsWith("data/raw/") || key.split("/").some(p => !p || p === "." || p === ".." || p.includes(":"))) return null;
  const data = fs.realpathSync(path.join(root,"data")) + path.sep;
  const filename = path.join(root,key);
  let body: Buffer;
  if (fs.existsSync(filename)) {
    const file = fs.realpathSync(filename);
    const raw = fs.realpathSync(path.join(root,"data/raw")) + path.sep;
    if (!raw.startsWith(data) || !file.startsWith(raw) || fs.statSync(file).size > maximum) return null;
    body = fs.readFileSync(file);
  } else {
    if (!/^data\/raw\/[A-Za-z0-9_.-]+\/[0-9a-f]{64}\.raw$/.test(key) || !key.endsWith(`/${digest}.raw`)) return null;
    const catalog = fs.realpathSync(path.join(root,"data/raw-objects.sqlite3"));
    if (!catalog.startsWith(data)) return null;
    const db = new DatabaseSync(catalog,{readOnly:true});
    try {
      if (db.prepare("PRAGMA user_version").get()?.user_version !== 1) return null;
      const row = db.prepare(`SELECT b.sha,b.size,b.codec,b.bytes FROM entry e JOIN body b USING(sha)
        WHERE e.path=? AND b.size BETWEEN 0 AND ?`).get(key,maximum);
      if (!row || row.sha !== digest || !(row.bytes instanceof Uint8Array)) return null;
      if (row.codec === 0) body = Buffer.from(row.bytes);
      else if (row.codec === 1) body = inflateSync(row.bytes,{maxOutputLength:maximum});
      else return null;
      if (body.length !== row.size) return null;
    } finally { db.close(); }
  }
  return createHash("sha256").update(body).digest("hex") === digest ? body : null;
}

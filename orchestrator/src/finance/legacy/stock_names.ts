import fs from "node:fs";
import path from "node:path";
import { createHash } from "node:crypto";
import { gunzipSync } from "node:zlib";
import { cached, obj, readJson, text, validDay } from "./db.ts";

function archive(root: string, ref: unknown) {
  const { path: relative, digest } = obj(ref);
  if (typeof relative !== "string" || typeof digest !== "string") return null;
  const base = fs.realpathSync(path.join(root,"data/raw")) + path.sep;
  const file = fs.realpathSync(path.resolve(root,relative));
  if (!file.startsWith(base) || fs.statSync(file).size > 10_000_000) return null;
  const raw=fs.readFileSync(file);
  return createHash("sha256").update(raw).digest("hex") === digest ? raw : null;
}

/** Same dated name sources as the old industry view; never look up a future roster or go online. */
export function stockNames(root: string, day: string) {
  return cached(`stock-names:${root}:${day}`,() => {
    const names=new Map<string,string>();
    const add=(symbol: unknown, value: unknown) => {
      const name=text(value)?.trim();
      if (typeof symbol === "string" && /^(sh|sz|bj)\d{6}$/.test(symbol) && name) names.set(symbol,name);
    };
    for (const [dir,ext] of [["daily-structure-industry",".ref"],["BSE-industry",".json"]] as const) try {
      const folder=path.join(root,"data/raw",dir);
      const file=fs.readdirSync(folder).filter(f=>f.endsWith(ext) && validDay(f.slice(0,-ext.length)) && f.slice(0,-ext.length)<=day).sort().at(-1);
      if (!file) continue;
      const refs=readJson(path.join(folder,file));
      if (ext === ".ref") {
        const raw=archive(root,refs);
        if (!raw) continue;
        const rows=obj(JSON.parse(gunzipSync(raw,{maxOutputLength:20_000_000}).toString("utf8"))).rows;
        if (Array.isArray(rows)) for (const row of rows) if (Array.isArray(row)) add(String(row[1]).replace(".",""),row[2]);
      } else if (Array.isArray(refs)) {
        for (const ref of refs) {
          const raw=archive(root,ref)?.toString("utf8");
          if (!raw) continue;
          const rows=obj(JSON.parse(raw.slice(raw.indexOf("["),raw.lastIndexOf("]")+1))[0]).content;
          if (Array.isArray(rows)) for (const row of rows) add(`bj${obj(row).xxzqdm}`,obj(row).xxzqjc);
        }
      }
    } catch { /* Missing or unusable roster: callers keep the code and null name. */ }
    return names;
  });
}

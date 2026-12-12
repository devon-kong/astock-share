import fs from "node:fs";
import path from "node:path";
import { readMarketArchive } from "./archive.ts";
import { gunzipSync } from "node:zlib";
import { cached, obj, readJson, text, validDay } from "./db.ts";

function archive(root: string, ref: unknown) {
  const { path: relative, digest } = obj(ref);
  if (typeof relative !== "string" || typeof digest !== "string") return null;
  if (!relative.replaceAll("\\", "/").startsWith("data/raw/")) return null;
  return readMarketArchive(root,relative,digest,10_000_000);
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
    // The date is inside each exchange workbook row. A current security master can contain later renames.
    if (validDay(day)) try {
      const dated = obj(readJson(path.join(root,"data/raw/dated-names",day+".json")));
      const source = obj(dated.source);
      if (dated.day === day && source.provider === "SZSE-security-daily" && archive(root,source)) {
        for (const [code,value] of Object.entries(obj(dated.names))) add("sz"+code,value);
      }
    } catch { /* retain independently verified historical names */ }
    return names;
  });
}

import fs from "node:fs";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { readMarketArchive } from "./archive.ts";
import { gunzipSync } from "node:zlib";
import { cached, obj, readJson, text, validDay, type LegacyData } from "./db.ts";

function archive(root: string, ref: unknown) {
  const { path: relative, digest } = obj(ref);
  if (typeof relative !== "string" || typeof digest !== "string") return null;
  if (!relative.replaceAll("\\", "/").startsWith("data/raw/")) return null;
  return readMarketArchive(root,relative,digest,10_000_000);
}

function readSpanNames(root: string, day: string, d?: LegacyData): Map<string, string> {
  const spans = new Map<string, string>();
  if (!validDay(day)) return spans;
  try {
    if (d) {
      const has = d.all("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='security_name_span'").length > 0;
      if (!has) return spans;
      const rows = d.all(
        "SELECT symbol, security_name FROM security_name_span WHERE valid_from<=? AND (valid_to IS NULL OR valid_to>=?) ORDER BY valid_from ASC",
        [day, day],
        "证券简称区间表",
      );
      for (const r of rows) {
        const sym = text(r.symbol), name = text(r.security_name)?.trim();
        if (sym && /^(sh|sz|bj)\d{6}$/.test(sym) && name) spans.set(sym, name);
      }
      return spans;
    }
    const dbPath = path.join(root, "data/market.sqlite");
    if (!fs.existsSync(dbPath)) return spans;
    const conn = new DatabaseSync(dbPath, { readOnly: true });
    try {
      const has = conn.prepare("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='security_name_span'").get();
      if (!has) return spans;
      const rows = conn.prepare(
        "SELECT symbol, security_name FROM security_name_span WHERE valid_from<=? AND (valid_to IS NULL OR valid_to>=?) ORDER BY valid_from ASC"
      ).all(day, day) as Record<string, unknown>[];
      for (const r of rows) {
        const sym = text(r.symbol), name = text(r.security_name)?.trim();
        if (sym && /^(sh|sz|bj)\d{6}$/.test(sym) && name) spans.set(sym, name);
      }
    } finally {
      conn.close();
    }
  } catch { /* fallback to dated-names JSON and ref archives */ }
  return spans;
}

/** Same dated name sources as the old industry view; prefers security_name_span in SQLite, never goes online. */
export function stockNames(root: string, day: string, d?: LegacyData) {
  const cacheSuffix = d ? `:${d.cacheKey()}` : "";
  return cached(`stock-names:${root}:${day}${cacheSuffix}`,() => {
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
    // Prefer compact SQLite security_name_span when available; fall back to dated-names/*.json.
    const spans = readSpanNames(root, day, d);
    if (spans.size > 0) {
      for (const [sym, val] of spans) names.set(sym, val);
    } else if (validDay(day)) try {
      const dated = obj(readJson(path.join(root,"data/raw/dated-names",day+".json")));
      const source = obj(dated.source);
      if (dated.day === day && source.provider === "SZSE-security-daily" && archive(root,source)) {
        for (const [code,value] of Object.entries(obj(dated.names))) add("sz"+code,value);
      }
    } catch { /* retain independently verified historical names */ }
    return names;
  });
}

import { deflateSync, inflateSync } from "node:zlib";

export const ZLIB_MAGIC = Buffer.from([0x5a, 0x4c, 0x49, 0x42, 0x01]);

export const MARKET_SCOPE_TO_ID: Record<string, number> = {
  ALL_A: 0,
  SSE: 1,
  SSE_A: 1,
  SZSE: 2,
  SZSE_A: 2,
  BSE: 3,
  BSE_TOTAL: 3,
};

export interface TopFlowEntry {
  symbol: string;
  large_net: number | null;
  return_pct: number | null;
  amount: number | null;
}

function toBuffer(raw: unknown): Buffer | null {
  if (Buffer.isBuffer(raw)) return raw;
  if (raw instanceof Uint8Array) return Buffer.from(raw.buffer, raw.byteOffset, raw.byteLength);
  if (raw instanceof ArrayBuffer) return Buffer.from(raw);
  return null;
}

export function decodePayloadText(raw: unknown): string | null {
  if (raw === null || raw === undefined) return null;
  if (typeof raw === "string") return raw;
  const buf = toBuffer(raw);
  if (buf) {
    if (buf.length >= ZLIB_MAGIC.length && buf.subarray(0, ZLIB_MAGIC.length).equals(ZLIB_MAGIC)) {
      return inflateSync(buf.subarray(ZLIB_MAGIC.length)).toString("utf8");
    }
    return buf.toString("utf8");
  }
  return String(raw);
}

export function decodePayloadJson<T = unknown>(raw: unknown): T | null {
  try {
    const text = decodePayloadText(raw);
    if (!text) return null;
    return JSON.parse(text) as T;
  } catch {
    return null;
  }
}

export function encodePayload(value: unknown, threshold = 256): string | Buffer {
  const text = typeof value === "string" ? value : JSON.stringify(value);
  const raw = Buffer.from(text, "utf8");
  if (raw.length >= threshold) {
    const comp = deflateSync(raw, { level: 6 });
    if (ZLIB_MAGIC.length + comp.length < raw.length) {
      return Buffer.concat([ZLIB_MAGIC, comp]);
    }
  }
  return text;
}

function toNullableNum(v: unknown): number | null {
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

function unpackFlowEntry(item: unknown): TopFlowEntry | null {
  if (Array.isArray(item) && item.length >= 4) {
    return {
      symbol: String(item[0] ?? ""),
      large_net: toNullableNum(item[1]),
      return_pct: toNullableNum(item[2]),
      amount: toNullableNum(item[3]),
    };
  }
  if (item && typeof item === "object") {
    const r = item as Record<string, unknown>;
    return {
      symbol: String(r.symbol ?? ""),
      large_net: toNullableNum(r.large_net),
      return_pct: toNullableNum(r.return_pct),
      amount: toNullableNum(r.amount),
    };
  }
  return null;
}

export function decodeTopFlows(raw: unknown): { top_buy: TopFlowEntry[]; top_sell: TopFlowEntry[] } {
  if (raw === null || raw === undefined) return { top_buy: [], top_sell: [] };
  const parsed = decodePayloadJson<unknown>(raw);
  if (!Array.isArray(parsed) || parsed.length < 2) return { top_buy: [], top_sell: [] };
  const rawBuy = Array.isArray(parsed[0]) ? parsed[0] : [];
  const rawSell = Array.isArray(parsed[1]) ? parsed[1] : [];
  return {
    top_buy: rawBuy.map(unpackFlowEntry).filter((x): x is TopFlowEntry => x !== null),
    top_sell: rawSell.map(unpackFlowEntry).filter((x): x is TopFlowEntry => x !== null),
  };
}

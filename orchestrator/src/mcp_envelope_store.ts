import fs from "node:fs";
import path from "node:path";
import { createHash } from "node:crypto";
import { gunzipSync, gzipSync } from "node:zlib";
import { atomicWrite, readJson } from "./fsutil.ts";

const LIMIT = 64 * 1024 * 1024; // same uncompressed limit as fetch stdout
const FORMAT = "mcp-envelope-v1";
// Keep actual source dates, evidence values, errors, and all unrecognized fields in
// the content. Only these transport/capture slots are separated, never discarded.
const CAPTURE = new Set(["fetched_at", "raw_ref", "raw_files"]);
type Envelope = Record<string, unknown>;
export interface McpEnvelopeRef {
  format: typeof FORMAT;
  sha256: string;
  capture: unknown[] | string; // for large lists: gzip(JSON array) as base64
}
const sha = (body: Buffer) => createHash("sha256").update(body).digest("hex");
const record = (x: unknown): x is Envelope => !!x && typeof x === "object" && !Array.isArray(x);
export const isMcpEnvelopeRef = (x: unknown): x is McpEnvelopeRef => record(x) && x.format === FORMAT;

function regular(file: string): boolean {
  try {
    if (!fs.lstatSync(file).isFile()) throw new Error("Invalid MCP envelope file");
    return true;
  } catch (e) {
    if ((e as NodeJS.ErrnoException).code === "ENOENT") return false;
    throw e;
  }
}

function directory(dir: string): void {
  if (!fs.lstatSync(dir).isDirectory()) throw new Error("Invalid MCP envelope directory");
}

function objectPath(sessionRoot: string, digest: string, create = false): string {
  if (!/^[a-f0-9]{64}$/.test(digest)) throw new Error("Invalid MCP envelope content key");
  directory(path.dirname(sessionRoot));
  directory(sessionRoot);
  const pool = path.join(sessionRoot,".envelopes-v1");
  if (create) fs.mkdirSync(pool, { recursive: true, mode: 0o700 });
  directory(pool);
  return path.join(pool, `${digest}.json.gz`);
}

function readObject(file: string): Buffer {
  if (!regular(file) || fs.statSync(file).size > LIMIT + 64 * 1024) throw new Error("Missing or oversized MCP envelope content");
  return gunzipSync(fs.readFileSync(file), { maxOutputLength: LIMIT });
}

/** Publish immutable content before any call/cache pointer, entirely within the originating session. */
export function storeMcpEnvelope(sessionRoot: string, envelope: Envelope): McpEnvelopeRef {
  const values: unknown[] = [];
  const body = Buffer.from(JSON.stringify(envelope, (key, value: unknown) => {
    if (!CAPTURE.has(key)) return value;
    values.push(value);
    return null;
  }));
  const digest = sha(body);
  const file = objectPath(sessionRoot,digest,true);
  if (regular(file)) {
    if (!readObject(file).equals(body)) throw new Error("MCP envelope content hash mismatch");
  } else {
    // Concurrent processes can only publish identical content for the same digest.
    atomicWrite(file,gzipSync(body,{ level: 1 }));
  }
  const slots = Buffer.from(JSON.stringify(values));
  const zipped = slots.length >= 1024 ? gzipSync(slots,{ level: 1 }).toString("base64") : undefined;
  return { format:FORMAT, sha256:digest, capture:zipped && zipped.length + 2 < slots.length ? zipped : values };
}

/** Expand a compact reference or accept the previous inline envelope unchanged. */
export function replayMcpEnvelope(sessionRoot: string, envelope: unknown): Envelope {
  if (!isMcpEnvelopeRef(envelope)) {
    if (!record(envelope)) throw new Error("Invalid inline MCP envelope");
    return envelope;
  }
  const body = readObject(objectPath(sessionRoot,envelope.sha256));
  if (sha(body) !== envelope.sha256) throw new Error("MCP envelope content hash mismatch");
  const values: unknown = typeof envelope.capture === "string" && envelope.capture.length <= LIMIT * 2
    ? JSON.parse(gunzipSync(Buffer.from(envelope.capture,"base64"),{ maxOutputLength:LIMIT }).toString("utf8"))
    : envelope.capture;
  if (!Array.isArray(values)) throw new Error("Invalid MCP envelope capture metadata");
  const result: unknown = JSON.parse(body.toString("utf8"));
  if (!record(result)) throw new Error("Invalid MCP envelope content");
  let index = 0;
  const restore = (node: unknown) => {
    if (Array.isArray(node)) {
      for (const item of node) restore(item);
    } else if (record(node)) {
      for (const key of Object.keys(node)) {
        if (!CAPTURE.has(key)) { restore(node[key]); continue; }
        if (node[key] !== null || index === values.length) throw new Error("Invalid MCP envelope capture slots");
        node[key] = values[index++];
      }
    }
  };
  restore(result);
  if (index !== values.length) throw new Error("Unexpected MCP envelope capture slots");
  return result;
}

/** Offline replay of a call or latest fetch, including pre-v1 inline files. */
export function readMcpFetchFile(sessionRoot: string, relative: string): Envelope {
  if (!/^(calls|fetch)\/[A-Za-z0-9_.-]+\.json$/.test(relative)) throw new Error("Invalid MCP fetch path");
  directory(path.dirname(sessionRoot));
  directory(sessionRoot);
  const file = path.join(sessionRoot,relative);
  directory(path.dirname(file));
  if (!regular(file)) throw new Error("Missing MCP fetch file");
  const data = readJson<Envelope>(file);
  if (relative.startsWith("fetch/")) return replayMcpEnvelope(sessionRoot,data);
  return "envelope" in data ? { ...data, envelope: replayMcpEnvelope(sessionRoot,data.envelope) } : data;
}

import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test, { type TestContext } from "node:test";
import { gzipSync } from "node:zlib";
import { readMcpFetchFile, replayMcpEnvelope, storeMcpEnvelope } from "../src/mcp_envelope_store.ts";

function setup(t: TestContext) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(),"vra-env-"));
  const session = path.join(root,"one");
  fs.mkdirSync(session);
  t.after(() => fs.rmSync(root,{ recursive:true,force:true }));
  return {root,session};
}

test("MCP content separates exact capture slots without changing other envelope fields", t => {
  const {root,session} = setup(t);
  const make = (n: number) => JSON.parse(`{"fetched_at":"f${n}","__proto__":{"raw_ref":"raw/x${n}"},"extra":{"raw_files":["raw/x${n}"]},"evidence":[${Array.from({length: 400}, (_,i) =>
    JSON.stringify({ id: i, value: "stable".repeat(60), raw_ref: i % 2 ? `raw/x${n}` : null, fetched_at: { nested: [{raw_ref: `raw/body${n}`}] } })
  ).join(",")}],"value":null}`);
  const a = make(1), b = make(2);
  const refA = storeMcpEnvelope(session,a), refB = storeMcpEnvelope(session,b);
  const file = path.join(session,".envelopes-v1",`${refA.sha256}.json.gz`);
  const ino = fs.statSync(file).ino;
  assert.equal(refA.sha256,refB.sha256);
  assert.equal(typeof refA.capture,"string");
  assert.equal(JSON.stringify(replayMcpEnvelope(session,refA)),JSON.stringify(a));
  assert.equal(JSON.stringify(replayMcpEnvelope(session,refB)),JSON.stringify(b));
  assert.equal(fs.statSync(file).ino,ino);
  assert.equal(fs.readdirSync(path.dirname(file)).length,1);
  assert.notEqual(storeMcpEnvelope(session,{...b,value:[]}).sha256,refA.sha256);
  const other = path.join(root,"two");
  fs.mkdirSync(other);
  assert.throws(() => replayMcpEnvelope(other,refA));
  assert.throws(() => replayMcpEnvelope(session,{...refA,sha256:"../anything"}),/content key/);
  assert.throws(() => replayMcpEnvelope(session,{...refA,capture:[]}),/capture slots/);
  fs.writeFileSync(file,gzipSync("{}"));
  assert.throws(() => replayMcpEnvelope(session,refA),/hash mismatch/);
});

test("MCP offline replay keeps old inline call and fetch files usable", t => {
  const {session} = setup(t);
  const envelope = { status:"ok", evidence:[{ raw_ref:"raw/original.json" }] };
  for (const [relative,value] of [["calls/old.json",{envelope}],["fetch/old.json",envelope]] as const) {
    fs.mkdirSync(path.dirname(path.join(session,relative)));
    fs.writeFileSync(path.join(session,relative),JSON.stringify(value));
    assert.deepEqual(readMcpFetchFile(session,relative),value);
  }
  assert.throws(() => readMcpFetchFile(session,"calls/../fetch/old.json"),/Invalid/);
});

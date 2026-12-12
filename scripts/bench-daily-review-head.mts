// Read-only benchmark: same isolated database, exact committed HEAD source and
// working-tree candidate, same executable. No checkout, migration or network.
// node scripts/bench-daily-review-head.mts <isolated-market-root> [rounds=21] [hot-repeats=3] [before-root]
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import {pathToFileURL} from "node:url";
import {execFileSync} from "node:child_process";
import {performance} from "node:perf_hooks";
import {createHash} from "node:crypto";

const gitRoot=path.resolve(import.meta.dirname,"..");
const [mode,...args]=process.argv.slice(2);
if(mode==="--sample") {
  const [root, market, dataRoot, python, date, repeats]=args as [string,string,string,string,string,string];
  process.env.VRA_MARKET_ROOT=market;
  process.env.VRA_DATA_ROOT=dataRoot;
  const {dailyReview}=await import(pathToFileURL(path.join(root,"orchestrator/src/finance/legacy/review.ts")).href);
  const {closeIdleLegacyReaders}=await import(pathToFileURL(path.join(root,"orchestrator/src/finance/legacy/db.ts")).href);
  const ctx={repoRoot:root,dataRoot,python,node:process.execPath};
  const samples:number[]=[]; let output="";
  for(let i=0;i<=Number(repeats);i++) {
    const t=performance.now();
    const result=await dailyReview(ctx,{date,market:"ALL"});
    const json=JSON.stringify(result);
    samples.push(performance.now()-t);
    if(i===0) output=json; else assert.equal(json,output,"same snapshot response changed between cold/hot");
  }
  closeIdleLegacyReaders();
  console.log(JSON.stringify({cold:samples[0],hot:samples.slice(1),bytes:Buffer.byteLength(output),sha256:createHash("sha256").update(output).digest("hex")}));
} else {
  assert(mode,"Pass an explicit isolated market root");
  const market=fs.realpathSync(mode), rounds=Number(args[0]??21), hot=Number(args[1]??3);
  assert(Number.isInteger(rounds)&&rounds>=2&&Number.isInteger(hot)&&hot>=1);
  assert(fs.existsSync(path.join(market,"data/market.sqlite")));
  assert(market!==path.join(gitRoot,".local/market"),"Do not benchmark the production root");
  const python=fs.realpathSync(process.env.VRA_PYTHON??path.join(gitRoot,"runtime/python/bin/python3"));
  const temp=fs.mkdtempSync(path.join(os.tmpdir(),"vra-review-head-"));
  const head=execFileSync("git",["rev-parse","HEAD"],{cwd:gitRoot,encoding:"utf8"}).trim();
  const baseline=path.join(temp,"head");fs.mkdirSync(baseline);
  const before=args[2]?fs.realpathSync(args[2]):null;
  const versions=before?["head","before","candidate"]:["head","candidate"];
  const dates=["2026-11-27","2026-12-08","2026-12-09"];
  const raw:{version:string;date:string;round:number;cold:number;hot:number[];bytes:number;sha256:string}[]=[];
  try {
    execFileSync("tar",["-xf","-","-C",baseline],{input:execFileSync("git",["archive",head],{cwd:gitRoot,maxBuffer:100*1024*1024}),maxBuffer:100*1024*1024});
    fs.symlinkSync(path.join(gitRoot,"orchestrator/node_modules"),path.join(baseline,"orchestrator/node_modules"),"dir");
    for(let round=0;round<rounds;round++) for(let k=0;k<dates.length;k++) {
      const date=dates[(round+k)%dates.length]!;
      const order=versions.map((_,i)=>versions[(round+i)%versions.length]!);
      for(const version of order) {
        const root=version==="head"?baseline:version==="before"?before!:gitRoot;
        const userRoot=path.join(temp,`user-${round}-${date}-${version}`);fs.mkdirSync(userRoot);
        const sample=JSON.parse(execFileSync(process.execPath,[import.meta.filename,"--sample",root,market,userRoot,python,date,String(hot)],{
          cwd:root,env:{...process.env,VRA_SCHEDULER:"off",VRA_UPDATE_CHECK:"0"},encoding:"utf8",maxBuffer:1024*1024,
        }));
        raw.push({version,date,round,...sample});
      }
    }
    const stats=(values:number[])=>{const a=[...values].sort((x,y)=>x-y);return {n:a.length,p50_ms:a[Math.ceil(a.length*.5)-1],p95_ms:a[Math.ceil(a.length*.95)-1],min_ms:a[0],max_ms:a.at(-1)};};
    const summary=Object.fromEntries(dates.map(date=>[date,Object.fromEntries(versions.map(version=>{
      const rows=raw.filter(x=>x.date===date&&x.version===version);
      return [version,{cold:stats(rows.map(x=>x.cold)),hot:stats(rows.flatMap(x=>x.hot)),bytes:[...new Set(rows.map(x=>x.bytes))],response_sha256:[...new Set(rows.map(x=>x.sha256))]}];
    }))]));
    if(before) for(const date of dates) assert.deepEqual(summary[date].candidate.response_sha256,summary[date].before.response_sha256,`candidate changed effective output for ${date}`);
    console.log(JSON.stringify({head,market,node:process.version,node_path:process.execPath,python,rounds,hot_repeats:hot,before_root:before,definition:"fresh Node process per version/date/round; imports excluded; dailyReview + JSON.stringify timed; immediate same-process hot requests; shared OS page cache not flushed; rotate version order and dates",summary,samples:raw},null,2));
  } finally {fs.rmSync(temp,{recursive:true,force:true});}
}

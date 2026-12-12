// Use isolated market roots and an empty, disposable user root. No live requests.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { performance } from 'node:perf_hooks';
import { briefFacts } from '../orchestrator/src/finance/local_brief.ts';
import { invalidateLegacyCache,legacyPaths } from '../orchestrator/src/finance/legacy/db.ts';
import { moneyFlow } from '../orchestrator/src/finance/legacy/money_flow.ts';
import { dailyReview } from '../orchestrator/src/finance/legacy/review.ts';
import { shortlineWatchAct } from '../orchestrator/src/finance/shortline/watch.ts';

const roots=process.argv.slice(2).map(p=>fs.realpathSync(p));
assert(roots.length>=2,'Pass baseline and candidate market roots');
const sandbox=fs.mkdtempSync(path.join(os.tmpdir(),'market-view-bench-'));
const repoRoot=path.resolve(import.meta.dirname,'..');
const ctx={repoRoot,dataRoot:sandbox,python:process.env.PYTHON ?? 'python3',node:process.execPath};
const date='2026-12-09', now=new Date('2026-12-10T01:00:00Z'), signal=new AbortController().signal;
const workloads={
  'money flow':()=>moneyFlow(ctx,{date}),
  'daily review':()=>dailyReview(ctx,{date}),
  'morning facts':()=>briefFacts(ctx,'pre',date,now),
  'evening facts':()=>briefFacts(ctx,'post',date,now),
  'watch (offline)':()=>shortlineWatchAct(ctx,{action:'poll'},signal,{
    clock:()=>now, fetch:async()=>{throw new Error('offline fixture');},
  }),
};
try {
  for (const [name,query] of Object.entries(workloads)) {
    let expected: unknown;
    for(const warm of [false,true]) {
      const times=roots.map(()=>[] as number[]);
      for(let k=0;k<21;k++) for(let i=0;i<roots.length;i++) {
        const j=(i+k)%roots.length;
        process.env.VRA_MARKET_ROOT=roots[j];
        assert(fs.existsSync(legacyPaths(repoRoot,ctx).sqlite));
        // Watch has a separate per-user poll cache; use a new empty user root per pair.
        ctx.dataRoot=path.join(sandbox,`${j}-${k}-${warm}`);
        fs.mkdirSync(ctx.dataRoot,{recursive:true});
        invalidateLegacyCache();
        if(warm) await query();
        const t=performance.now();
        const result=await query();
        times[j].push(performance.now()-t);
        if(expected===undefined) expected=result;
        else assert.deepEqual(result,expected,name);
      }
      console.log(name,warm?'warm':'fresh',times.map(t=>{
        t.sort((a,b)=>a-b);
        return `${t[10].toFixed(3)}/${t[19].toFixed(3)}`;
      }).join(' '));
    }
  }
} finally {
  assert.equal(fs.realpathSync(sandbox),path.join(fs.realpathSync(os.tmpdir()),path.basename(sandbox)));
  fs.rmSync(sandbox,{recursive:true});
}

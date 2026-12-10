import { spawnSync } from 'node:child_process';
import { serviceContext } from '../orchestrator/src/service.ts';
import { legacyPaths } from '../orchestrator/src/finance/legacy/db.ts';
import { marketSyncStatus, startMarketSync } from '../orchestrator/src/finance/legacy/sync.ts';

const ctx=serviceContext(), paths=legacyPaths(ctx.repoRoot,ctx);
const [command, scope='market_close', ...extra] = process.argv.slice(2);
if (command === 'pit' && process.argv.length === 3) {
  const run=spawnSync(paths.python,['-m','stock_market.pit_snapshot'],{cwd:ctx.repoRoot,env:{...process.env,VRA_MARKET_ROOT:paths.root,PYTHONPATH:ctx.repoRoot},stdio:'inherit'});
  if(run.error) console.error(run.error.message);
  process.exit(run.status ?? 1);
}
if (!['init','refresh','status'].includes(command ?? '') || !['market_close','post_disclosure','all'].includes(scope) || extra.length) {
  console.error('market.mts init | pit | status | refresh [market_close|post_disclosure|all]'); process.exit(2);
}
if (command !== 'status') {
  const run=spawnSync(paths.python,['-m','stock_market.bootstrap'],{cwd:ctx.repoRoot,env:{...process.env,VRA_MARKET_ROOT:paths.root,PYTHONPATH:ctx.repoRoot},encoding:'utf8'});
  if(run.status!==0) { console.error(run.error?.message ?? run.stderr); process.exit(1); }
  if(command==='refresh') {
    const date=run.stdout.trim();
    const {result,completion}=startMarketSync(ctx,scope as 'all'|'market_close'|'post_disclosure',{confirmedCloseDay:date});
    if(!completion || await completion) { console.error(result.accepted ? '刷新有缺口，请查看各任务状态' : result.message); process.exitCode=1; }
  }
}
console.log(JSON.stringify(marketSyncStatus(ctx),null,2));

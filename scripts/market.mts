import { spawnSync } from 'node:child_process';
import path from 'node:path';
import { serviceContext } from '../orchestrator/src/service.ts';
import { legacyPaths } from '../orchestrator/src/finance/legacy/db.ts';
import { marketSyncStatus, startMarketSync } from '../orchestrator/src/finance/legacy/sync.ts';

const ctx=serviceContext(), paths=legacyPaths(ctx.repoRoot,ctx);
const [command, scope='market_close', ...extra] = process.argv.slice(2);
if (command === 'quality') {
  const run = spawnSync(paths.python,['-m','stock_market.review_quality','--db',paths.sqlite,'--shortline-root',ctx.dataRoot,...process.argv.slice(3)],
    {cwd:ctx.repoRoot,env:{...process.env,VRA_MARKET_ROOT:paths.root,PYTHONPATH:ctx.repoRoot},stdio:'inherit'});
  if (run.error) console.error(run.error.message);
  process.exit(run.status ?? 1);
}
if (command === 'compact' && process.argv.length === 4) {
  const run=spawnSync(paths.python,['-m','stock_market.compact',paths.sqlite,path.resolve(scope)],{cwd:ctx.repoRoot,env:{...process.env,PYTHONPATH:ctx.repoRoot},stdio:'inherit'});
  if(run.error) console.error(run.error.message);
  process.exit(run.status ?? 1);
}
if (command === 'pit' && process.argv.length === 3) {
  const run=spawnSync(paths.python,['-m','stock_market.pit_snapshot'],{cwd:ctx.repoRoot,env:{...process.env,VRA_MARKET_ROOT:paths.root,PYTHONPATH:ctx.repoRoot},stdio:'inherit'});
  if(run.error) console.error(run.error.message);
  process.exit(run.status ?? 1);
}
if (command === 'sync') {
  const boot = spawnSync(paths.python, ['-m', 'stock_market.bootstrap'], {
    cwd: ctx.repoRoot,
    env: { ...process.env, VRA_MARKET_ROOT: paths.root, PYTHONPATH: ctx.repoRoot },
    encoding: 'utf8',
  });
  if (boot.status !== 0) {
    console.error(boot.error?.message ?? boot.stderr);
    process.exit(1);
  }
  const run = spawnSync(
    paths.python,
    ['-m', 'stock_market.range_sync', '--db', paths.sqlite, ...process.argv.slice(3)],
    {
      cwd: ctx.repoRoot,
      env: { ...process.env, VRA_MARKET_ROOT: paths.root, PYTHONPATH: ctx.repoRoot },
      stdio: 'inherit',
    },
  );
  if (run.error) console.error(run.error.message);
  process.exit(run.status ?? 1);
}
if (command === 'prune') {
  const rawArgs = process.argv.slice(3);
  const hasMode = rawArgs.includes('--preview') || rawArgs.includes('--apply');
  const pruneArgs = hasMode ? rawArgs : [...rawArgs, '--preview'];
  const run = spawnSync(
    paths.python,
    ['-m', 'stock_market.storage_compact', 'prune', '--db', paths.sqlite, ...pruneArgs],
    {
      cwd: ctx.repoRoot,
      env: { ...process.env, VRA_MARKET_ROOT: paths.root, PYTHONPATH: ctx.repoRoot },
      stdio: 'inherit',
    },
  );
  if (run.error) console.error(run.error.message);
  process.exit(run.status ?? 1);
}
if (command === 'compact-storage') {
  const run = spawnSync(
    paths.python,
    ['-m', 'stock_market.storage_compact', 'tier3-migrate', '--db', paths.sqlite, ...process.argv.slice(3)],
    {
      cwd: ctx.repoRoot,
      env: { ...process.env, VRA_MARKET_ROOT: paths.root, PYTHONPATH: ctx.repoRoot },
      stdio: 'inherit',
    },
  );
  if (run.error) console.error(run.error.message);
  process.exit(run.status ?? 1);
}
if (!['init','refresh','status'].includes(command ?? '') || !['market_close','post_disclosure','all'].includes(scope) || extra.length) {
  console.error('market.mts quality --help | init | pit | status | refresh [market_close|post_disclosure|all] | sync --years <1..10> [--storage compact|full] [--channel fast|slow|all] | prune (--keep-years <1..9> | --cold-stock-only) [--preview|--apply] | compact-storage [--prune-cold] [--keep-days 5] [--vacuum] | compact <new-sqlite-file>'); process.exit(2);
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

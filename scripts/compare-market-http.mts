// Run the baseline and candidate local UIs on separate ports with identical
// local market inputs and empty users. No requests to non-loopback addresses.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
const [before, after, beforeRoot, afterRoot] = process.argv.slice(2);
assert(beforeRoot && afterRoot && beforeRoot !== afterRoot);
for (const base of [before,after]) assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
const date='2026-12-09';
const matrix = ['','?date='+date,'?date=2026-12-06','?date=2099-01-01',
  ...['SSE','SZSE','BSE'].map(m=>`?date=${date}&market=${m}`)];
const cases = [
  ...['money_flow','daily_review_legacy'].flatMap(view=>matrix.map(q=>`/view/${view}${q}`)),
  `/view/review_dashboard?date=${date}`,`/view/shortline_watch?date=${date}`,
  '/view/market_sync?coverage=0','/view/market_trends?market=ALL&interval=day',
];
function normalize(value: unknown, root: string): unknown {
  if (typeof value==='string') return value.replaceAll(root,'<MARKET_ROOT>');
  if (Array.isArray(value)) return value.map(x=>normalize(x,root));
  if (value!==null && typeof value==='object') return Object.fromEntries(Object.entries(value).map(([k,v])=>[k,normalize(v,root)]));
  return value;
}
for (const route of cases) {
  const [a,b] = await Promise.all([before,after].map(async (base,i)=>{
    const start=performance.now();
    const response=await fetch(base+'/api'+route,{signal:AbortSignal.timeout(30000)});
    const value=JSON.stringify(normalize(await response.json(),i?afterRoot:beforeRoot));
    return {status:response.status,value,ms:(performance.now()-start).toFixed(1)};
  }));
  assert.equal(a.status,b.status,route);
  assert(a.status!==401 && a.status!==404 && a.status<500,`${route}: invalid HTTP ${a.status}`);
  assert(a.value===b.value,`${route}: payload differs`);
  console.log(route,a.status,Buffer.byteLength(a.value),createHash('sha256').update(a.value).digest('hex'),a.ms,b.ms);
}

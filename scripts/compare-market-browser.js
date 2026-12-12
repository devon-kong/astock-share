// Run with ego-browser nodejs < scripts/compare-market-browser.js, after reading
// the installed browser skill. Loopback apps must run with outbound networking
// disabled and disposable market/user roots. By default this is read-only;
// to also click refresh, set VRA_BROWSER_REFRESH_ROOTS to the exact two
// disposable market roots in port order, separated by a colon.
const assert = (await import('node:assert/strict')).default;
const {createHash} = await import('node:crypto');
const task = await taskSpace('VRA phase two isolated compare');
const page = task.page('p1');
const ports = [24840,24850];
const refreshRoots = process.env.VRA_BROWSER_REFRESH_ROOTS?.split(':');
if(refreshRoots) assert(refreshRoots.length===ports.length && new Set(refreshRoots).size===ports.length &&
  refreshRoots.every(root=>/^\/(private\/)?tmp\/[\w.-]+\/[\w.-]+$/.test(root) && !root.split('/').some(p=>p==='.'||p==='..')),
  'refresh requires two distinct disposable market roots under /tmp');
const date = '2026-12-09';
const wait = (ms)=>new Promise(r=>setTimeout(r,ms));
const output=[];
async function open(port,path) {
  await page.goto(`http://127.0.0.1:${port}${path}`);
  await page.waitForSelector('a[aria-label="Vibe AStock 首页"]');
  if(await page.evaluate(()=>!!document.querySelector('button[aria-label="暂不接入，先浏览"]')))
    await page.click('button[aria-label="暂不接入，先浏览"]',{label:'Dismiss test onboarding dialog'});
}
async function clickText(text, optional=false) {
  const found = await page.evaluate((text)=>{
    const matches=[...document.querySelectorAll('button,a')].filter(el=>el.getBoundingClientRect().width>0 && (el.innerText.trim()===text||el.getAttribute('aria-label')===text));
    const el=matches.find(x=>!x.disabled);
    if(!el) return false;
    el.click(); return true;
  },text);
  if(!optional) assert(found, `Couldn't activate ${text}`);
  return found;
}
async function observe(name) {
  let previous;
  for(let k=0;k<60;k++) {
    await wait(k===0?650:400);
    const data=await page.evaluate(()=>({
      path:location.pathname+location.search,
      // The watch poll time is wall-clock metadata, not an as-of quote time.
      text:document.body.innerText.replace(/北京时间 \d\d:\d\d:\d\d(?= · 每 \d+ 秒刷新)/g,'北京时间 <poll time>'),
      links:[...document.querySelectorAll('a[href]')].filter(e=>e.getBoundingClientRect().width>0).map(e=>[e.textContent,e.getAttribute('href')]),
      controls:[...document.querySelectorAll('button,select,input,th')].filter(e=>e.getBoundingClientRect().width>0).map(e=>[e.tagName,e.innerText,e.getAttribute('aria-label'),e.getAttribute('aria-sort'),e.getAttribute('aria-pressed'),e.disabled??null,e.value??null]),
      tables:[...document.querySelectorAll('table, [role="table"]')].map(e=>e.innerText),
      charts:[...document.querySelectorAll('canvas')].map(e=>{
        let sum=2166136261;
        const pixels=e.getContext('2d')?.getImageData(0,0,e.width,e.height).data ?? [];
        for(const byte of pixels) sum=Math.imul(sum^byte,16777619);
        return [e.width,e.height,sum];
      }),
    }));
    const serial=JSON.stringify(data);
    if(serial===previous && !/正在加载资金流向数据|实时动态加载中/.test(data.text) &&
        (!/全球指数加载中/.test(data.text) || k>8)) {
      output.push([name,serial,data.tables.length,data.charts.length]); return data;
    }
    previous=serial;
  }
  throw new Error(`Did not settle: ${name}`);
}
const results=[];
for(const port of ports) {
  output.length=0;
  await open(port,`/daily-review?date=${date}`);
  await observe('daily review historical default');
  await clickText('北交所'); await observe('daily review BSE filter');
  await clickText('上一交易日'); await observe('daily review previous trade date');
  await clickText('资金流向');
  await observe('sidebar navigates to flow default');
  await open(port,`/money-flow?date=${date}`);
  const flow=await observe('flow archived full market default');
  await clickText('当日大单净额');
  const sorted=await observe('flow change ranking sort');
  assert.notDeepEqual(flow.tables,sorted.tables,'sorting must change rendered rows');
  const bottom=await page.evaluate(()=>{
    const container=document.querySelector('div.max-h-96.overflow-auto');
    container.scrollTop=container.scrollHeight;
    const row=container.querySelector('tbody tr:last-child');
    return {offset:container.scrollTop, visible:row.getBoundingClientRect().bottom<=container.getBoundingClientRect().bottom+1, row:row.innerText};
  });
  assert(bottom.offset>0 && bottom.visible,'ranking should scroll to its bottom row');
  output.push(['flow ranking bottom row',JSON.stringify(bottom),1,0]);
  await clickText('完整列'); await observe('flow full ranking columns');
  await clickText('近 60 日'); await observe('flow connect chart 60 sessions');
  const industry=await page.evaluate(()=>{
    const input=document.querySelector('input[placeholder^="搜索证监会行业"]');
    const row=input?.parentElement?.parentElement?.parentElement?.querySelector('tbody tr.cursor-pointer');
    if(!row) return null;
    const name=row.cells[0].innerText; row.click(); return name;
  });
  if(industry) await observe('flow drilldown '+industry);
  await clickText('沪市'); await observe('flow SSE filter');
  await clickText('小白读法提示：开'); await observe('flow explanations toggle');
  await clickText('上一交易日'); await observe('flow previous trade date');
  await open(port,'/money-flow?date=2026-12-06');
  await observe('flow weekend resolution');
  await open(port,'/watch');
  await observe('watch settled offline');
  await clickText('竞价与盘中路径'); await observe('watch intraday tab offline');
  await open(port,`/money-flow?date=${date}`);
  await observe('flow before refresh');
  if(refreshRoots) {
    const status=()=>page.evaluate(async()=>{
      const r=await fetch('/api/view/market_sync?coverage=0').then(r=>r.json());
      return {root:r.legacy_root, running:r.running, scope:r.current_scope, tasks:r.tasks?.map(x=>[x.id,x.status,x.exit_code])};
    });
    assert.equal((await status()).root,refreshRoots[ports.indexOf(port)],'refusing to refresh unexpected market root');
    await clickText('刷新',true); // May already be running after a prior invocation.
    await wait(1600);
    const {root,...refresh}=await status();
    console.log('refresh',port,refresh);
  }
  assert(flow.text.includes(date),`archived page did not show ${date}`);
  results.push([...output]);
}
assert.equal(results[0].length,results[1].length);
const differences=[];
for(let i=0;i<results[0].length;i++) {
  const [name,a,tables,charts]=results[0][i], [nameB,b]=results[1][i];
  assert.equal(name,nameB);
  const hash=(s)=>createHash('sha256').update(s).digest('hex');
  console.log(name,a===b?'identical':'DIFF',hash(a),hash(b),{tables,charts});
  if(a!==b) {
    const x=JSON.parse(a),y=JSON.parse(b);
    const key=Object.keys(x).find(k=>JSON.stringify(x[k])!==JSON.stringify(y[k]));
    const p=JSON.stringify(x[key]),q=JSON.stringify(y[key]);
    let j=0; while(j<Math.min(p.length,q.length)&&p[j]===q[j])j++;
    differences.push(name);
    console.log(key,p.slice(Math.max(0,j-70),j+160),q.slice(Math.max(0,j-70),j+160));
  }
}
assert.deepEqual(differences,[]);

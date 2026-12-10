const overviewVenues = [
  {market:'SSE', scope:'SSE_A', short:'沪', label:'沪市 A 股'},
  {market:'SZSE', scope:'SZSE_A', short:'深', label:'深市 A 股'},
  {market:'BSE', scope:'BSE_TOTAL', short:'京', label:'北交所股票'}
];
const overviewRegion = venues => venues.map(venue=>venue.short).join('');
const overviewSigned = (value, digits=2) => numeric(value) ? (value>=.5*10**(-digits)?'+':'')+fmt(value,digits) : '—';
const overviewPct = value => numeric(value) ? overviewSigned(value)+'%' : '—';

function overviewAmounts(day, dates) {
  const venues = overviewVenues.filter(venue=>venue.market!=='BSE'||day>=data.bseStart);
  const read = date => venues.map(venue=>data.markets[venue.scope]?.[date]?.turnover ?? null);
  const sum = values => values.length && values.every(numeric) ? values.reduce((a,b)=>a+b,0) : null;
  const position = dates.indexOf(day);
  const values = read(day), total = position>=0 ? sum(values) : null;
  const yesterday = position>0 ? dates[position-1] : null;
  const previousValues = yesterday ? read(yesterday) : venues.map(()=>null);
  const sameScope = yesterday && (yesterday>=data.bseStart)===(day>=data.bseStart);
  const previous = sameScope ? sum(previousValues) : null;
  const delta = numeric(total)&&numeric(previous) ? total-previous : null;
  const window = position>=20 ? dates.slice(position-20,position) : [];
  const history = window.filter(d=>(d>=data.bseStart)===(day>=data.bseStart)).map(d=>sum(read(d)));
  const average = history.length===20 && history.every(numeric) ? sum(history)/20 : null;
  return {venues,values,total,previousValues,previous,delta,average,yesterday,
          relative:numeric(total)&&average>0 ? total/average : null};
}

function overviewCounts(venue, day) {
  const facts = data.markets[venue.scope]?.[day];
  const counts = ['up_count','down_count','flat_count'].map(k=>facts?.[k]);
  return numeric(facts?.comparable_count) && counts.every(numeric) ? counts : null;
}

const overviewBreadthDates = new Map();
function overviewLastBreadth(market, day) {
  if(!overviewBreadthDates.has(market)) {
    const venue=overviewVenues.find(v=>v.market===market);
    const candidates=Object.keys(data.markets[venue.scope] || {});
    overviewBreadthDates.set(market,candidates.filter(d=>overviewCounts(venue,d)).sort());
  }
  return overviewLastOnOrBefore(overviewBreadthDates.get(market),day);
}

function overviewLastOnOrBefore(dates, day) {
  let start=0, end=dates.length;
  while(start<end) {
    const mid=Math.floor((start+end)/2);
    if(dates[mid]<=day) start=mid+1;
    else end=mid;
  }
  return start ? dates[start-1] : null;
}

function overviewTable(headings, rows) {
  const table = node('table');
  const header = table.createTHead().insertRow();
  for(const label of headings) {
    const cell = node('th');
    renderTableHeading(cell,label);
    cell.scope='col';
    styleTableCell(cell,label);
    header.append(cell);
  }
  const body=table.createTBody();
  for(const values of rows) {
    const row=body.insertRow();
    values.forEach((value,i)=>{const cell=row.insertCell();cell.textContent=value;styleTableCell(cell,headings[i],value);});
  }
  return table;
}

function distributionRow(label, entries, median) {
  const eligible=entries.reduce((sum,e)=>sum+e.up+e.down+e.flat,0);
  const countAndShare=key=>{
    if(!entries.every(e=>numeric(e[key]))) return '—';
    const count=entries.reduce((sum,e)=>sum+e[key],0);
    return fmt(count,0)+'（'+pct(eligible>0?count/eligible:null)+'）';
  };
  return [label,fmt(eligible,0),overviewPct(median),countAndShare('above3'),countAndShare('below3')];
}

function overviewIndexes(day) {
  const entries = [];
  if(data.nationalIndex) entries.push([data.nationalIndex.code,data.nationalIndex]);
  entries.push(...Object.entries(data.indexes));
  return entries.map(([code,info])=>{
    const raw = info.rows?.[day] || [];
    const change=ratio(raw[0],raw[2]);
    const marker = day<info.first?'尚无历史点位':raw[3]==='official_backfill'?'官方回溯':null;
    const button=node('button',null,'index-card');
    button.type='button';
    button.dataset.indexCode=code;
    const move=numeric(change)?overviewPct(change*100):'—';
    button.append(node('span',info.label,'index-name'),node('strong',fmt(raw[0]),'index-close'),
                  node('span',marker ? marker+' '+move : move,'index-change '+directionClass(change)),node('small','走势 ↗','index-jump'));
    button.title=info.label+' · 查看走势';
    button.setAttribute('aria-label',info.label+'，收盘 '+fmt(raw[0])+'，日涨跌 '+move+'，查看走势');
    return button;
  });
}

let overviewStyleDates;
function overviewStyleDetails(day, open) {
  const heading=node('h3','大小盘风格');
  if(!open) return [heading,node('p','休市，无指数涨跌。','subtle')];
  const history=data.reviewStyle || {}, row=history[day] || [];
  const gap=(a,b)=>numeric(a)&&numeric(b)?overviewSigned(a-b):'—';
  const sections=[heading,overviewTable(['指数','当日涨跌','近 5 日累计'],[
    ['沪深 300',overviewPct(row[0]),overviewPct(row[1])],
    ['中证 1000',overviewPct(row[2]),overviewPct(row[3])],
    ['300 减 1000（百分点）',gap(row[0],row[2]),gap(row[1],row[3])]
  ])];
  if(!numeric(row[0])||!numeric(row[2])) {
    if(!overviewStyleDates) overviewStyleDates=Object.keys(history)
      .filter(d=>numeric(history[d][0])&&numeric(history[d][2])).sort();
    const last=overviewLastOnOrBefore(overviewStyleDates,day);
    sections.push(node('p',last?'当日比较缺数，两个指数最近共同覆盖到 '+last+'。':'截至当日暂无可核验的共同样本。','subtle'));
  }
  sections.push(methodNote(data.reviewStyleNotes?.[day] || '沪深 300 代表大盘，中证 1000 代表小盘。正差表示大盘相对领先。采用 BaoStock 发布后日线，昨收与前一交易日收盘核验，近 5 日要求五段连续有效。'));
  return sections;
}

function overviewSectorDetails(day, open) {
  const heading=node('h3','行业表现 · 沪深 A 股');
  const sector=data.reviewSectors?.[day];
  if(!sector) return [heading,node('p',open?'当日缺少通过覆盖核验的个股行情与行业分类。':'休市，无行业收益。','subtle')];
  const rows=[];
  for(const [period,label] of [['day','当日'],['five','近 5 日']]) {
    const ranks=sector[period] || [];
    if(!ranks.length) {
      rows.push([label,'—','同口径交易日不足','—','—','—','—']);
      continue;
    }
    ranks.forEach(([name,ret,share,count,excess,shareChange],i)=>{
      rows.push([label,i===0?'最高':'最低',name,overviewPct(ret),overviewSigned(excess),pct(share,1),overviewSigned(shareChange)]);
    });
  }
  const [biggest,share]=sector.turnover;
  const table=overviewTable(['区间','排名','行业','区间等权涨跌幅','近 5 日较国证 A 指（百分点）','当日成交份额','份额较前日（百分点）'],rows);
  for(const tr of table.tBodies[0].rows) {
    const rank=tr.cells[1].textContent, name=tr.cells[2].textContent;
    if(rank==='最高'||rank==='最低') tr.cells[1].replaceChildren(node('span',rank,'rank-badge '+(rank==='最高'?'rise':'fall')));
    const [code,label]=industryLabel(name);
    if(code) tr.cells[2].replaceChildren(node('span',code,'industry-code'),document.createTextNode(' '+label));
  }
  return [heading,table,
          node('p','当日成交份额最高为'+biggest+'（'+pct(share,1)+'）。分类快照 '+sector.asOf+
               '，覆盖 '+fmt(sector.tagged,0)+' / '+fmt(sector.total,0)+' 只。','subtle'),
          methodNote('表中分别列出当日和近 5 个交易日涨跌幅最高、最低的行业。每只有效股票权重相同，近 5 日按每天的行业平均涨跌幅复合计算。',
            sector.sourceNote || '以复盘日及之前最近一次行业快照归类。行业每天至少 5 只有效收益，近 5 日复合各日行业等权收益，超额为该收益减同期国证 A 指涨跌幅。成交份额以全部有效收益样本的成交额为分母。')];

}

let overviewDistributionDates;
function renderOverview(day) {
  const open=isOpen(data.calendar.SSE?.[day]);
  const amounts=overviewAmounts(day,allDays('SSE'));
  const {venues,values,total,previousValues,delta,average,relative}=amounts;
  const covered=venues.filter(v=>overviewCounts(v,day));
  const national=data.markets.ALL_A?.[day] || {};
  const region=overviewRegion(venues), breadthRegion=overviewRegion(covered);
  const reason=!open?'休市':numeric(total)?region+' A 股':'当日成交额缺失';
  const comparison=!open?'休市':day===data.bseStart?'北交所开市，范围变更':'同口径连续交易日不足或缺数据';
  const breadthSummary=!open?'休市':numeric(national.up_ratio)
    ? fmt(national.up_count,0)+' 涨 / '+fmt(national.comparable_count,0)+' 只可比 · 挂牌 '+fmt(national.listed_count,0)+' 只'
    : '挂牌 '+fmt(national.listed_count,0)+' 只 · 涨跌家数未齐';
  byId('nationalMetrics').replaceChildren(
    renderDayMetric('A 股成交额 · 亿元',fmt(total),numeric(delta)?
      '较前日 '+overviewSigned(delta)+' 亿元'+(amounts.previous>0?'（'+overviewPct(delta/amounts.previous*100)+'）':''):reason),
    renderDayMetric('相对前 20 日均额',numeric(relative)?fmt(relative)+' 倍':'—',
                    numeric(average)?'此前均额 '+fmt(average)+' 亿元':comparison),
    renderDayMetric(region+'上涨占比',pct(national.up_ratio),breadthSummary,numeric(national.up_ratio)?directionClass(national.up_ratio-.5):'')
  );
  const money = data.moneyFlow?.markets.ALL_A.rows[day];
  byId('nationalMetrics').append(renderDayMetric('A 股净流入 · 亿元',overviewSigned(money?.[0]),
    money?'占成交额 '+overviewPct(money[7]):open?'此日缺少资金记录':'休市',directionClass(money?.[0])));
  byId('indexStrip').replaceChildren(...overviewIndexes(day));

  const verified=data.reviewBreadth?.[day] || {};
  const distVenues=overviewVenues.filter(v=>verified[v.market]);
  const distRegion=overviewRegion(distVenues);
  const medianReturn=distVenues.length===2?verified.combinedMedian:verified[distVenues[0]?.market]?.median;
  const status=[];
  if(open && covered.length<venues.length) {
    const missing=venues.filter(v=>!covered.includes(v));
    const coverage=missing.map(v=>{
      const last=overviewLastBreadth(v.market,day);
      return v.short+'市'+(last?'最近有效 '+last:'暂无更早有效日');
    });
    status.push((covered.length?'当日家数覆盖'+breadthRegion+'；':'当日家数缺失；')+coverage.join('，'));
  }
  if(distVenues.length) status.push(distRegion+'个股涨跌中位数 '+overviewPct(medianReturn));
  else if(open) {
    overviewDistributionDates??=Object.keys(data.reviewBreadth||{}).sort();
    const last=overviewLastOnOrBefore(overviewDistributionDates,day);
    status.push(last?'沪深个股涨幅分布最近覆盖 '+last:'截至当日暂无沪深个股涨幅分布');
  }
  byId('breadthStatus').textContent=status.join(' · ');

  const details=byId('marketStructure');
  if(!details) return;
  byId('overviewScope').hidden=state.market==='ALL';
  byId('structureScope').hidden=state.market==='ALL';
  const comparisonTable=node('table');
  const columns=['市场','占比','强弱','指数','涨跌','成交额（亿元）','较前日（亿元）','成交占比','挂牌数','可比数','上涨','下跌','平盘'];
  for(const group of [['venue-market'],['','venue-strength'],['venue-index',''],[''],[''],[''],[''],[''],['venue-count','venue-count','venue-count']]) {
    const colgroup=node('colgroup');
    for(const cls of group) colgroup.append(node('col',null,cls));
    comparisonTable.append(colgroup);
  }
  const head=comparisonTable.createTHead(), first=head.insertRow(), second=head.insertRow();
  function heading(parent,label,span=1,rows=1,kind) {
    const th=node('th');
    renderTableHeading(th,label);
    styleTableCell(th,label);
    if(span>1) th.className='group-cell';else if(kind) th.className=kind+'-cell';
    th.colSpan=span;th.rowSpan=rows;th.scope=span>1?'colgroup':'col';
    parent.append(th);
  }
  heading(first,'市场',1,2,'text');
  heading(first,'上涨占比',2);
  heading(first,'代表指数',2);
  for(const label of columns.slice(5,10)) heading(first,label,1,2);
  heading(first,'家数分布',3);
  for(const i of [1,2,3,4,10,11,12]) heading(second,columns[i],1,1,i===2||i===3?'text':'number');
  const body=comparisonTable.createTBody();
  venues.forEach((v,i)=>{
    const a=values[i], b=previousValues[i], c=overviewCounts(v,day);
    const breadth=data.markets[v.scope]?.[day] || {};
    const benchmark={SSE:'000001.SH',SZSE:'399106.SZ',BSE:'899050.BJ'}[v.market];
    const index=data.indexes[benchmark], quote=index.rows[day]||[];
    const ret=ratio(quote[0],quote[2]), value=breadth.up_ratio;
    const row=body.insertRow();
    const valuesForRow=[v.label,pct(value),'',index.label,numeric(ret)?overviewPct(ret*100):'—',fmt(a),
      numeric(a)&&numeric(b)?overviewSigned(a-b):'—',total>0&&numeric(a)?pct(a/total,1):'—',
      fmt(breadth.listed_count,0),fmt(breadth.comparable_count,0),...([0,1,2].map(j=>c?fmt(c[j],0):'—'))];
    valuesForRow.forEach((text,j)=>{
      const cell=row.insertCell();cell.textContent=text;styleTableCell(cell,columns[j],text);
      if(j===2) cell.className='text-cell';
      if(j>=10&&c) cell.classList.add(['rise','fall','flat'][j-10]);
    });
    const tone=numeric(value)?directionClass(value-.5):'';
    if(tone) {row.cells[1].classList.add(tone);row.cells[2].classList.add(tone);}
    const track=node('span',null,'temperature-track'),fill=node('span',null,'temperature-fill');
    track.setAttribute('aria-hidden','true');
    row.cells[2].classList.add('temperature');
    row.cells[2].setAttribute('aria-label',pct(value));
    fill.style.width=(numeric(value)?Math.max(0,Math.min(1,value))*100:0)+'%';
    track.append(fill);row.cells[2].append(track);
  });
  byId('venueComparison').replaceChildren(comparisonTable);
  updateScrollHint(byId('venueComparison'));
  const sections=[node('h3','个股涨跌分布')];
  if(distVenues.length) {
    const distributionRows=distVenues.map(v=>{
      const entry=verified[v.market];
      return distributionRow(v.label,[entry],entry.median);
    });
    if(distVenues.length===2) {
      const [sh,sz]=[verified.SSE,verified.SZSE];
      distributionRows.push(distributionRow('沪深合计',[sh,sz],medianReturn));
    }
    sections.push(overviewTable(['范围','有效个股','中位涨跌幅','涨超 3% 家数（占比）','跌超 3% 家数（占比）'],distributionRows));
    sections.push(methodNote('中位涨跌幅是将有效个股的当日涨跌幅从低到高排列后，取正中间的值。股票数为偶数时取中间两只的平均值。括号内占比为该栏家数除以本行有效个股数。',
      verified.sourceNote || '采用 BaoStock 未复权日线的日涨跌幅，剔除停牌、零成交、上市首日和无有效涨跌幅证券。沪深中位数取两市合并样本。'));
  } else {
    sections.push(node('p',open?'当日暂无涨幅中位数和涨跌超 3% 的统计。':'休市，无个股收益。','subtle'));
  }
  const groups=[sections,overviewStyleDetails(day,open),overviewSectorDetails(day,open)].map((items,i)=>{
    const section=node('section',null,i===2?'structure-sector':'structure-summary');
    section.append(...items);return section;
  });
  details.replaceChildren(...groups);
}

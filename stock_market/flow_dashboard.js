const fundScopes = {ALL:'ALL_A', SSE:'SSE_A', SZSE:'SZSE_A', BSE:'BSE_TOTAL'};
const fundBoards = {SSE_MAIN_A:'沪市主板 A 股', SSE_STAR:'科创板', SZSE_MAIN_A:'深市主板 A 股', SZSE_GEM:'创业板', BSE_TOTAL:'北交所'};
const fundFields = {net:0,buy:1,sell:2,ret:3,next:4,finance:5,financeNet:6,share:7,firstBucket:8};
let fundStudyKey = '';

function fundTable(id, headings, rows, selected=-1) {
  const table = overviewTable(headings,rows);
  if(selected>=0) table.tBodies[0].rows[selected].classList.add('fund-selected');
  byId(id).replaceChildren(table);
}

let selectedIndustry = null;

const fundChartConfig={responsive:true,displayModeBar:false,displaylogo:false,scrollZoom:false};
function signedFlowTrace(days,values,name) {
  return {type:'bar',name,x:days,y:values,
    marker:{color:values.map(v=>v>0?P.riseBar:v<0?P.fallBar:P.neutral)},
    hovertemplate:name+' %{y:+,.2f} 亿元<extra></extra>'};
}

// Use round steps around zero and include a whole tick on each observed side.
function signedFlowAxis(values,intervals=5) {
  const valid=values.filter(numeric),low=Math.min(0,...valid),high=Math.max(0,...valid);
  if(low===high) return {range:[0,1],tickmode:'array',tickvals:[0,1]};
  const rough=(high-low)/intervals,power=10**Math.floor(Math.log10(rough));
  const step=[1,2,2.5,5,10].find(n=>n*power>=rough)*power;
  const first=Math.floor(low/step),last=Math.ceil(high/step);
  const tickvals=Array.from({length:last-first+1},(_,i)=>+((first+i)*step).toPrecision(12));
  return {range:[(first-(low<0?.12:0))*step,(last+.18)*step],tickmode:'array',tickvals};
}

function flowDayAnnotation(day,x,y,color,ax=0) {
  return {x,y,xref:'x',yref:'y',text:day.slice(5),showarrow:true,ax,ay:-28,arrowhead:0,
    arrowwidth:1,arrowcolor:color,bgcolor:'rgba(255,255,255,0.92)',bordercolor:color,
    borderwidth:1,borderpad:2,font:{size:10,color}};
}

function flowChartAxes(days) {
  const ticks=days.length>8 ? days.filter((_,i)=>i===0||i===days.length-1||(i%5===0 && i<days.length-3)) : days;
  return {type:'category',categoryorder:'array',categoryarray:days,range:[-.5,days.length-.5],
    tickmode:'array',tickvals:ticks,ticktext:ticks.map(d=>d.slice(5)),fixedrange:true,showgrid:false};
}

const flowChartSpecs=new WeakMap(), flowChartBusy=new WeakSet();
function renderFlowChart(plot) {
  const spec=flowChartSpecs.get(plot);
  if(!spec||flowChartBusy.has(plot)) return;
  const {id,traces,layout,emptyText,hasData}=spec;
  if(!hasData) {
    if(plot.data) Plotly.purge(plot);
    plot.replaceChildren(node('p',emptyText,'subtle'));
    return;
  }
  // A queued draw can become hidden before the previous Plotly promise finishes.
  // Do not render at zero width; the next visible render or resize will pick it up.
  if(plot.clientWidth===0) return;
  const width=plot.clientWidth;
  if(!plot.data) plot.replaceChildren();
  const sized=id==='industryTrend'&&width>0?{width}:{ };
  const result=Plotly.react(plot,traces,{font:{size:12,color:P.secondary},hovermode:'x unified',
    paper_bgcolor:'transparent',plot_bgcolor:'transparent',...layout,...sized},fundChartConfig);
  // Plotly.react is asynchronous; a second concurrent react/resize can remove
  // the first SVG's layout even after both calls return. Keep only the latest request.
  if(result?.then) {
    flowChartBusy.add(plot);
    result.then(()=>{
      flowChartBusy.delete(plot);
      if(flowChartSpecs.get(plot)!==spec || (id==='industryTrend'&&plot.clientWidth>0&&plot.clientWidth!==width)) renderFlowChart(plot);
    },error=>{
      flowChartBusy.delete(plot);
      if(flowChartSpecs.get(plot)!==spec) renderFlowChart(plot);
      console.error(error);
    });
  }
}
function flowChart(id,traces,layout,emptyText) {
  const plot=byId(id),hasData=traces.some(trace=>trace.y.some(numeric));
  // Reserve physical space before any asynchronous draw or responsive resize.
  if(layout?.height) {
    plot.style.height=hasData?layout.height+'px':'auto';
    plot.style.minHeight=hasData?layout.height+'px':'0px';
  }
  flowChartSpecs.set(plot,{id,traces,layout,emptyText,hasData});
  renderFlowChart(plot);
}

function marketFlowSeries(market,day,sessions,metric) {
  const end=sessions.indexOf(day);
  const days=end>=0?sessions.slice(Math.max(0,end-19),end+1):[];
  const values=days.map(d=>{
    const row=market?.rows[d];
    if(metric==='all') return numeric(row?.[fundFields.net])?row[fundFields.net]:null;
    const superNet=row?.[fundFields.firstBucket], largeNet=row?.[fundFields.firstBucket+1];
    return numeric(superNet)&&numeric(largeNet)?superNet+largeNet:null;
  });
  return {days,values};
}

function renderFundTrend() {
  const market=data.moneyFlow?.markets[fundScopes[state.market]], day=state.day;
  const metric=byId('fundTrendMetric').value;
  const {days,values}=marketFlowSeries(market,day,allDays('SSE'),metric);
  const name=metric==='big'?'大单净额':'全单净额';
  byId('fundTrendTitle').textContent=(market?.name||'市场')+' · 近 20 个交易日'+name;
  const count=values.filter(numeric).length;
  const note=days.length&&count ? days[0]+' 至 '+days.at(-1)+'，金额为人民币亿元。'+
    (metric==='big'?'大单含超大单和大单。':'全单包含四档成交。')+
    (count<days.length?'其中 '+(days.length-count)+' 日缺数，柱状图留空。':''):'';
  byId('fundTrendNote').textContent=note;
  const trace=signedFlowTrace(days,values,name);
  trace.marker.line={color:days.map(d=>d===day?'#0f172a':'transparent'),width:days.map(d=>d===day?2:0)};
  const selected=values[days.indexOf(day)];
  const annotations=numeric(selected)?[flowDayAnnotation(day,day,selected,'#0f172a',-20)]:[];
  flowChart('fundTrend',[trace],{height:205,showlegend:false,bargap:.28,
    margin:{l:70,r:12,t:26,b:30},annotations,xaxis:flowChartAxes(days),
    yaxis:{...signedFlowAxis(values),title:{text:'亿元'},fixedrange:true,zerolinecolor:P.neutral,zerolinewidth:1.5,gridcolor:P.grid}},
    days.length?'近 20 个交易日没有该市场的资金记录。':'所选日期没有交易时段。');
}

function industryExtremes(rows,column,names,metric) {
  const eligible=rows.filter(row=>names[row[column.name]]!=='未分类'&&numeric(row[column[metric]]));
  const ordered=eligible.slice().sort((a,b)=>b[column[metric]]-a[column[metric]]||a[column.name]-b[column.name]);
  return {inflow:ordered.filter(row=>row[column[metric]]>0).slice(0,5),
    outflow:ordered.filter(row=>row[column[metric]]<0).sort((a,b)=>
      a[column[metric]]-b[column[metric]]||a[column.name]-b[column.name]).slice(0,5)};
}

function drawIndustryExtremes(rows,column,names,select) {
  const metric=byId('industryChartMetric').value;
  const {inflow,outflow}=industryExtremes(rows,column,names,metric);
  const max=Math.max(0,...[...inflow,...outflow].map(row=>Math.abs(row[column[metric]])));
  const unit=metric==='strength'?'%':' 亿';
  const sections=[];
  for(const [label,group,side] of [['净流出',outflow,'out'],['净流入',inflow,'in']]) {
    const section=node('section',null,side);
    section.append(node('h4',label));
    const list=node('ol');
    for(const row of group) {
      const id=row[column.name], value=row[column[metric]], name=names[id];
      const li=node('li'),button=node('button');
      button.type='button';
      button.dataset.industryId=id;
      button.title=name+' · '+overviewSigned(value)+unit;
      button.setAttribute('aria-controls','industryDetail');
      button.setAttribute('aria-pressed',String(id===selectedIndustry));
      button.append(node('span',name,'industry-chart-name'),node('strong',overviewSigned(value)+unit,directionClass(value)));
      const track=node('span',null,'industry-bar-track'),bar=node('span',null,'industry-bar-fill');
      track.setAttribute('aria-hidden','true');
      bar.style.width=(100*Math.abs(value)/max)+'%';
      track.append(bar);button.append(track);
      button.addEventListener('click',()=>select(row));
      li.append(button);list.append(li);
    }
    section.append(group.length?list:node('p','当日无'+label+'行业。','subtle'));
    sections.push(section);
  }
  byId('industryExtremes').replaceChildren(...sections);
}

function drawIndustryTrend(days,items,column) {
  const values=key=>items.map(row=>numeric(row?.[column[key]])?row[column[key]]:null);
  const lines=[['coverage','买盘覆盖率',P.coverage,'circle'],['upShare','上涨占比',P.amber,'diamond']];
  const traces=[signedFlowTrace(days,values('big'),'大单净额'),...lines.map(([key,name,color,symbol])=>({
    type:'scatter',mode:'lines+markers',name,x:days,y:values(key),yaxis:'y2',connectgaps:false,
    line:{color,width:2},marker:{color,size:7,symbol},hovertemplate:name+' %{y:.1f}%<extra></extra>'}))];
  flowChart('industryTrend',traces,{height:260,showlegend:false,bargap:.52,margin:{l:53,r:12,t:12,b:32},
    shapes:[{type:'line',xref:'paper',x0:0,x1:1,yref:'y2',y0:50,y1:50,
      layer:'below',line:{color:P.neutral,width:1,dash:'dot'}}],
    xaxis:{...flowChartAxes(days),anchor:'y2'},
    yaxis:{...signedFlowAxis(values('big'),4),domain:[.54,1],title:{text:'亿元'},tickfont:{size:10},fixedrange:true,gridcolor:P.grid,zerolinecolor:P.neutral},
    yaxis2:{domain:[0,.38],title:{text:'比例'},range:[0,100],ticksuffix:'%',dtick:50,anchor:'x',fixedrange:true,gridcolor:P.grid}},
    '这些交易日没有可绘制的行业资金或广度记录。');
}

function industryRankColumns(full) {
  const all=[
    ['name','行业'],['big','大单净额（亿元）'],['all','全单净额（亿元）'],
    ['strength','当日大单强度'],['fiveBig','5 日大单净额（亿元）'],['fiveStrength','5 日大单强度'],
    ['positive','净买入 / 有成交'],['coverage','买盘覆盖率'],['concentration','前三正贡献占比'],
    ['ret','行业等权涨跌'],['upShare','上涨占比'],['relative','5 日超额（百分点）']
  ];
  return full?all:[['name','行业'],['big','大单净额·亿'],['strength','大单强度'],['fiveBig','5日大单·亿'],['ret','等权涨跌']];
}
function industryWindowColumns(full) {
  return full?[
    ['date','交易日'],['big','大单净额（亿元）'],['all','全单净额（亿元）'],['turn','四档成交额（亿元）'],
    ['strength','大单强度'],['positive','净买入 / 有成交'],['ret','等权涨跌'],['upShare','上涨占比']
  ]:[['date','日期'],['big','大单·亿'],['all','全单·亿'],['strength','强度'],['ret','等权涨跌'],['upShare','上涨占比']];
}

function industryDetail(day, payload, row, column) {
  const get = (item, key) => item?.[column[key]];
  const value = key => get(row, key);
  const name = payload.names[value('name')];
  const end = payload.days.indexOf(day);
  const days = payload.days.slice(Math.max(0,end-4),end+1);
  byId('industryDetail').hidden = false;
  const [code,label]=industryLabel(name);
  byId('industryTitle').replaceChildren(...(code?[node('span',code,'industry-code')]:[]),node('span',label,'industry-title-name'),node('small','截至 '+day+' · 近 5 个交易日'));
  const share = n => numeric(n) ? fmt(n,1)+'%' : '—';
  const ratio = (n,d) => numeric(n)&&d>0 ? n+' / '+d : '—';
  const amount=n=>numeric(n)?overviewSigned(n)+' 亿':'—';
  byId('industrySnapshot').replaceChildren(
    renderDayMetric('近 5 日大单净额',amount(value('fiveBig')),numeric(value('positiveDays'))?value('positiveDays')+' / 5 日净流入':'连续样本不足',directionClass(value('fiveBig'))),
    renderDayMetric('5 日累计强度',overviewPct(value('fiveStrength')),numeric(value('fiveTurn'))?'成交 '+fmt(value('fiveTurn'))+' 亿':'成交数据缺失',directionClass(value('fiveStrength'))),
    renderDayMetric('5 日复合收益',overviewPct(value('fiveRet')),numeric(value('relative'))?'较国证A指 '+overviewSigned(value('relative'))+'pp':'共同样本不足',directionClass(value('fiveRet'))),
    renderDayMetric('当日买盘覆盖',share(value('coverage')),'上涨 '+share(value('upShare'))+' · 前三 '+share(value('concentration'))));
  const items=days.map(d=>payload.rows[d]?.find(item=>get(item,'name')===value('name')));
  drawIndustryTrend(days,items,column);
  const full=byId('industryColumns').value==='full';
  const windowColumns=industryWindowColumns(full);
  byId('industryWindow').classList.toggle('compact',!full);
  fundTable('industryWindow',windowColumns.map(([,label])=>label),days.map((d,i)=>{
    const item=items[i],v=key=>get(item,key);
    const values={date:full?d:d.slice(5)+' '+weekdayFormat.format(new Date(stamp(d))),big:overviewSigned(v('big')),all:overviewSigned(v('all')),turn:fmt(v('turn')),
      strength:overviewPct(v('strength')),positive:ratio(v('positive'),v('active')),ret:overviewPct(v('ret')),upShare:share(v('upShare'))};
    return windowColumns.map(([key])=>values[key]);
  }));
  [...byId('industryWindow').querySelectorAll('tbody tr')].forEach((tr,i)=>{
    tr.cells[0].title=days[i];
    const value=get(items[i],'upShare');
    if(numeric(value)&&value!==50) tr.cells[tr.cells.length-1].classList.add(directionClass(value-50));
  });
  updateScrollHint(byId('industryWindow'));
  for(const [key,id] of [['buys','industryBuys'],['sells','industrySells']]) {
    const leaders=value(key)||[];
    if(leaders.length) {
      fundTable(id,['个股','大单净额·亿'],leaders.map(([idx,amount])=>{
        const [,shortName]=payload.stocks[idx];
        return [shortName||'—',overviewSigned(amount)];
      }));
      Array.from(byId(id).querySelector('tbody').rows).forEach((tr,i)=>{
        const [symbol,shortName]=payload.stocks[leaders[i][0]];
        tr.cells[0].replaceChildren(node('span',shortName||'—'),node('small',symbol,'stock-code'));
      });
    } else byId(id).replaceChildren(node('p','当日没有该方向的个股。','subtle'));
  }
  const notes=['大单为新浪超大单与大单之和。强度用同区间大单净额除以新浪四档成交额。买盘覆盖率以有成交个股为分母，集中度以所有大单净买入个股的正贡献之和为分母。'];
  notes.push('行业收益及上涨占比取新浪同日逐股涨跌幅，剔除零成交、挂牌首日及缺少可比收益的记录。5 日按每日等权收益复合，再减同期国证 A 指涨跌幅。简称取截至当日最近的已归档名录。');
  const warnings=[];
  const check=payload.breadthCheck?.[day];
  if(check&&check[0]!==check[1]) warnings.push('同日全国上涨家数按新浪逐股为 '+fmt(check[0],0)+' 只，按复盘行情为 '+fmt(check[1],0)+' 只。');
  notes.push('全单单边流入 '+fmt(value('grossBuy'))+' 亿元，流出 '+fmt(value('grossSell'))+' 亿元。各成分股的全单买卖额齐备后显示行业合计。');
  if(name==='未分类') notes.push('该组为行业归属缺失的证券，成分随可用分类变化。');
  if(days.includes('2026-04-15')) warnings.push('窗口包含 2026-04-15，北交所新浪分档成交额高于交易所成交额 56.55%，保留来源原值。');
  if(days.some(d=>d<'2026-11-30')&&days.some(d=>d>='2026-11-30')) warnings.push('本窗口跨越北交所行业分类覆盖起点，前后行业成员范围有变化。');
  byId('industryQuality').textContent=notes.join(' ');
  byId('industryWarnings').textContent=warnings.join(' ');
}

function industryLabel(name) {
  const match=name.match(/^([A-Z]\d{2})\s*(.+)$/);
  return match?[match[1],match[2]]:['',name];
}
function filterIndustryRows(rows,column,names,query) {
  const needle=query.trim().toLocaleLowerCase();
  return rows.filter(row=>names[row[column.name]].toLocaleLowerCase().includes(needle));
}
function sortIndustryRows(rows,column,names,key,sign) {
  const metric=column[key];
  return rows.slice().sort((a,b)=>{
    if(key==='name') return sign*names[a[column.name]].localeCompare(names[b[column.name]],'zh-CN');
    if(!numeric(a[metric])) return numeric(b[metric])?1:0;
    if(!numeric(b[metric])) return -1;
    return sign*(a[metric]-b[metric])||a[column.name]-b[column.name];
  });
}
function updateScrollHint(table) {
  table.parentElement.classList.toggle('can-scroll',table.scrollLeft+table.clientWidth<table.scrollWidth-1);
}

function renderFundRanks() {
  const flow=data.moneyFlow, day=state.day, type=byId('fundDimension').value;
  const industry=type==='industry', sign=byId('fundOrder').value==='asc'?1:-1;
  byId('fundRankControl').hidden=!industry;
  byId('industrySearch').disabled=!industry;
  byId('industryColumns').disabled=!industry;
  byId('industrySearchStatus').textContent='';
  const ranks=byId('fundRanks');
  const full=byId('industryColumns').value==='full';
  ranks.closest('.industry-master-detail').classList.toggle('is-full-columns',industry&&full);
  ranks.classList.toggle('core',industry&&!full);
  ranks.classList.toggle('full',industry&&full);
  byId('industryScope').textContent=industry ?
    '全国沪深京 A 股，按当时已归档的行业分类汇总。北交所自 2026-11-30 起纳入行业，此前归入“未分类”。点行业名查看近 5 日和个股贡献。':
    '全国沪深京 A 股，按上市板块汇总全单净额。';
  const payload=flow?.industry;
  const rows=(industry?payload?.rows[day]:flow?.groups.board[day]) || [];
  if(!industry||!rows.length) {
    byId('industryDetail').hidden=true;
    byId('industryRankChart').hidden=true;
  }
  if(!rows.length) {
    byId('fundRanks').replaceChildren(node('p','所选日期没有板块或行业资金记录。','subtle'));
    updateScrollHint(ranks);
    return;
  }
  if(!industry) {
    const sorted=rows.slice().sort((a,b)=>sign*(a[1]-b[1]));
    fundTable('fundRanks',['上市板块','全单净流入（亿元）','单边流入（亿元）','单边流出（亿元）'],
      sorted.map(([key,net,buy,sell])=>[fundBoards[flow.names[key]]||flow.names[key],overviewSigned(net),fmt(buy),fmt(sell)]));
    updateScrollHint(ranks);
    return;
  }
  const column=Object.fromEntries(payload.columns.map((name,i)=>[name,i]));
  const metric=byId('fundRankMetric').value;
  const ordered=sortIndustryRows(rows,column,payload.names,metric,sign);
  const sorted=filterIndustryRows(ordered,column,payload.names,byId('industrySearch').value);
  const selected=ordered.find(row=>row[column.name]===selectedIndustry)||ordered[0];
  selectedIndustry=selected[column.name];
  byId('industrySearchStatus').textContent=sorted.length+' / '+ordered.length+' 个行业'+
    (!sorted.includes(selected)?' · 当前选择不在筛选结果中':'');
  const columns=industryRankColumns(full);
  function display(row,key) {
    const v=k=>row[column[k]];
    if(key==='name') return payload.names[v('name')];
    if(key==='positive') return numeric(v('positive'))&&numeric(v('active'))?v('positive')+' / '+v('active'):'—';
    if(['big','all','fiveBig','relative'].includes(key)) return overviewSigned(v(key));
    return overviewPct(v(key));
  }
  fundTable('fundRanks',columns.map(([,label])=>label),sorted.map(row=>columns.map(([key])=>display(row,key))),sorted.indexOf(selected));
  const table=ranks.querySelector('table');
  columns.forEach(([key,label],i)=>{
    const th=table.tHead.rows[0].cells[i];
    th.setAttribute('aria-sort',key===metric?(sign===1?'ascending':'descending'):'none');
    const arrow=key===metric?(sign===1?'↑':'↓'):'↕';
    const button=node('button',label.replace(/[（(]([^）)]+)[）)]$/,'·$1'));
    button.append(node('span',arrow,'sort-end'));
    button.type='button';
    button.dataset.sort=key;
    button.addEventListener('click',()=>{
      byId('fundOrder').value=key===metric&&sign===-1?'asc':'desc';
      byId('fundRankMetric').value=key;
      renderFundRanks();
      ranks.querySelector(`[data-sort="${key}"]`)?.focus({preventScroll:true});
    });
    th.replaceChildren(button);
  });
  const elements=table.tBodies[0].rows;
  if(!sorted.length) ranks.append(node('p','没有匹配行业。当前下钻保留原选择。','subtle'));
  const select=row=>{
    selectedIndustry=row[column.name];
    byId('industrySearchStatus').textContent=sorted.length+' / '+ordered.length+' 个行业'+
      (!sorted.includes(row)?' · 当前选择不在筛选结果中':'');
    sorted.forEach((item,i)=>{
      elements[i].classList.toggle('fund-selected',item===row);
      elements[i].cells[0].firstChild.setAttribute('aria-pressed',String(item===row));
    });
    for(const button of byId('industryExtremes').querySelectorAll('button')) {
      button.setAttribute('aria-pressed',String(Number(button.dataset.industryId)===selectedIndustry));
    }
    industryDetail(day,payload,row,column);
  };
  sorted.forEach((row,i)=>{
    const name=payload.names[row[column.name]];
    const button=node('button',null,'fund-industry-link');
    const [code,label]=industryLabel(name);
    if(code) button.append(node('span',code,'industry-code'));
    button.append(node('span',label,'industry-name'));
    button.title=name;
    button.type='button';
    button.setAttribute('aria-controls','industryDetail');
    button.setAttribute('aria-pressed',String(row===selected));
    button.addEventListener('click',()=>select(row));
    elements[i].cells[0].replaceChildren(button);
  });
  byId('industryRankChart').hidden=false;
  drawIndustryExtremes(rows,column,payload.names,select);
  industryDetail(day,payload,selected,column);
  updateScrollHint(ranks);
}

function renderFundStudy() {
  const flow=data.moneyFlow;
  if(!flow) {
    byId('fundPeriod').textContent='尚无已入库的资金样本。';
    return;
  }
  const scope=fundScopes[state.market], signal=byId('fundSignal').value;
  const next=byId('fundHorizon').value==='1', target=next?'指数次日涨跌幅（%）':'指数当日涨跌幅（%）';
  const key=[scope,signal,target,state.day].join('|');
  if(key===fundStudyKey) return;
  fundStudyKey=key;
  const venues=Object.entries(flow.markets), market=flow.markets[scope];
  const stats=name=>flow.stats[name][signal][target];
  byId('fundPeriod').textContent='全期样本 '+flow.start+' 至 '+flow.end+'。每个点代表一个配对交易日。';
  fundTable('fundStats',['市场基准','配对日','Pearson r'],venues.map(([,v])=>{
    const [n,r]=stats(v.name);
    return [v.benchmark,fmt(n,0),numeric(r)?overviewSigned(r,3):'—'];
  }),venues.findIndex(([code])=>code===scope));
  const [count,r]=stats(market.name);
  const plot=byId('fundScatter'), note=byId('fundInterpretation');
  if(!numeric(r)) {
    Plotly.purge(plot);
    plot.replaceChildren(node('p',market.benchmark+'有 '+count+' 个配对交易日，样本不足以计算相关系数。','subtle'));
    note.textContent='市场单边金额仅取范围内各股的全单买卖额均已确定的交易日。';
    return;
  }
  const xIndex={'全单净流入（亿元）':fundFields.net,'单边流入（亿元）':fundFields.buy,'融资买入（亿元）':fundFields.finance}[signal];
  const yIndex=next?fundFields.next:fundFields.ret;
  const paired=Object.entries(market.rows).filter(([,v])=>numeric(v[xIndex])&&numeric(v[yIndex]));
  if(!plot.data) plot.replaceChildren();
  const trace={type:'scatter',mode:'markers',x:paired.map(([,v])=>v[xIndex]),y:paired.map(([,v])=>v[yIndex]),
    text:paired.map(([d])=>d),marker:{color:P.scatter,size:5},
    hovertemplate:'%{text}<br>金额 %{x:,.2f} 亿元<br>指数涨跌 %{y:.2f}%<extra></extra>'};
  const selected=paired.find(([d])=>d===state.day);
  const highlight=selected?{type:'scatter',mode:'markers',x:[selected[1][xIndex]],y:[selected[1][yIndex]],marker:{color:P.rise,size:10,line:{color:'white',width:2}},showlegend:false,hoverinfo:'skip'}:null;
  const annotations=selected?[flowDayAnnotation(state.day,selected[1][xIndex],selected[1][yIndex],P.rise)]:[];
  Plotly.react(plot,highlight?[trace,highlight]:[trace],{title:{text:market.benchmark,font:{size:14}},height:265,showlegend:false,annotations,
    margin:{l:52,r:16,b:42,t:32},xaxis:{title:{text:signal,standoff:4},gridcolor:P.grid},
    yaxis:{title:{text:target},gridcolor:P.grid},font:{size:11,color:P.secondary},hovermode:'closest'},
    {responsive:true,displayModeBar:false,displaylogo:false});
  note.textContent=next?'次日收益取下一交易日收盘相对信号日收盘的涨跌幅。':
    '同期系数描述同一天的联动。资金方向和指数收益都来自当天的成交，系数本身无法确立因果关系。';
}

function renderFunds(day) {
  const flow=data.moneyFlow, scope=fundScopes[state.market], market=flow?.markets[scope];
  const record=market?.rows[day], v=record || [];
  const {net,buy,sell,ret,finance,financeNet,share,firstBucket}=fundFields;
  renderFundTrend();
  byId('fundTitle').textContent=(market?.name || '市场')+' · 收盘资金流向';
  byId('fundMetrics').replaceChildren(
    renderDayMetric('全单净流入 · 亿元',overviewSigned(v[net]),'占成交额 '+overviewPct(v[share]),directionClass(v[net])),
    renderDayMetric('单边流入 · 亿元',fmt(v[buy]),'有方向的买入成交'),
    renderDayMetric('单边流出 · 亿元',fmt(v[sell]),'有方向的卖出成交'),
    renderDayMetric('指数当日涨跌',overviewPct(v[ret]),market?.benchmark,directionClass(v[ret])));
  const venues=Object.entries(flow?.markets || {});
  const financeMissing=venues.every(([,m])=>!numeric(m.rows[day]?.[finance])&&!numeric(m.rows[day]?.[financeNet]));
  byId('fundVenues').classList.toggle('finance-pending',financeMissing);
  fundTable('fundVenues',['市场','净流入（亿元）','指数涨跌',financeMissing?'融资买入（待披露）':'融资买入（亿元）',financeMissing?'融资净买入（待披露）':'融资净买入（亿元）'],venues.map(([,m])=>{
    const row=m.rows[day] || [];
    return [m.name,overviewSigned(row[net]),overviewPct(row[ret]),fmt(row[finance]),overviewSigned(row[financeNet])];
  }),venues.findIndex(([code])=>code===scope));
  const coverage=market?.grossCoverage?.[day];
  const coverageNote=coverage?' 单边买卖额已确定 '+fmt(coverage[2],0)+' / '+fmt(4*coverage[0],0)+
    ' 档。有记录 '+fmt(coverage[0],0)+' 只，四档齐备 '+fmt(coverage[1],0)+' 只，全单买卖总额已知 '+fmt(coverage[3],0)+' 只。'+
    (coverage[3]<coverage[0]?'缺少定向成交明细，市场单边合计留空。':''):'';
  const note=!flow?'尚无已入库的资金记录。':!record?'当日没有资金记录，交易日样本覆盖 '+flow.start+' 至 '+flow.end+'。':
    '金额为人民币亿元。融资买入包含符合条件的 ETF。'+coverageNote;
  const marginDates=venues.map(([,m])=>m.marginThrough).filter(Boolean).sort();
  byId('fundSourceNote').textContent=day+' · '+note+(marginDates.length?' 融资最近披露日 '+marginDates.at(-1)+'。':'')+(financeMissing?' 所选日四市场融资数据待披露或尚未覆盖，不以前日数据代替。':'');
  byId('fundSizeTitle').textContent=(market?.name || '市场')+' · 成交单分档';
  const buckets=market?.buckets[day] || [];
  fundTable('fundSizes',['单量','净流入（亿元）','单边流入（亿元）','单边流出（亿元）','成交额（亿元）'],
    ['超大单','大单','小单','散单'].map((label,i)=>[label,overviewSigned(v[firstBucket+i]),
      fmt(buckets[i*3]),fmt(buckets[i*3+1]),fmt(buckets[i*3+2])]));
  renderFundRanks();
  renderFundStudy();
}

byId('openFunds').addEventListener('click',event=>{event.preventDefault();navigateTo('funds');});
for(const id of ['fundDimension','fundOrder','fundRankMetric','industryChartMetric']) byId(id).addEventListener('change',renderFundRanks);
byId('industrySearch').addEventListener('input',renderFundRanks);
byId('industryColumns').addEventListener('change',()=>{
  byId('fundRanks').scrollLeft=0;
  renderFundRanks();
});
const tableScrollResize=new ResizeObserver(entries=>entries.forEach(({target})=>updateScrollHint(target)));
for(const id of ['fundRanks','industryWindow','venueComparison']) {
  const table=byId(id);
  table.addEventListener('scroll',()=>updateScrollHint(table));
  tableScrollResize.observe(table);
}
byId('fundTrendMetric').addEventListener('change',renderFundTrend);
for(const id of ['fundSignal','fundHorizon']) byId(id).addEventListener('change',renderFundStudy);

const fundPlotWidths=new WeakMap();
const fundResize=new ResizeObserver(entries=>{
  for(const entry of entries) {
    const plot=entry.target, width=Math.round(entry.contentRect.width);
    if(width>0 && width!==fundPlotWidths.get(plot) && !flowChartBusy.has(plot)) {
      if(plot.id==='industryTrend') {
        const spec=flowChartSpecs.get(plot);
        if(spec?.hasData&&plot.layout?.width!==plot.clientWidth) renderFlowChart(plot);
      } else if(plot.data&&plot._fullLayout) Plotly.Plots.resize(plot);
    }
    fundPlotWidths.set(plot,width);
  }
});
for(const id of ['fundScatter','fundTrend','industryTrend']) fundResize.observe(byId(id));

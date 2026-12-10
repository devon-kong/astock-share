const calendarData=data.eventCalendar || {rows:[],coverage:[]};
const calendarAsOf=calendarData.asOf || data.end;
let calendarDay=calendarAsOf;
let calendarReady=false;
const calendarRows=[...(calendarData.rows || [])].sort((a,b)=>
  (a.day || '9999').localeCompare(b.day || '9999') ||
  (a.time || '99:99').localeCompare(b.time || '99:99') || a.title.localeCompare(b.title,'zh-CN'));
const calendarGroups=new Map();
for(const row of calendarRows) {
  if(!row.group) continue;
  if(!calendarGroups.has(row.group)) calendarGroups.set(row.group,[]);
  calendarGroups.get(row.group).push(row);
}
const calendarFilters=[['calCountry','country','全部国家或地区'],['calTopic','topic','全部主题'],['calIndustry','industries','全部产业链']];

function calendarValues(row,key) {
  return Array.isArray(row[key])?row[key]:row[key]?[row[key]]:[];
}

function calendarWhen(row) {
  if(!row.day) return '日期待定';
  if(row.precision==='local-date') return row.day+' 来源当地日期 · 北京日期待核实';
  if(row.time) return row.day+' '+row.time+' 北京时间';
  return row.day+' 北京日期 · 时刻待定';
}

function calendarSource(record) {
  const name=record.source || record.issuer || '查看原文';
  if(!/^https?:\/\//i.test(record.url || '')) return node('span',record.source || record.issuer || '出处待补充');
  const link=node('a',name);
  link.href=record.url;
  link.target='_blank';
  link.rel='noopener noreferrer';
  return link;
}

function calendarCutoff() {
  return byId('calAsKnown').checked && calendarDay<calendarAsOf ? calendarDay : calendarAsOf;
}

function calendarVersion(row) {
  const cutoff=calendarCutoff();
  if(row.supersededOn && cutoff>=row.supersededOn) return null;
  const versions=[...(row.revisions || []),row];
  const current=versions.filter(v=>(v.availableFrom || v.known || '')<=cutoff).at(-1);
  if(!current && row.scheduleKnown && row.scheduleKnown<=cutoff && cutoff<row.known)
    return {...row,known:row.scheduleKnown,facts:row.facts.filter(f=>!f.includes('上一期') && !f.includes('上次决议')),previousUrl:'',brief:null,result:null};
  if(!current) return null;
  const view={...current};
  const brief=row.brief;
  if(brief && brief.known<=cutoff) {
    view.title=brief.title;
    view.facts=[...brief.facts,...(view.facts || [])];
    view.impact=brief.impact;
    view.next=brief.next;
    view.brief=brief;
  } else {
    delete view.brief;
  }
  if(row.result && row.result.known<=cutoff) {
    view.status='结果已公布';
    view.facts=[...row.result.facts,...view.facts];
  } else if((view.day && view.day<cutoff || view.time && cutoff===calendarAsOf && view.day===cutoff &&
              calendarData.checkedAt && view.day+' '+view.time<calendarData.checkedAt) &&
            ['已排期','初步计划','文件载明','按规则推算'].includes(view.status)) {
    view.status='时间已过 · 结果待核实';
  }
  return view;
}

function calendarTimeline(row) {
  const related=(calendarGroups.get(row.group) || []).map(calendarVersion).filter(Boolean);
  const history=(row.revisions || []).filter(v=>(v.availableFrom || v.known)<=calendarCutoff());
  if(related.length>1) history.push(...related);
  if(!history.length) return null;
  const section=node('details',null,'cal-timeline');
  section.append(node('summary','事项进展与修订'));
  const list=node('ol');
  const seen=new Set();
  for(const revision of history.sort((a,b)=>(a.known || a.day || '9999').localeCompare(b.known || b.day || '9999'))) {
    const caption=[(revision.availableFrom || revision.known) && ('获知 '+(revision.availableFrom || revision.known)),revision.day && ('事件 '+revision.day),
      revision.kind,revision.status,revision.title,revision.note].filter(Boolean).join(' · ');
    const key=caption+'|'+(revision.url || '');
    if(!caption || seen.has(key)) continue;
    seen.add(key);
    const item=node('li',caption+' ');
    if(revision.url || revision.source) item.append(calendarSource(revision));
    list.append(item);
  }
  section.append(list);
  return section;
}

function calendarStatusClass(status) {
  return status==='结果已公布'?'result':/待核实|待定/.test(status||'')?'pending':/排期|计划|预告|文件载明|推算/.test(status||'')?'scheduled':'other';
}
function calendarMaterialKey(row) {
  if(row.kind==='书面证词') return row.issuer+'|'+row.kind;
  if(row.group && /材料|附件|报告/.test(row.kind||'') && row.status==='材料已公开') return row.group+'|'+row.kind;
  return null;
}
function calendarHighlights(rows,limit=2) {
  const priority=row=>Number(!calendarMaterialKey(row))*2+Number(!!(row.brief||/^(brief|fomc|nbs-cpi)-/.test(row.id)));
  const seen=new Set();
  return rows.slice().sort((a,b)=>priority(b)-priority(a)).filter(row=>{
    const key=calendarMaterialKey(row);
    if(!key) return true;
    if(seen.has(key)) return false;
    seen.add(key);return true;
  }).slice(0,limit);
}
function calendarGroupedRows(rows) {
  const bins=new Map();
  for(const row of rows) {
    const key=calendarMaterialKey(row);
    if(key) {if(!bins.has(key)) bins.set(key,[]);bins.get(key).push(row);}
  }
  const grouped=new Set([...bins.values()].filter(items=>items.length>=3).flat());
  return [...rows.filter(row=>!grouped.has(row)).map(row=>[row]),...([...bins.values()].filter(items=>items.length>=3))];
}
function calendarEntries(rows,agenda=false) {
  return calendarGroupedRows(rows).map(items=>{
    if(items.length===1) return calendarEntry(items[0],false,agenda);
    const entry=node('details',null,'cal-entry cal-group-entry');
    const summary=node('summary'), first=items[0];
    summary.append(node('strong',first.issuer+' · '+first.kind+'合集（'+items.length+' 份）'));
    const times=[...new Set(items.map(r=>r.time).filter(Boolean))].sort();
    const meta=node('span',null,'cal-summary-meta');
    meta.append(node('span',times.length?times[0]+(times.length>1?'–'+times.at(-1):''):'时刻待定','cal-when'));
    const badges=node('span',null,'cal-badges');
    for(const key of ['status','country','topic']) for(const value of new Set(items.map(r=>r[key]).filter(Boolean))) badges.append(node('span',value,'cal-badge '+(key==='status'?calendarStatusClass(value):'')));
    meta.append(badges);summary.append(meta);
    const children=node('div');
    children.append(...items.map(row=>calendarEntry(row,false,agenda)));
    entry.append(summary,children);return entry;
  });
}
function calendarEntry(row,open=false,agenda=false) {
  const entry=node('details',null,'cal-entry');
  entry.open=open;
  const summary=node('summary');
  const meta=node('span',null,'cal-summary-meta');
  const when=node('span',agenda?(row.precision==='local-date'?'当地日期':row.time||'时刻待定'):calendarWhen(row),'cal-when');
  when.title=calendarWhen(row);meta.append(when);
  const badges=node('span',null,'cal-badges');
  for(const [value,kind] of [[row.status,calendarStatusClass(row.status)],[row.country,''],[row.topic,'']]) {
    if(value) badges.append(node('span',value,'cal-badge '+kind));
  }
  meta.append(badges);
  summary.append(node('strong',row.title),meta);
  entry.append(summary);
  const fields=node('dl',null,'cal-fields');
  function field(label,value) {
    if(!value) return;
    const description=node('dd');
    description.append(value);
    fields.append(node('dt',label),description);
  }
  if(row.localDate || row.localTime) field('来源当地时间',[row.localDate,row.localTime,row.timezone].filter(Boolean).join(' '));
  field('发布机构',row.issuer);
  field('事件类型',row.kind);
  const facts=calendarValues(row,'facts');
  if(facts.length) {
    const list=node('ul');
    for(const fact of facts) list.append(node('li',fact));
    field('已知事实',list);
  }
  if(row.originalTitle) {
    const original=node('details',null,'cal-timeline');
    original.append(node('summary','展开英文原文'),node('p',row.originalTitle));
    for(const fact of row.originalFacts || []) original.append(node('p',fact));
    field('原文依据',original);
  }
  field('可能影响',row.impact);
  field('影响产业链',calendarValues(row,'industries').join('、'));
  field('下一步观察',row.next);
  field('A 股反应窗口',row.reaction);
  field('官方公布或首次核实日期',row.known);
  if(row.availableFrom && row.availableFrom!==row.known) field('历史视图可见日期',row.availableFrom);
  field('来源',calendarSource(row));
  if(row.brief) field('正式议程',calendarSource({...row.brief,source:row.brief.issuer}));
  if(row.baseline && row.baseline.known<=calendarCutoff()) {
    field('最近一次公布',row.baseline.day+' · '+row.baseline.facts.join(' '));
    field('上次数据原文',calendarSource({url:row.baseline.url,source:'查看该次发布版本'}));
  }
  if(row.evidenceUrl) field('原文附件',calendarSource({url:row.evidenceUrl,source:'查看附件或报告'}));
  if(row.previousUrl && (!row.previousKnown || row.previousKnown<=calendarCutoff()))
    field('上期原文',calendarSource({url:row.previousUrl,source:'查看上期公布值'}));
  if(row.result && row.result.known<=calendarCutoff())
    field('结果原文',calendarSource({...row.result,source:row.result.issuer}));
  if(row.quality==='待补充') field('资料状态','具体条款待补充');
  if(row.reaction && reviewDates.includes(row.reaction)) {
    const jump=node('button','查看 '+row.reaction+' 行情');
    jump.onclick=()=>{navigateTo('review');selectDay(row.reaction);};
    field('关联复盘',jump);
  }
  entry.append(fields);
  const timeline=calendarTimeline(row);
  if(timeline) entry.append(timeline);
  return entry;
}

function calendarMonthShift(day,months) {
  const first=new Date(day.slice(0,7)+'-01T12:00:00Z');
  first.setUTCMonth(first.getUTCMonth()+months+1,0);
  first.setUTCDate(Math.min(+day.slice(8),first.getUTCDate()));
  return dateString(first);
}

function calendarSelect(day,focus=false) {
  if(!/^\d{4}-\d{2}-\d{2}$/.test(day) || !Number.isFinite(stamp(day))) return;
  calendarDay=day;
  renderEventCalendar();
  if(focus) byId('calGrid').querySelector('[aria-pressed=true]').focus();
}

function initializeCalendar() {
  for(const [id,key,all] of calendarFilters) {
    const values=[...new Set(calendarRows.flatMap(row=>calendarValues(row,key)))].sort((a,b)=>a.localeCompare(b,'zh-CN'));
    options(byId(id),[['',all],...values.map(label=>[label,label])]);
    byId(id).addEventListener('change',renderEventCalendar);
  }
  byId('calAsKnown').onchange=renderEventCalendar;
  byId('calAgendaDays').onchange=renderEventCalendar;
  byId('calPrevMonth').onclick=()=>calendarSelect(calendarMonthShift(calendarDay,-1));
  byId('calNextMonth').onclick=()=>calendarSelect(calendarMonthShift(calendarDay,1));
  byId('calReset').onclick=()=>calendarSelect(calendarAsOf);
  byId('calPrevDay').onclick=()=>calendarSelect(shift(calendarDay,-1));
  byId('calNextDay').onclick=()=>calendarSelect(shift(calendarDay,1));
  byId('calDate').onchange=e=>calendarSelect(e.target.value);
  byId('calGrid').onclick=e=>{
    const button=e.target.closest('button[data-cal-day]');
    if(button) calendarSelect(button.dataset.calDay,true);
  };
  byId('calGrid').onkeydown=e=>{
    const days={ArrowLeft:-1,ArrowRight:1,ArrowUp:-7,ArrowDown:7};
    if(!(e.key in days)) return;
    e.preventDefault();
    calendarSelect(shift(calendarDay,days[e.key]),true);
  };
  byId('calSnapshot').textContent='资料截至 '+(calendarData.checkedAt || calendarAsOf)+' · 有确切时刻的事件按北京时间展示';
  const coverage=byId('calCoverage');
  for(const item of calendarData.coverage || []) {
    const line=node('p',null,'cal-source');
    line.append(node('b',item.source),document.createTextNode(' · '+[item.checked && ('核查 '+item.checked),item.count!=null && ('收录 '+item.count+' 项'),item.scope,item.note].filter(Boolean).join(' · ')));
    coverage.append(line);
  }
  if(!coverage.childElementCount) coverage.append(node('p','此快照暂无来源覆盖记录。','event-empty'));
  calendarReady=true;
}

function renderCalendarUnlocks(month) {
  const series=calendarData.unlocks;
  const cutoff=calendarCutoff();
  let observed='', amount=null;
  for(const [day,changes] of Object.entries(series?.snapshots || {})) {
    if(day>cutoff) break;
    observed=day;
    if(Object.hasOwn(changes,month)) amount=changes[month];
  }
  const summary=byId('calUnlocks');
  const forecast=observed && month>=observed.slice(0,7);
  summary.replaceChildren(node('span',forecast?'A 股本月预计解禁市值':'A 股本月解禁市值'));
  if(amount==null) {
    const message=observed?'该月暂无数据':byId('calAsKnown').checked?'截至所选日暂无快照':'暂无快照';
    summary.append(node('small',message));
    return;
  }
  const value=(amount/1e10).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2});
  summary.append(node('strong',value+' 亿元'),node('small','截至 '+observed),calendarSource(series));
}

function renderCalendarMonth(days) {
  const month=calendarDay.slice(0,7), start=month+'-01';
  const offset=(new Date(stamp(start)).getUTCDay()+6)%7;
  const first=shift(start,-offset);
  const nextMonth=calendarMonthShift(start,1);
  const length=(stamp(nextMonth)-stamp(start))/dayMs;
  const slots=Math.ceil((length+offset)/7)*7;
  const buttons=[];
  for(let i=0;i<slots;i++) {
    const day=shift(first,i), rows=days.get(day) || [];
    const button=node('button',null,day.slice(0,7)===month?'':'outside');
    button.dataset.calDay=day;
    button.tabIndex=day===calendarDay?0:-1;
    button.setAttribute('aria-pressed',String(day===calendarDay));
    const count=rows.length?rows.length+' 项':'';
    const heading=node('span',String(+day.slice(8)),'cal-date-num');
    if(count) heading.append(node('small',count));
    button.append(heading);
    const highlights=calendarHighlights(rows);
    for(const row of highlights) button.append(node('span',row.title,'cal-excerpt '+calendarStatusClass(row.status)));
    const label=[day,count || '无收录事件',...highlights.map(r=>r.title)].join(' · ');
    button.title=label;
    button.setAttribute('aria-label',label);
    buttons.push(button);
  }
  byId('calMonth').textContent=month.slice(0,4)+' 年 '+Number(month.slice(5))+' 月';
  renderCalendarUnlocks(month);
  byId('calGrid').replaceChildren(...buttons);
}

function renderEventCalendar() {
  if(!calendarReady) initializeCalendar();
  const filters=calendarFilters.map(([id,key])=>[key,byId(id).value]).filter(([,value])=>value);
  const days=new Map(), undated=[];
  for(const stored of calendarRows) {
    const row=calendarVersion(stored);
    if(!row) continue;
    if(filters.some(([key,value])=>!calendarValues(row,key).includes(value))) continue;
    if(!row.day) {
      undated.push(row);
      continue;
    }
    if(!days.has(row.day)) days.set(row.day,[]);
    days.get(row.day).push(row);
  }
  byId('calDate').value=calendarDay;
  renderCalendarMonth(days);
  const selected=days.get(calendarDay) || [];
  byId('calDayTitle').textContent='当日事件 · '+selected.length+' 项';
  byId('calDayEvents').replaceChildren(...(selected.length?calendarEntries(selected):[node('p','当日没有符合筛选条件的已收录事件。','event-empty')]));
  const end=shift(calendarDay,Number(byId('calAgendaDays').value)-1), sections=[];
  let count=0;
  for(const [day,rows] of [...days].sort(([a],[b])=>a.localeCompare(b))) {
    if(day<calendarDay || day>end) continue;
    count+=rows.length;
    const section=node('section',null,'cal-agenda-day');
    section.append(node('h3',day+' '+weekdayFormat.format(new Date(stamp(day)))),...calendarEntries(rows,true));
    sections.push(section);
  }
  byId('calAgendaRange').textContent=calendarDay+' 至 '+end+' · '+count+' 项';
  byId('calAgenda').replaceChildren(...(sections.length?sections:[node('p','此区间没有符合筛选条件的已收录事件。','event-empty')]));
  byId('calUndated').closest('section').hidden=undated.length===0;
  byId('calUndatedCount').textContent='日期待定 · '+undated.length+' 项';
  byId('calUndatedList').replaceChildren(...(undated.length?undated.map(row=>calendarEntry(row)):[node('p','当前筛选范围内没有日期待定的事项。','event-empty')]));
}

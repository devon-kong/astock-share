import fs from 'node:fs';
import path from 'node:path';
import {createHash,randomUUID} from 'node:crypto';
import {visibleJobMessage} from '../notify.ts';
import {LegacyData} from './legacy/db.ts';
import type {ServiceContext} from '../service.ts';

const defaults={pre:'写一份盘前简报：回顾上一交易日的指数、成交与宽度，列出今日已知日程、待验证问题和资料缺口。',post:'写一份盘后简报：按指数、成交、市场宽度与资金披露解释当日事实，区分观察与推断，列出数据缺口。'};
const sha=(s:string)=>createHash('sha256').update(s).digest('hex');
const mkdir=(d:string)=>fs.mkdirSync(d,{recursive:true,mode:0o700});
const once=(f:string,s:string)=>fs.writeFileSync(f,s,{flag:'wx',mode:0o600});
function text(x:unknown){if(typeof x!=='string'||!x.trim()||x.length>100000) throw Error('invalid text'); return x;}
export function briefFacts(ctx:ServiceContext,period:'pre'|'post',date:string,now=new Date()){
  const local=new Date(now.getTime()+8*3600000).toISOString();
  if(!/^\d{4}-\d\d-\d\d$/.test(date)||new Date(date).toISOString().slice(0,10)!==date||date>local.slice(0,10)||
    (period==='post'&&date===local.slice(0,10)&&local.slice(11,16)<'15:00')) throw Error('invalid cutoff');
  const prev=new Date(Date.parse(date)-86400000).toISOString().slice(0,10),cutoff=period==='pre'?prev:date;
  const asOf=new Date(Math.min(now.getTime(),Date.parse(`${date}T${period==='pre'?'09:15:00':'23:59:59'}+08:00`))).toISOString();
  const d=new LegacyData(ctx);
  try {
    const session=d.all("SELECT session FROM calendar_day WHERE calendar_code='SSE' AND day=?",[date])[0]?.session;
    if(session==='closed'||session==='not_launched') throw Error('not a session');
    if(!session)d.gap('目标日日历尚未归档，交易状态待核实');
    const row=d.all("SELECT day FROM calendar_day WHERE calendar_code='SSE' AND session IN ('full','half') AND day<=? ORDER BY day DESC LIMIT 1",[cutoff])[0];
    const close_day=String(row?.day??'')||null;
    if(period==='post'&&close_day!==date) d.gap('没有目标日的收盘记录；以下为最近归档交易日');
    const query=(table:string,sql:string,args:string[])=>{const rows=d.all(sql,args,table); if(!rows.length)d.gap(table+' 无可用记录');return rows;};
    const stamp=" AND julianday(s.fetched_at)<=julianday(?)";
    const indexes=query('指数','SELECT index_id,close_points,previous_close_points,s.snapshot_id,s.provider,s.fetched_at FROM index_daily i JOIN source_snapshot s USING(snapshot_id) WHERE trade_date=?'+stamp+' ORDER BY index_id',[close_day??'',asOf]);
    const breadth=query('成交/宽度',"SELECT scope_id,metric,value,status,s.snapshot_id,s.provider,s.fetched_at FROM market_daily m JOIN source_snapshot s USING(snapshot_id) WHERE trade_date=? AND scope_id IN ('SSE_A','SZSE_A','BSE_TOTAL')"+stamp+" ORDER BY scope_id,metric",[close_day??'',asOf]);
    for(const scope of ['SSE_A','SZSE_A','BSE_TOTAL']) {
      if(!['up_count','down_count','flat_count'].every(k=>breadth.some(r=>r.scope_id===scope && r.metric===k && r.value!=null))) d.gap(`${scope} 涨跌平家数不全`);
    }
    const flows=query('融资披露','SELECT scope_id,net_minor,s.snapshot_id,s.provider,s.fetched_at FROM margin_flow_daily m JOIN source_snapshot s USING(snapshot_id) WHERE trade_date=?'+stamp+' ORDER BY scope_id',[close_day??'',asOf]);
    const events=query('已知日程',`WITH known AS (SELECT event_key,payload,row_number() OVER(PARTITION BY event_key ORDER BY observed DESC) n FROM event_calendar_revision WHERE known_day<=? AND julianday(observed)<=julianday(?)) SELECT event_key,json_extract(payload,'$.title') title FROM known WHERE n=1 AND json_extract(payload,'$.day')=? ORDER BY event_key LIMIT 50`,[date,asOf,date]);
    const pre=period==='pre', label=pre?'盘前提醒':'收盘摘要';
    const expected={job:pre?'shortline_premarket':'close_digest',title:`${label} ${date}`,link:pre?'/shortline':'/daily-review'};
    let notification=null;
    try {
      // The close job falls back to today's title even when its review session is unknown.
      const sessionLine=new RegExp(`^复盘日 ${date}(?:\\(|$)`);
      notification=visibleJobMessage(ctx.dataRoot,expected,Date.parse(`${date}T${pre?'00:00:00':'15:00:00'}+08:00`),Date.parse(asOf),
        lines=>pre || sessionLine.test(lines[0]??''));
    } catch { /* fail closed without disclosing other inbox records or errors */ }
    if(!notification)d.gap(`截至简报时点没有可核实的${label}；仅列可用市场库事实`);
    return {period,date,close_day,as_of:asOf,notification,indexes,breadth,flows,events,gaps:d.gaps,units:'指数点；成交额、市值及融资金额为人民币分，家数为家。flows 为融资披露，不是新浪逐股资金估算；如附收盘摘要，其中的板块资金是另列的供应商口径，不能验证收盘价或资金金额。不使用截至简报时点之后抓取的数据；事后补录的历史值不回填本包。'};
  }finally{d.close();}
}
export function prepareBrief(ctx:ServiceContext,body:Record<string,unknown>){
  const {period,date}=body;if((period!=='pre'&&period!=='post')||typeof date!=='string')throw Error('invalid brief');
  const facts=briefFacts(ctx,period,date),root=path.join(ctx.dataRoot,'agent-briefs'),templates=path.join(root,'templates');mkdir(templates);
  const file=path.join(templates,period+'.md');try{once(file,defaults[period]);}catch(e){if((e as NodeJS.ErrnoException).code!=='EEXIST')throw e;}
  const template=text(body.template??fs.readFileSync(file,'utf8')),run_id=randomUUID(),dir=path.join(root,'runs',run_id);
  const packet={version:1,run_id,created_at:new Date().toISOString(),facts,template,template_version:sha(template),template_source:body.template===undefined?'default':'override'};
  mkdir(dir); once(path.join(dir,'packet.json'),JSON.stringify(packet,null,2));return packet;
}
export function finishBrief(ctx:ServiceContext,body:Record<string,unknown>){
  const {run_id}=body;if(typeof run_id!=='string'||!/^\w{8}-[0-9a-f-]{27}$/.test(run_id)) throw Error('invalid run');
  const dir=path.join(ctx.dataRoot,'agent-briefs','runs',run_id),packet=fs.readFileSync(path.join(dir,'packet.json'),'utf8');
  const interpretation=text(body.interpretation);once(path.join(dir,'interpretation.json'),JSON.stringify({run_id,created_at:new Date().toISOString(),packet_sha256:sha(packet),origin:'external-agent',interpretation},null,2));return {run_id,archived:true};
}

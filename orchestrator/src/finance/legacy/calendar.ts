import { LegacyData, chinaDay, choice, dayParam, num, obj, readJson, shiftDay, text, validDay } from "./db.ts";
import { safeUrl } from "./market.ts";
import { ServiceError, type ServiceContext } from "../../service.ts";

const str = (v: unknown) => text(v) ?? "";
const strs = (v: unknown): string[] => Array.isArray(v) ? v.filter((x):x is string=>typeof x === "string") : [];
function parsed(v: unknown) { try { return obj(JSON.parse(String(v))); } catch { return {}; } }
const ENTRY_SQL = "SELECT event_key,event_group,calendar_date,kind,issuer,content FROM event_calendar_entry";
const HISTORY_SQL = "SELECT event_key,observed,known_day,source,payload FROM event_calendar_revision";
const historyOrder = " ORDER BY event_key,observed";
function calendarRows(d: LegacyData, previewDay?: string) {
  const full = () => ({ entries: d.all(ENTRY_SQL,[],"大事日历条目"), history: d.all(HISTORY_SQL+historyOrder,[],"大事日历修订"), wanted: null });
  if (!previewDay) return full();
  // A candidate can have been moved onto/off the selected date. Search all
  // revisions (and the materialized entry's fallback date), then load complete
  // histories only for those keys. JSON predicates are evaluated by SQLite;
  // unrelated payloads never cross into JS or get parsed/materialized there.
  const entryKeys = d.all(`SELECT event_key FROM event_calendar_entry WHERE calendar_date=? OR
    CASE WHEN json_valid(content) THEN json_extract(content,'$.day')=? ELSE 0 END`,[previewDay,previewDay],"大事日历条目");
  const revisionKeys = d.all(`SELECT DISTINCT event_key FROM event_calendar_revision WHERE
    CASE WHEN json_valid(payload) THEN json_extract(payload,'$.day')=? ELSE 0 END`,[previewDay],"大事日历修订");
  const wanted = [...new Set([...entryKeys,...revisionKeys].map(row=>String(row.event_key)))];
  if (!wanted.length) return {entries:[],history:[],wanted};
  // Keep the existing complete path on exceptional large previews rather than
  // truncate a day's events or exceed SQLite's parameter limit.
  if (wanted.length > 500) return full();
  const where = (keys: string[]) => ` WHERE event_key IN (${keys.map(()=>"?").join(",")})`;
  const entries = d.all(ENTRY_SQL+where(wanted),wanted,"大事日历条目");
  const history = d.all(HISTORY_SQL+where(wanted)+historyOrder,wanted,"大事日历修订");
  const existing = new Set(wanted);
  const linked = [...new Set([...entries.map(r=>parsed(r.content)),...history.map(r=>parsed(r.payload))]
    .map(p=>String(p.linked ?? "")).filter(k=>k && !existing.has(k)))];
  if (linked.length > 500) return full();
  // Supersession depends on the first visible revision of the linked event,
  // even if its own date is different or the revision is not yet visible.
  const related = linked.length ? d.all(HISTORY_SQL+where(linked)+historyOrder,linked,"大事日历修订") : [];
  return {entries,history:[...history,...related],wanted};
}
function calendarItems(d: LegacyData, pit: string | null, previewDay?: string) {
  const {entries,history,wanted} = calendarRows(d,previewDay);
  type Revision = {p:ReturnType<typeof parsed>;available_from:string|null;observed:string;known_day:string;source:string};
  const versions=new Map<string,Revision[]>();
  for (const r of history) {
    const k=String(r.event_key), p=parsed(r.payload);
    if (str(p.url).includes("blsmon1.bls.gov/")) continue;
    const a=versions.get(k) ?? [];
    const known=str(r.known_day || p.known), ts=new Date(str(r.observed));
    const observedDay=Number.isFinite(+ts) ? chinaDay(ts) : str(r.observed).slice(0,10);
    const fallback=a.length ? [known,observedDay].sort().at(-1) : p.precision === "local-date" && known === p.localDate && validDay(known) ? [shiftDay(known,1),observedDay].filter(Boolean).sort()[0] : known;
    const available_from=text(fallback);
    a.push({p,available_from,observed:str(r.observed),known_day:known,source:str(r.source)});
    versions.set(k,a);
  }
  const entryBy = new Map(entries.map(e=>[String(e.event_key),e]));
  const keys = wanted ?? (pit ? [...new Set([...entryBy.keys(),...versions.keys()])] : [...entryBy.keys()]);
  return keys.flatMap(k=>{
    const e=entryBy.get(k), content=parsed(e?.content);
    const all=versions.get(k) ?? [];
    const accessible=pit ? all.filter(r=>r.available_from && r.available_from <= pit) : all;
    const last=accessible.at(-1);
    const entryAvailable=text(content.availableFrom ?? content.known);
    if (pit && (!last && (!entryAvailable || entryAvailable > pit || all.length))) return [];
    // A materialized row may include later enrichments even when its base revision is old.
    const useCurrent=!pit || (!all.length && entryAvailable && entryAvailable <= pit);
    const p=useCurrent ? content : last?.p ?? content;
    const related=String(p.linked ?? "");
    const linkedFirst=versions.get(related)?.[0]?.available_from;
    if (str(p.url).includes("blsmon1.bls.gov/") || (pit && ((linkedFirst && linkedFirst<=pit) || (!linkedFirst && str(p.supersededOn) && str(p.supersededOn)<=pit)))) return [];
    const date=p.day ?? (useCurrent ? e?.calendar_date : null);
    const facts=strs(p.facts), english=[...new Set([...strs(p.english_notes),...strs(p.englishNotes),...facts.filter(s=>/[a-z]{4} [a-z]{3}/i.test(s) && !/[\u3400-\u9fff]/.test(s))])];
    const source = str(p.source ?? p.collection ?? last?.source);
    return [{ event_key:k,event_group:str(p.group ?? (useCurrent ? e?.event_group : null)),date:validDay(date) ? date : null,time:/^\d{2}:\d{2}$/.test(str(p.time)) ? str(p.time) : null,
      title:str(p.title),country:str(p.country),topic:str(p.topic),kind:str(p.kind ?? (useCurrent ? e?.kind : null)),issuer:str(p.issuer ?? (useCurrent ? e?.issuer : null)),status:str(p.status),industries:strs(p.industries),
      facts,english_notes:english,impact:text(p.impact),next:text(p.next),source,url:safeUrl(p.url),available_from:useCurrent ? entryAvailable ?? last?.available_from ?? null : last?.available_from ?? null,
      revisions:accessible.map(({p,observed,known_day,source})=>({observed,known_day,source,summary:strs(p.facts)[0] ?? str(p.title)})),
      collection:str(p.collection ?? last?.source ?? source),
    }];
  }).sort((a,b)=>(a.date ?? "9999").localeCompare(b.date ?? "9999") || (a.time ?? "99").localeCompare(b.time ?? "99") || a.event_key.localeCompare(b.event_key));
}

export function calendarPreview(d: LegacyData, day: string) {
  const rows=calendarItems(d,day,day).filter(r=>r.date===day);
  return {calendar_day_count:rows.length,calendar_top3:rows.slice(0,3).map(({event_key,title,country,topic,time,status,url})=>({event_key,title,country,topic,time,status,url}))};
}

export function macroCalendar(ctx: ServiceContext,q: Record<string,string>) {
  const pit=dayParam(q.pit_day), mode=choice(q.mode,["month","upcoming"] as const,"month");
  if (q.month && (!/^\d{4}-\d{2}$/.test(q.month) || !validDay(`${q.month}-01`))) throw new ServiceError("bad_request","月份须为 YYYY-MM");
  const d=new LegacyData(ctx);
  try {
    const metadata=new Map(d.all("SELECT key,value FROM event_calendar_meta",[],"大事日历元数据").map(r=>[String(r.key),text(r.value)]));
    const rawAsOf=metadata.get("asOf") ?? null;
    const asOf=pit && rawAsOf && rawAsOf>pit ? null : rawAsOf;
    const checked=metadata.get("checkedAt") ?? null;
    const policy=metadata.get("policyHistory") ?? null;
    const anchor=pit ?? (validDay(rawAsOf) ? rawAsOf : chinaDay());
    const month=q.month || anchor.slice(0,7);
    const rows=calendarItems(d,pit);
    if (!rows.length && d.available && !pit) d.gap("官方大事日历没有可读条目");
    const distinct=(v:string[])=>[...new Set(v.filter(Boolean))].sort((a,b)=>a.localeCompare(b,"zh-CN"));
    const filters={countries:distinct(rows.map(r=>r.country)),topics:distinct(rows.map(r=>r.topic)),industries:distinct(rows.flatMap(r=>r.industries))};
    const selected=rows.filter(r=>(!q.country || r.country === q.country) && (!q.topic || r.topic === q.topic) && (!q.industry || r.industries.includes(q.industry))).map(({collection:_,...r})=>r);
    const month_days: Record<string,typeof selected>={};
    for (const r of selected) if (r.date?.startsWith(`${month}-`)) (month_days[r.date] ??= []).push(r);
    const upcoming=(n: number)=>selected.filter(r=>r.date && r.date>=anchor && r.date<shiftDay(anchor,n));
    let snapshot_date: string|null=null, amount_yi:number|null=null;
    if (d.unlocksExists) try {
      const snapshots=obj(readJson(d.paths.unlocks));
      // Each dated record is a delta: absence means unchanged, explicit null withdraws the amount.
      for (const date of Object.keys(snapshots).filter(k=>validDay(k) && (!pit || k<=pit)).sort()) {
        const delta=obj(snapshots[date]);
        if (Object.hasOwn(delta,month)) {
          const minor=num(delta[month]);
          amount_yi=minor === null ? null : minor/1e10;
        }
        snapshot_date=date;
      }
    } catch { d.gap("解禁快照无法读取"); }
    if (amount_yi === null) d.gap("所选月份缺少可见的解禁快照");
    const checks=d.all("SELECT source,checked,note FROM event_calendar_check ORDER BY source",[],"日历来源覆盖");
    const count=new Map<string,number>();
    for(const r of rows) count.set(r.collection,(count.get(r.collection) ?? 0)+1);
    const coverage=checks.filter(r=>!pit || str(r.checked).slice(0,10)<=pit).map(r=>({source:str(r.source),checked:text(r.checked),count:count.get(str(r.source)) ?? 0,note:str(r.note)}));
    const sessions=d.days();
    return { meta:d.meta(pit,sessions.filter(x=>x<=anchor).at(-1) ?? null,sessions),month,pit_day:pit,
      calendar_meta:{as_of:asOf,checked_at:!pit || !checked || checked.slice(0,10)<=pit ? checked : null,policy_history:!pit || !policy || policy<=pit ? policy : null},
      unlock_banner:{month,amount_yi,is_forecast:snapshot_date !== null && month>=snapshot_date.slice(0,7),snapshot_date,note:amount_yi === null ? "所选月份没有可见的存档金额" : "全 A 股限售解禁金额；当月及未来为快照估算，不是实际减持。"},
      filters,month_days:mode === "month" ? month_days : {},upcoming_7d:upcoming(7),upcoming_30d:upcoming(30),tbd_items:selected.filter(r=>!r.date),coverage };
  } finally { d.close(); }
}

"""Collect, version and export evidence-backed calendar events independently of market prices."""
import argparse
from bisect import bisect_left, bisect_right
from .locking import exclusive
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timezone, timedelta
import json
from zoneinfo import ZoneInfo
from requests import RequestException

from .calendar_us_briefs import enrich_us_row
from .calendar_cn_verified import verified_cn_row
from .calendar_cn_orders import enrich_order
from .calendar_unlocks import unlock_payload, update_unlocks
from .sources import ROOT
from .pipeline import connect_db, write_csv

PARTS = ('history','policy','schedules','register','international','domestic','fx','cn-archive','unlocks')

SCHEMA = """
CREATE TABLE IF NOT EXISTS event_calendar_revision (
    event_key TEXT NOT NULL, observed TEXT NOT NULL, known_day TEXT NOT NULL,
    source TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(event_key, observed)
);
CREATE TABLE IF NOT EXISTS event_calendar_check (
    source TEXT PRIMARY KEY, checked TEXT, attempted TEXT NOT NULL, note TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS event_calendar_entry (
    event_key TEXT PRIMARY KEY, event_group TEXT NOT NULL, calendar_date TEXT, kind TEXT NOT NULL,
    issuer TEXT NOT NULL, content TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS event_calendar_entry_by_day ON event_calendar_entry(calendar_date);
CREATE TABLE IF NOT EXISTS event_calendar_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def save_batch(db, source, rows, error, observed, as_of, checked_at=None, cached=False):
    rows=list(rows)
    # Removal from a freshly checked timetable is evidence that the old date
    # needs review. Only the organiser can confirm cancellation or a new date.
    timetables={'美联储会议日历','国家统计局发布日程','美国经济分析局发布日程','美国众议院委员会议程',
                '美国劳工统计局发布日程','美国参议院委员会议程'}
    if source in timetables and not error and not cached and rows:
        incoming={r['id'] for r in rows}
        old=db.execute("SELECT payload FROM event_calendar_revision AS r WHERE source=? AND observed="
                       "(SELECT max(observed) FROM event_calendar_revision WHERE event_key=r.event_key)",(source,))
        for (data,) in old:
            prev=json.loads(data)
            if (prev['id'] not in incoming and prev['status'] in ('初步计划','已排期') and
                    as_of.isoformat()<=prev['day']<=(as_of+timedelta(days=90)).isoformat()):
                rows.append(dict(prev,status='原日期待复核',known=as_of.isoformat(),
                                 next='本次官方日程未再列出原安排，等待主办方确认日期或取消。'))
    with db:
        for row in rows:
            if row['known'] and row['known']>as_of.isoformat():
                continue
            last=db.execute('SELECT payload FROM event_calendar_revision WHERE event_key=? ORDER BY observed DESC LIMIT 1',
                            (row['id'],)).fetchone()
            if last:
                previous=json.loads(last[0])
                if {k:v for k,v in previous.items() if k!='known'}=={k:v for k,v in row.items() if k!='known'}:
                    if row['id'].startswith('h-'):
                        db.execute('UPDATE event_calendar_revision SET source=? WHERE event_key=? AND source<>?',
                                   (source,row['id'],source))
                    continue
            data=json.dumps(row,sort_keys=True,ensure_ascii=False)
            if not last or last[0]!=data:
                if row['id'].startswith('h-') and last and previous['url']==row['url'] and previous['known']==row['known']:
                    db.execute('UPDATE event_calendar_revision SET payload=? WHERE event_key=? AND observed=(SELECT MAX(observed) FROM event_calendar_revision WHERE event_key=?)',
                               (data,row['id'],row['id']))
                    continue
                db.execute('INSERT INTO event_calendar_revision VALUES(?,?,?,?,?)',
                           (row['id'],observed,row['known'] or as_of.isoformat(),source,data))
        checked=None if error or cached else (checked_at or observed)
        if not error and cached:
            error='按本地原文快照重放，联网核查日期以最近成功记录为准。'
        db.execute('INSERT INTO event_calendar_check VALUES(?,?,?,?) ON CONFLICT(source) DO UPDATE SET '
                   'checked=coalesce(excluded.checked,event_calendar_check.checked),attempted=excluded.attempted,note=excluded.note',
                   (source,checked,observed,error))


def coverage_scope(source):
    if source.startswith('USTR 新闻档案'):
        return '该年新闻目录可见条目；筛选贸易议题并核查正文涉及中国。'
    if source in ('美国贸易代表办公室','美国商务部 BIS','美国财政部 OFAC','美国财政部投资安全','美国外国投资审查','美国总统文件'):
        return '联邦公报以机构和议题检索，自 2015 年回补；增量复核最近 90 天。'
    if source=='逐条核实的官方原文':
        return '按条核对的官方文件和委员会预告；共用政策编号连接各节点。'
    if '历史' in source:
        return '按适用年份、议题与可取得的原文回补；不同年份的条数不能视作同口径频率。'
    if '正式发布' in source or '书面证词' in source or '初值' in source:
        return '优先复核最近 7 天已公开的结果材料。'
    return ''


def payload(db, fallback):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='event_calendar_revision'").fetchone():
        return dict(asOf=fallback,rows=[],coverage=[],unlocks=unlock_payload(fallback))
    stamp=db.execute("SELECT value FROM event_calendar_meta WHERE key='asOf'").fetchone()
    as_of=stamp[0] if stamp else fallback
    latest={}
    owners={}
    versions=defaultdict(list)
    for key,observed,owner,data in db.execute('SELECT event_key,observed,source,payload FROM event_calendar_revision ORDER BY observed,event_key'):
        row=json.loads(data)
        row=enrich_us_row(row) if row['country']=='美国' else enrich_order(verified_cn_row(row))
        if 'blsmon1.bls.gov/' in row['url']:
            continue
        observed_day=datetime.fromisoformat(observed).astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat()
        if key in latest:
            prev=latest[key]
            versions[key].append(prev)
            # A changed schedule or an explanation added later must not leak backwards.
            row['availableFrom']=max(row['known'],observed_day)
        else:
            row['availableFrom']=row['known']
            if row.get('precision')=='local-date' and row['known']==row['localDate'] and row['known']:
                # A date-only US release can fall on either of two Beijing dates.
                # For historical cutoffs, use the later day unless already observed.
                conservative=date.fromordinal(date.fromisoformat(row['known']).toordinal()+1).isoformat()
                row['availableFrom']=min(conservative,observed_day)
        latest[key]=row
        owners[key]=owner
    for key,row in list(latest.items()):
        related=row.get('linked','')
        if related and related in latest:
            live=latest[related]
            live['brief']=dict(known=row['known'],title=row['title'],facts=row['facts'],
                               impact=row['impact'],next=row['next'],url=row['url'],issuer=row['issuer'])
            if not live.get('industries'):
                live['industries']=row['industries']
            if live['known']<=row['known']:
                del latest[key]
            else:
                row['supersededOn']=live['known']
    curated_urls={r['url'].rstrip('/').replace('://www.', '://') for k,r in latest.items() if k.startswith('brief-')}
    history_results={(r['url'].rstrip('/'),r['localDate']):r for k,r in latest.items() if k.startswith('h-')}
    for key,row in latest.items():
        original=history_results.get((row['url'].rstrip('/'),row['localDate']))
        if key.endswith('-result') and original:
            original['group']=row['group']
    history={(r['url'].rstrip('/'),r['localDate']) for k,r in latest.items() if k.startswith('h-')}
    has_sessions=db.execute("SELECT 1 FROM sqlite_master WHERE name='calendar_day'").fetchone()
    sessions=[r[0] for r in db.execute("SELECT day FROM calendar_day WHERE calendar_code='SSE' AND session IN ('full','half') ORDER BY day")] if has_sessions else []
    session_days=set(sessions)
    rows=[]
    count=Counter()
    for key,row in latest.items():
        if not key.startswith('brief-') and not key.startswith('h-') and row['url'].rstrip('/').replace('://www.', '://') in curated_urls:
            continue
        if (key.startswith(('cn-','intl-')) or key.endswith('-result')) and (row['url'].rstrip('/'),row['localDate']) in history:
            continue
        if versions[key]:
            row['revisions']=versions[key]
        if row['issuer']=='美联储' and row['status']=='已发布' and '声明' in row['title']:
            decision=latest.get('fomc-'+row['localDate']+'-decision')
            if decision:
                row['group']=decision['group']
                decision['result']={k:row[k] for k in ('known','facts','url','issuer')}
        matched=latest.get(row['group']+'-result') or latest.get(row['group']+'-vintage-result')
        if matched and key!=matched['id'] and row['kind'] in ('政策声明','数据发布') and not row.get('result'):
            row['result']={k:matched[k] for k in ('known','facts','url','issuer')}
        if not row.get('reaction') and not key.startswith('h-') and row['day'] and row['precision']!='local-date' and row['status'] in ('已发布','已公布','材料已公开'):
            day=row['day']
            close={'2016-01-04':'13:33','2016-01-07':'09:58'}.get(day,'15:00')
            if row['time'] or day not in session_days:
                i=bisect_right(sessions,day) if row['time']>=close else bisect_left(sessions,day)
                if i<len(sessions):
                    row['reaction']=sessions[i]
        count[owners[key]]+=1
        row['collection']=owners[key]
        rows.append(row)
    # Attach the most recent actual reading only to the immediately upcoming
    # release. Later releases will have a different previous observation.
    series=defaultdict(list)
    for row in rows:
        if row['id'].startswith(('bls-','bea-')):
            series['-'.join(row['id'].split('-')[:2])].append(row)
    for observations in series.values():
        observed=[r for r in observations if r['status']=='已公布' and r['day']<=as_of]
        future=[r for r in observations if r['kind']=='数据发布' and r['day']>=as_of]
        if observed and future:
            previous=max(observed,key=lambda r:r['localDate'])
            following=min(future,key=lambda r:r['localDate'])
            if following['localDate']>previous['localDate']:
                following['baseline']={k:previous[k] for k in ('known','url','facts','day')}
    coverage=[dict(source=s,checked=c or '',count=count[s],note=n,scope=coverage_scope(s)) for s,c,n in db.execute(
        'SELECT source,checked,note FROM event_calendar_check ORDER BY source')]
    checked_at=db.execute("SELECT value FROM event_calendar_meta WHERE key='checkedAt'").fetchone()
    return dict(asOf=as_of,checkedAt=checked_at[0] if checked_at else '',rows=rows,coverage=coverage,
                unlocks=unlock_payload(as_of))


@contextmanager
def calendar_lock():
    # Multiple manual/scheduled refreshes share cache pointers, revisions and HTML.
    directory=ROOT/'data/raw'
    directory.mkdir(parents=True,exist_ok=True)
    with (directory/'.calendar-update.lock').open('a') as handle:
        exclusive(handle.fileno())
        yield

def update(as_of,refresh=False,backfill=False,parts=PARTS, render_html=True):
    from .report import render
    with calendar_lock(), connect_db(ROOT/'data/market.sqlite') as db:
        db.execute('PRAGMA busy_timeout=30000')
        db.executescript(SCHEMA)
        prior=db.execute("SELECT value FROM event_calendar_meta WHERE key='asOf'").fetchone()
        if prior and prior[0]>as_of.isoformat():
            raise ValueError('更新日期早于当前日历快照，不能覆盖现行日程')
        if 'unlocks' in parts:
            try:
                update_unlocks(as_of,refresh)
            except (RequestException, ValueError, KeyError) as exc:
                if set(parts) == {'unlocks'}:
                    raise
                print(f'A 股解禁市值更新失败，沿用已有快照：{exc}',flush=True)
        if 'history' in parts:
            from .calendar_history import history_rows
            history=defaultdict(list)
            for row in history_rows(db):
                owner=row['source']
                if owner=='美国贸易代表办公室':
                    owner+='（原有公告）'
                history[owner].append(row)
            # These are derived rows rebuilt from an authoritative local full snapshot.
            # Extraction corrections on unchanged originals are retrospective.
            present={r['id'] for rows in history.values() for r in rows}
            stale=[(key,) for (key,) in db.execute("SELECT DISTINCT event_key FROM event_calendar_revision WHERE event_key LIKE 'h-%'") if key not in present]
            db.executemany('DELETE FROM event_calendar_revision WHERE event_key=?',stale)
            for source,rows in history.items():
                save_batch(db,source,rows,'',datetime.now(timezone.utc).isoformat(),as_of)
        batches=[]
        if 'policy' in parts:
            from .calendar_policy import policy_batches
            batches.append(policy_batches(as_of,refresh,backfill or not db.execute(
                "SELECT 1 FROM event_calendar_meta WHERE key='policyHistory'").fetchone()))
        if 'schedules' in parts:
            from .calendar_feeds import feed_batches
            batches.append(feed_batches(as_of,refresh))
        if 'register' in parts:
            from .calendar_register import register_batches
            batches.append(register_batches(as_of,refresh))
        if 'domestic' in parts:
            from .calendar_cn_extra import extra_batches
            batches.append(extra_batches(as_of,refresh))
        if 'cn-archive' in parts:
            from .calendar_cn_archive import cn_archive_batches, TRADE_ARCHIVE
            historic=backfill or not db.execute("SELECT 1 FROM event_calendar_check WHERE source=?",(TRADE_ARCHIVE,)).fetchone()
            batches.append(cn_archive_batches(as_of,refresh,historic))
        if 'fx' in parts:
            from .calendar_fx import fx_batches
            batches.append(fx_batches(as_of,refresh))
        if 'international' in parts:
            from .calendar_international import international_batches
            historic=backfill or not db.execute("SELECT 1 FROM event_calendar_check WHERE source='USTR 新闻档案 2015' AND checked IS NOT NULL").fetchone()
            batches.append(international_batches(as_of,refresh,historic))
        policy_ok=True
        for batch in batches:
            for source,rows,error in batch:
                rows=list(rows)
                print(f'{source}  {len(rows)}  {error}',flush=True)
                save_batch(db,source,rows,error or '',datetime.now(timezone.utc).isoformat(),as_of,
                           cached=not refresh)
                if error and source in ('美国贸易代表办公室','美国商务部 BIS','美国财政部 OFAC','美国财政部投资安全','美国外国投资审查','美国总统文件'):
                    policy_ok=False
        db.execute("INSERT OR REPLACE INTO event_calendar_meta VALUES('asOf',?)",(as_of.isoformat(),))
        if 'policy' in parts and policy_ok:
            db.execute("INSERT OR REPLACE INTO event_calendar_meta VALUES('policyHistory',?)",(as_of.isoformat(),))
        clock=datetime.now(ZoneInfo('Asia/Shanghai'))
        if clock.date()==as_of:
            db.execute("INSERT OR REPLACE INTO event_calendar_meta VALUES('checkedAt',?)",
                       (clock.strftime('%Y-%m-%d %H:%M'),))
        db.commit()
        data=payload(db,as_of.isoformat())
        current=[row for row in data['rows'] if not row.get('supersededOn') or row['supersededOn']>data['asOf']]
        # Replace the derived view in one transaction so SQL users see the same
        # clauses and evidence as the rendered calendar, including verified addenda.
        with db:
            db.execute('DELETE FROM event_calendar_entry')
            db.executemany('INSERT INTO event_calendar_entry VALUES(?,?,?,?,?,?)',
                           [(row['id'],row['group'],row['day'] or None,row['kind'],row['issuer'],
                             json.dumps(row,ensure_ascii=False)) for row in current])
        totals=defaultdict(Counter)
        for row in current:
            year=(row['localDate'] or row['known'] or '')[:4]
            bucket=totals[row['collection'],year]
            bucket['nodes']+=1
            if row.get('quality','已提取')!='待补充' and row['facts']:
                bucket['detailed']+=1
        write_csv(ROOT/'output/calendar-source-coverage.csv',
                  ['来源','收录年份','日历节点','有要点','待补充','最近成功检查','复核说明','采集边界'],
                  [(s,y,c['nodes'],c['detailed'],c['nodes']-c['detailed'],info['checked'],info['note'],info['scope'])
                   for info in data['coverage'] for s in [info['source']]
                   for y,c in ([(year,n) for (src,year),n in sorted(totals.items()) if src==s] or [('',Counter())])])
        if render_html:
            render(calendar_only=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description='更新大事日历并重建离线看板')
    parser.add_argument('--as-of',type=date.fromisoformat,default=datetime.now(ZoneInfo('Asia/Shanghai')).date())
    parser.add_argument('--backfill',action='store_true',help='联邦公报从 2015 年重新扫描')
    parser.add_argument('--cached',action='store_true',help='优先重放已归档来源')
    parser.add_argument('--parts',nargs='+',choices=PARTS,default=PARTS)
    parser.add_argument('--no-render',action='store_true')
    args=parser.parse_args()
    update(args.as_of,not args.cached,args.backfill,args.parts,not args.no_render)

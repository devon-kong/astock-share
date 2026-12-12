"""Reconcile open review gaps with committed facts, under the existing market sync lease."""
import argparse
from contextlib import closing
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

CN = ZoneInfo("Asia/Shanghai")
SCHEMA = """
CREATE TABLE IF NOT EXISTS gap(
 day TEXT, family TEXT, scope TEXT, entity TEXT, metric TEXT, definition TEXT,
 reason TEXT NOT NULL, detail TEXT, evidence TEXT, first_seen TEXT, due_at TEXT,
 PRIMARY KEY(day,family,scope,entity,metric,definition)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS attempt(
 day TEXT, family TEXT, tries INTEGER, last_at TEXT, next_at TEXT, error TEXT,
 PRIMARY KEY(day,family)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS scan(full_at TEXT, through TEXT);
"""
# Unsupported histories remain visible until the matching writer can prove coverage.
AUTO = ('market_daily','breadth','stock_flow','margin_flow','margin_balance','index_valuation','shortline_facts')


def reconcile(queue, rows, start, end, stamp, full=False):
    """Only retire keys after a complete fresh audit. Exceptions roll back the whole scan."""
    with queue:
        queue.execute("CREATE TEMP TABLE IF NOT EXISTS found AS SELECT * FROM gap WHERE 0")
        queue.execute("CREATE INDEX IF NOT EXISTS temp.found_keys ON found(day,family,scope,entity,metric,definition)")
        queue.execute("DELETE FROM found")
        n = 0
        for r in rows:
            n += 1
            if r.status in ('valid','not_applicable'):
                continue
            queue.execute("INSERT INTO found VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
                r.trade_date, r.group, r.scope or '', r.entity or '', r.metric, r.definition or '',
                r.status, r.detail, str(getattr(r,'snapshot_id',None) or getattr(r,'source','') or ''),
                stamp, str(r.due_at or '')))
        if not n:
            raise ValueError("检查没有返回任何应有键")
        queue.execute("""INSERT INTO gap SELECT * FROM found WHERE 1
            ON CONFLICT DO UPDATE SET reason=excluded.reason, detail=excluded.detail,
            due_at=excluded.due_at, evidence=excluded.evidence""")
        queue.execute("""DELETE FROM gap WHERE day BETWEEN ? AND ? AND
            NOT EXISTS (SELECT 1 FROM found f WHERE (f.day,f.family,f.scope,f.entity,f.metric,f.definition) =
            (gap.day,gap.family,gap.scope,gap.entity,gap.metric,gap.definition))""", (start,end))
        queue.execute("DELETE FROM attempt WHERE (day,family) NOT IN (SELECT day,family FROM gap)")
        if full:
            queue.execute("DELETE FROM scan")
            queue.execute("INSERT INTO scan VALUES (?,?)",(stamp,end))


def pick(queue, through, now):
    """Bound network work per run. Reserve a separate slot for historical failures."""
    recent = (date.fromisoformat(through)-timedelta(days=7)).isoformat()
    for op, limit in [('>=',2),('<',1)]:
        yield from queue.execute(f"""SELECT day,family,coalesce(tries,0) FROM gap LEFT JOIN attempt USING(day,family)
            WHERE day<=? AND day {op} ? AND reason!='not_due' AND (next_at IS NULL OR next_at<=?)
              AND family IN ({','.join('?' for _ in AUTO)})
              AND (family!='stock_flow' OR reason='missing_row')
              AND (family NOT IN ('breadth','stock_flow') OR day>=?)
            GROUP BY day,family ORDER BY coalesce(last_at,''), day DESC,
               CASE family WHEN 'market_daily' THEN 0 WHEN 'breadth' THEN 1 ELSE 2 END, family LIMIT ?""",
            (through,recent,now.isoformat(),*AUTO,recent,limit)).fetchall()


def retry(path, day, family):
    from .pipeline import connect_db, get_markets
    from .sources import ROOT
    if path.resolve() != (ROOT/'data/market.sqlite').resolve():
        raise ValueError("重试目标与市场根不一致")
    if family in ('margin_balance','index_valuation'):
        from .margin_valuation import backfill
        backfill(path, day, day)
    elif family == 'shortline_facts':
        from .review_facts import sync_recent
        sync_recent(path, day, limit=1)
    else:
        with closing(connect_db(path)) as db, db:
            if family == 'market_daily':
                get_markets(db, {day}, 3, True)
            elif family == 'breadth':
                from .daily_breadth import ingest
                ingest(db, day)
            elif family == 'stock_flow':
                from .money_flow import refresh
                refresh(db, day, day)
            elif family == 'margin_flow':
                from .money_flow import financing
                financing(db, day, day, True)


def maintain(path: Path, through: str, repair: bool, now: datetime, shortline_root=None):
    from .review_quality import audit
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
        first = db.execute("SELECT min(day) FROM calendar_day WHERE calendar_code='SSE' AND session IN ('full','half')").fetchone()[0]
        if not first or through < first or through > now.date().isoformat():
            raise ValueError('检查范围缺少已收盘交易日历')
    target = path.parent/'.vra-sync'/'review-gaps.sqlite'
    target.parent.mkdir(exist_ok=True)
    stamp = now.isoformat()
    with closing(sqlite3.connect(target)) as q:
        q.executescript(SCHEMA)
        prior = q.execute("SELECT full_at,through FROM scan").fetchone()
        full = not prior or now-datetime.fromisoformat(prior[0]) >= timedelta(days=7)
        recent = max(first,(date.fromisoformat(through)-timedelta(days=7)).isoformat())
        start = first if full else min(recent,prior[1])
        def check(a,b,wide=False):
            reconcile(q,audit(path,a,b,as_of=now,shortline_root=shortline_root),a,b,stamp,wide)
        check(start,through,full)
        if not full:
            with q:
                q.execute("UPDATE scan SET through=max(through,?)",(through,))
        attempts = []
        if repair:
            for day, family, tries in list(pick(q,through,now)):
                if day < start:
                    check(day,day)
                    if not q.execute("SELECT 1 FROM gap WHERE day=? AND family=? AND reason!='not_due'",(day,family)).fetchone():
                        continue
                error = None
                try:
                    retry(path,day,family)
                except Exception as exc:
                    error = type(exc).__name__ + ': ' + str(exc)[:180]
                with q:
                    q.execute("INSERT OR REPLACE INTO attempt VALUES (?,?,?,?,?,?)",(
                        day,family,tries+1,stamp,(now+timedelta(hours=min(48,2**min(tries,6)))).isoformat(),error))
                check(day,day)
                attempts.append([day,family,error])
        pending, due, backlog = q.execute("""SELECT count(*) FILTER(WHERE reason='not_due'),
            count(*) FILTER(WHERE reason!='not_due' AND day=?),
            count(*) FILTER(WHERE reason!='not_due' AND day<?) FROM gap WHERE day<=?""",(through,through,through)).fetchone()
        counts = dict(q.execute("SELECT family,count(*) FROM gap WHERE day=? AND reason!='not_due' GROUP BY family",(through,)))
        print(json.dumps(dict(day=through,full_scan=full,waiting=pending,due=due,by_group=counts,
                              historical_open=backlog,attempts=attempts),ensure_ascii=False))
        return 1 if due or any(e for _,_,e in attempts) else 0


if __name__ == '__main__':
    from .sources import ROOT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--through',required=True)
    parser.add_argument('--retry',action='store_true')
    parser.add_argument('--shortline-root',type=Path)
    args = parser.parse_args()
    raise SystemExit(maintain(ROOT/'data/market.sqlite',args.through,args.retry,datetime.now(CN),args.shortline_root))

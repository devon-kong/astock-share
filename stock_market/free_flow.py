"""Publish verified historical Sina sessions from local, public source captures.

No network requests. The normal range writer expects an isolated market copy.
"""
from __future__ import annotations

import argparse
import json
import re
from hashlib import file_digest
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path

from . import objects
from .free_sina_capture import page_url, read_page, rows_from
from .money_flow import NET_COLUMNS, TOTAL_COLUMNS, VENUES, aggregate, board_for
from .pipeline import open_market_writer, snapshot
from .sina_incremental import HISTORY
from .sources import ROOT, Snapshot

FIRST, LAST = "2015-01-01", "2024-12-31"
PROOF = "Sina-history-roster"
FIELDS = NET_COLUMNS + TOTAL_COLUMNS


def archive_captures(root, db, source, seen=None):
    """Validate and pack pages before exposing pointers, including on interrupted replay."""
    seen = set() if seen is None else seen
    added = 0
    with closing(objects.writer(root)) as store:
        for receipt in sorted((source / 'receipts').glob('*/*.json')):
            if receipt in seen:
                continue
            record = json.loads(receipt.read_bytes())
            symbol = receipt.parent.name
            url = page_url(symbol, int(receipt.stem))
            body = read_page(source, record, url)
            digest = record['sha256']
            if any(FIRST <= r['opendate'] <= LAST for r in rows_from(body)):
                path = f'data/raw/{HISTORY}/{digest}.raw'
                with store:
                    objects.put(store, path, body)
                with db:
                    before = db.total_changes
                    snapshot(db, Snapshot(HISTORY, url, path, digest, record['fetched_at']))
                    added += db.total_changes - before
            seen.add(receipt)
    return added


def attach_inputs(db, history, roster):
    db.execute("ATTACH ? AS observations", (history.resolve().as_uri() + '?mode=ro',))
    db.execute("ATTACH ? AS members", (roster.resolve().as_uri() + '?mode=ro',))
    db.executescript("""
        CREATE TABLE IF NOT EXISTS free_flow_coverage(
          trade_date TEXT NOT NULL, scope_id TEXT NOT NULL, listed INTEGER NOT NULL,
          active INTEGER NOT NULL, matched INTEGER NOT NULL, absent INTEGER NOT NULL,
          price_differences INTEGER NOT NULL, empty_trades INTEGER NOT NULL,
          exceptions INTEGER NOT NULL, verification TEXT NOT NULL, ready INTEGER NOT NULL,
          artifact_sha256 TEXT NOT NULL,
          price_out_of_range INTEGER, observed_minor INTEGER,
          official_turnover_minor INTEGER, independently_traded_minor INTEGER,
          PRIMARY KEY(trade_date,scope_id)
        ) WITHOUT ROWID;
        CREATE TEMP VIEW session_rows AS SELECT h.*, h.snapshot_id sid
          FROM observations.history h WHERE status IN ('matched','price_difference','suspended');
    """)
    cols = {row[1] for row in db.execute("PRAGMA table_info(free_flow_coverage)")}
    for col in ('price_out_of_range', 'observed_minor', 'official_turnover_minor', 'independently_traded_minor'):
        if col not in cols:
            db.execute(f"ALTER TABLE free_flow_coverage ADD COLUMN {col} INTEGER")
    if db.execute("""SELECT 1 FROM observations.page p LEFT JOIN source_snapshot s
      ON s.snapshot_id=p.sid AND s.raw_path=p.raw_path AND s.source_url=p.source_url
      AND s.sha256=p.digest AND s.provider=? WHERE s.snapshot_id IS NULL LIMIT 1""",(HISTORY,)).fetchone():
        raise ValueError('新浪原件指针不一致')


def daily_proof(db, day, scopes):
    """Use the roster independently of the money-flow feed, including suspended names."""
    coverage = {s: (verified, listed, active) for s,verified,listed,active in db.execute(
        """SELECT scope_id,verified,listed_count,traded_count FROM members.coverage
           WHERE trade_date=?""", (day,))}
    if coverage.keys() != scopes or not all(x[0] for x in coverage.values()):
        return None, 'unverified_roster'
    roster = {s: [] for s in sorted(scopes)}
    halted, first_day, traded = [], [], Counter()
    for sym, scope, trading, close, ret, first, industry_day in db.execute(
            """SELECT symbol,scope_id,traded,close_minor,return_pct,list_date,industry_as_of
               FROM members.roster WHERE trade_date=? ORDER BY symbol""", (day,)):
        if (scope not in scopes or not re.fullmatch(r'(sh|sz|bj)[0-9]{6}', sym)
                or VENUES[sym[:2]] != scope or first > day or (industry_day or '') > day):
            raise ValueError(f"{day} {sym} 名册越界")
        if trading == 0:
            halted.append(sym)
        elif trading == 1 and close and close > 0:
            traded[scope] += 1
            if first == day:
                first_day.append(sym)
        else:
            return None, 'unknown_status_or_close'
        if (not trading or first == day) and ret is not None:
            raise ValueError(f"{day} {sym} 非可比股票有收益率")
        roster[scope].append(sym)
    counts = {s: n for s, n in db.execute(
        "SELECT scope_id,value FROM market_daily WHERE trade_date=? AND metric='listed_count'", (day,))}
    for s, (_, listed, active) in coverage.items():
        if not active or listed != len(roster[s]) or traded[s] != active or counts.get(s) != listed:
            return None, 'roster_count_conflict'
    refs = set()
    for path, digest in db.execute("SELECT path,sha256 FROM observations.evidence WHERE trade_date=?", (day,)):
        if Path(path).name == 'ashare_pit.duckdb':
            path = 'data/raw/breadth/ashare_pit.duckdb'
        name = objects.relative(ROOT, path)
        if not name.startswith('data/raw/') or not re.fullmatch('[0-9a-f]{64}', digest):
            raise ValueError('历史名册原件不属于市场归档')
        refs.add((name, digest))
    if not refs:
        return None, 'missing_proof'
    return dict(trade_date=day, roster=roster, halted=halted, first=first_day,
                refs=sorted(refs), traded=dict(traded)), None


def save_day(db, store, proof):
    day = proof['trade_date']
    packed = json.dumps(proof,sort_keys=True,separators=(',',':')).encode()
    digest = sha256(packed).hexdigest()
    path = f'data/raw/{PROOF}/{digest}.raw'
    stamp = datetime.now(timezone.utc).isoformat(timespec='seconds')
    with store:
        objects.put(store, path, packed)
    sid = snapshot(db, Snapshot(PROOF, f'local:verified-roster/{day}', path, digest, stamp))
    # Preserve actual Sina zero observations on verified suspensions only.
    sides = [f'{b}_{"in" if positive else "out"}_minor'
             for positive in (True,False) for b in ('super','large','small','retail')]
    detail = [f'CASE WHEN {amount}=abs({net}) THEN max({sign}{net},0) END'
              for sign in ('','-') for amount, net in zip(TOTAL_COLUMNS,NET_COLUMNS[1:])]
    columns = ','.join(FIELDS+sides)
    db.execute(f"""INSERT INTO stock_money_flow_daily
        (symbol,trade_date,scope_id,board,industry,snapshot_id,return_pct,{columns})
        SELECT symbol,?,scope_id,board_for(symbol),coalesce(nullif(trim(industry),''),'未分类'),
        sid,return_pct,{','.join(FIELDS+detail)} FROM session_rows WHERE trade_date=? AND sid IS NOT NULL""", (day,day))
    aggregate(db, day, day, observed_only=True)
    counts = dict(db.execute("""SELECT scope_id,traded_count FROM market_money_flow_daily
                            WHERE dimension='market' AND trade_date=?""", (day,)))
    if counts != proof['traded']:
        raise ValueError(f'{day} 分所交易数不符')
    differences = Counter(dict(db.execute("""SELECT scope_id,sum(close_minor<>trade_minor)
        FROM session_rows WHERE trade_date=? AND traded=1 GROUP BY scope_id""",(day,))))
    counts['ALL_A'] = sum(counts.values())
    differences['ALL_A'] = sum(differences.values())
    db.executemany("""INSERT INTO sina_flow_quality VALUES(?,?,?,?,0,0,0,0,?,?)""",
                   [(day,s,n,differences[s],sid,stamp) for s,n in counts.items()])
    return counts['ALL_A']


def publish(root, history, roster, start, end, report):
    if not FIRST <= start <= end <= LAST:
        raise ValueError('仅补 2015–2024 年缺失的资金交易日')
    date.fromisoformat(start)
    date.fromisoformat(end)
    from .pit_snapshot import verify, RELEASE_SHA, RELEASE_BYTES
    verify(root/'data/raw/breadth/ashare_pit.duckdb', RELEASE_BYTES, RELEASE_SHA)
    with closing(open_market_writer(root/'data/market.sqlite')) as db, closing(objects.writer(root)) as store:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA cache_size=-196608')
        db.execute('PRAGMA temp_store=MEMORY')
        db.create_function('board_for',1,board_for,deterministic=True)
        attach_inputs(db, history, roster)
        with history.open('rb') as stream:
            artifact = file_digest(stream, 'sha256').hexdigest()
        with db:
            db.execute("""INSERT INTO free_flow_coverage(
              trade_date,scope_id,listed,active,matched,absent,price_differences,
              empty_trades,exceptions,verification,ready,artifact_sha256,
              price_out_of_range,observed_minor,official_turnover_minor,independently_traded_minor
            )
            SELECT trade_date,scope_id,listed,active,matched,absent,price_differences,
                empty_trades,exceptions,verification,ready,?,
                price_out_of_range,observed_minor,official_turnover_minor,independently_traded_minor
            FROM observations.reconciliation
            WHERE trade_date BETWEEN ? AND ?
            ON CONFLICT(trade_date,scope_id) DO UPDATE SET
              listed=excluded.listed,active=excluded.active,matched=excluded.matched,
              absent=excluded.absent,price_differences=excluded.price_differences,
              empty_trades=excluded.empty_trades,exceptions=excluded.exceptions,
              verification=excluded.verification,ready=excluded.ready,
              artifact_sha256=excluded.artifact_sha256,
              price_out_of_range=excluded.price_out_of_range,
              observed_minor=excluded.observed_minor,
              official_turnover_minor=excluded.official_turnover_minor,
              independently_traded_minor=excluded.independently_traded_minor
            WHERE artifact_sha256<>excluded.artifact_sha256""",(artifact,start,end))
        days = [d for d, in db.execute("""SELECT day FROM calendar_day WHERE calendar_code='SSE'
            AND session IN ('full','half') AND day BETWEEN ? AND ? ORDER BY day DESC""",(start,end))]
        if not days:
            raise ValueError('无可核验日历')
        checked = set()
        result = Counter()
        for i,day in enumerate(days):
            with db:
                db.execute('BEGIN IMMEDIATE')
                if any(db.execute(f'SELECT 1 FROM {table} WHERE trade_date=? LIMIT 1', (day,)).fetchone()
                       for table in ('stock_money_flow_daily','market_money_flow_daily','sina_flow_quality')):
                    result['existing'] += 1
                    continue
                scopes = {VENUES[code] for code,exchange in (('sh','SSE'),('sz','SZSE'),('bj','BSE'))
                          if db.execute("SELECT 1 FROM calendar_day WHERE calendar_code=? AND day=? AND session IN ('full','half')",
                                        (exchange,day)).fetchone()}
                readiness = dict(db.execute("SELECT scope_id,ready FROM free_flow_coverage WHERE trade_date=?",(day,)))
                if readiness.keys() != scopes:
                    raise ValueError(f"{day} 缺分所对账")
                bad = [s for s in sorted(scopes) if not readiness[s]]
                proof, status = (None, 'incomplete') if bad else daily_proof(db, day, scopes)
                if proof:
                    for path,digest in proof['refs']:
                        if (path,digest) in checked:
                            continue
                        if path.endswith('/ashare_pit.duckdb'):
                            if digest != RELEASE_SHA:
                                raise ValueError('PIT 版本不符')
                        elif sha256(objects.lookup(root,path)).hexdigest()!=digest:
                            raise ValueError(f'{day} 原件不符 {path}')
                        checked.add((path,digest))
                    result['traded'] += save_day(db,store,proof)
                    status = 'published'
            result[status] += 1
            print(json.dumps([day,status,bad]),file=report,flush=True)
            if i%50==0:
                print(day,dict(result),flush=True)
        return result

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True,help='隔离市场副本')
    parser.add_argument('--captures',type=Path,required=True)
    parser.add_argument('--roster',type=Path,required=True)
    parser.add_argument('--out',type=Path,required=True)
    args = parser.parse_args()
    root = args.root.resolve()
    if root == ROOT.resolve():
        parser.error('请指定独立的市场副本')
    from .free_observations import build
    market = root/'data/market.sqlite'
    with closing(open_market_writer(market)) as db:
        archive_captures(root, db, args.captures)
    build(args.out,market,args.captures/'stage.sqlite',args.roster)
    from .free_public import pack_external, export_names
    import sqlite3
    with closing(sqlite3.connect(args.out)) as db:
        pack_external(root,db,args.roster.parent,'evidence','path','free-roster')
    with args.out.with_suffix('.jsonl').open('x') as report:
        print(dict(publish(root,args.out,args.roster,FIRST,LAST,report)))
    with closing(open_market_writer(market)) as db:
        export_names(root,args.out,db)


if __name__ == '__main__':
    main()

"""Recheck archived Sina amounts against dated Eastmoney prices and verified trading status."""
import argparse
from collections import defaultdict
from contextlib import closing
from functools import lru_cache
from datetime import date
import gzip
import json
import sqlite3

import duckdb

from .bse_breadth_source import checked_file, jsonp
from .flow_quality import audit_day
from .hs_breadth_source import MANIFEST, checked
from .pipeline import open_market_writer
from .pit_snapshot import verify, RELEASE_BYTES, RELEASE_SHA
from .sina_incremental import read_record, universe_evidence
from .sources import ROOT, Snapshot, from_cny, atomic_bytes


def suspensions(raw):
    # The Eastmoney halt interface can return a later event for the same ticker.
    # Supplement only with explicit dated zero-trading-status bars, never a missing quote.
    result = defaultdict(set)
    ref = json.loads(MANIFEST.read_bytes())['baostock']
    bundle = json.loads(gzip.decompress(checked(Snapshot(**ref))))
    for code, series in bundle['bars'].items():
        for day,security,_,_,volume,amount,status,_ in series:
            if code == security and status == '0' and not float(volume or 0) and not float(amount or 0):
                result[day].add(code.replace('.',''))
    pit = raw/'breadth/ashare_pit.duckdb'
    verify(pit, RELEASE_BYTES, RELEASE_SHA)
    with duckdb.connect(str(pit),read_only=True) as db:
        for day,security in db.execute("""SELECT cast(trade_date AS varchar),security_id FROM bars
                WHERE tradestatus=0 AND coalesce(volume,0)=0 AND coalesce(amount,0)=0""").fetchall():
            _,scope,code = security.split(':')
            if scope in ('SSE','SZSE'):
                result[day].add(('sh' if scope=='SSE' else 'sz')+code)
    return result,ref


@lru_cache(maxsize=2)
def bse_bars(path, digest):
    report = json.loads(checked_file(path,digest))
    days = defaultdict(dict)
    for code,(_,p,h) in report['bars'].items():
        data = json.loads(checked_file(p,h))['data']
        if not data:
            continue
        if data['code']!=code:
            raise ValueError('北交所日线代码不符')
        for line in data['klines']:
            d,_,_,_,_,volume,amount,*_ = line.split(',')
            if int(volume)>0:
                if 'bj'+code in days[d]:
                    raise ValueError('北交所日线有重复')
                days[d]['bj'+code] = from_cny(amount)
    return days,report['exchange_daily']


def bse_halts(db,day,expected):
    rec = db.execute("""SELECT raw_path,sha256 FROM market_daily JOIN source_snapshot USING(snapshot_id)
        WHERE scope_id='BSE_TOTAL' AND trade_date=? AND metric='up_count'
          AND provider='BSE-breadth-reconciliation'""",(day,)).fetchone()
    if not rec:
        return set(),None
    days,official = bse_bars(*rec)
    bars = days[day]
    listed = {s for s in expected if s.startswith('bj')}
    _,path,digest = official[day]
    rows = {r['xxzrlx']:r for r in jsonp(checked_file(path,digest)) if r['rq']==day.replace('-','')}
    row = rows['2']
    if (len(listed)!=row['gpgsjs'] or not bars.keys()<=listed or len(bars)!=row['hqcjzs']
            or sum(bars.values())!=from_cny(row['hqcjje'])):
        raise ValueError('北交所日线与交易所当日挂牌、成交数或金额不符')
    return listed-bars.keys(),list(rec)


def replay(start,end,acquire=False):
    raw = ROOT/'data/raw'
    halted,bao = suspensions(raw)
    # Bounded directory-local cache avoids re-parsing each multi-day response for every session.
    @lru_cache(maxsize=6000)
    def decode(record):
        rows = json.loads(read_record(vars(record)))
        by_day = {r['opendate']:r for r in rows}
        if len(by_day)!=len(rows):
            raise ValueError('新浪历史日期重复')
        return by_day
    def read_dated(record,day):
        return decode(record)[day]
    failed = []
    with closing(open_market_writer(ROOT/'data/market.sqlite')) as db:
        days = [d for d, in db.execute("""SELECT DISTINCT trade_date FROM stock_money_flow_daily
                WHERE trade_date BETWEEN ? AND ? ORDER BY 1 DESC""",(start,end))]
        if not days:
            raise ValueError('范围内无已归档资金')
        for day in days:
            if db.execute("SELECT count(*) FROM sina_flow_quality WHERE trade_date=?",(day,)).fetchone()[0]==4:
                continue
            try:
                try:
                    expected,quotes,refs = universe_evidence(db,raw,day,acquire=acquire)
                except (FileNotFoundError,ValueError):
                    from .flow_evidence import fallback_evidence
                    expected,quotes,refs = fallback_evidence(db,raw,day,bse_halts=bse_halts)
                bj,bse_ref = bse_halts(db,day,expected)
                extra = {s for s in (halted[day]|bj) if s in expected and expected[s][0]}
                if extra:
                    expected.update({s:(False,None) for s in extra})
                with db:
                    result = audit_day(db,raw,day,(expected,quotes,refs),read_dated=read_dated)
                    if extra:
                        evidence = dict(day=day,halted=sorted(extra),bao=bao,pit_sha256=RELEASE_SHA,bse=bse_ref)
                        atomic_bytes(raw/'Sina-moneyflow'/(day+'-verified-halts.json'),
                                     json.dumps(evidence,sort_keys=True).encode(),durable=True)
                        db.execute("UPDATE sina_flow_quality SET source_through=max(source_through,?) WHERE trade_date=?",
                                   (bao['fetched'],day))
                print(day,result['price_compared'],flush=True)
            except (OSError,ValueError,KeyError,sqlite3.Error) as exc:
                failed.append(day)
                print(day,'FAIL',str(exc)[:140],flush=True)
    return bool(failed)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('--start','--end'):
        parser.add_argument(arg,required=True,type=date.fromisoformat)
    parser.add_argument('--acquire',action='store_true')
    args = parser.parse_args()
    raise SystemExit(int(replay(args.start.isoformat(),args.end.isoformat(),args.acquire)))

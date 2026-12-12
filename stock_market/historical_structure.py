"""Recompute historical review distributions from verified PIT and Shenzhen daily files."""
import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from decimal import Decimal
from hashlib import file_digest
from io import BytesIO
import json
from pathlib import Path
import warnings
from zipfile import BadZipFile

import duckdb
import openpyxl

from .breadth import RELEASE_SHA
from .daily_breadth import acquire_block_trades, read_record, shanghai_block_amount
from .daily_structure import summarize
from .exchange_replay import reader
from .hs_breadth_source import SZSE_HEADER, number
from .sources import ROOT, atomic_bytes

OUTPUT = ROOT/'data/raw/historical-structure'


def official_shenzhen(args):
    day, source, listed, amount, listing_dates = args
    try:
        with warnings.catch_warnings():
            warnings.filterwarnings('ignore', 'Workbook contains no default style')
            book = openpyxl.load_workbook(BytesIO(read_record(source)), read_only=True)
    except (OSError, ValueError, BadZipFile) as exc:
        return day, None, None, str(exc)
    try:
        sheet = book.active
        sheet.reset_dimensions()
        rows = iter(sheet.values)
        header = next(rows)
        columns = [header.index(k) for k in SZSE_HEADER]
        seen, active, total, excluded = set(), {}, Decimal(0), Decimal(0)
        for row in rows:
            date, code, name, prior, close, volume, turnover = (row[i] for i in columns)
            if date != day or not isinstance(code, str) or len(code) != 6 or not code.isdigit():
                raise ValueError(f'{day} 深交所逐股表日期或代码异常')
            if not code.startswith(('00', '30')):
                continue
            ticker = code+'.SZ'
            if ticker in seen or ticker not in listing_dates:
                raise ValueError(f'{day} 深交所逐股证券重复或未识别 {ticker}')
            seen.add(ticker)
            traded, cny = number(volume), number(turnover)
            if traded is None or cny is None or traded < 0 or cny < 0 or bool(traded) != bool(cny):
                raise ValueError(f'{day} 深交所逐股成交无效 {ticker}')
            cny *= 10000
            total += cny
            if traded and not name.startswith('N') and listing_dates[ticker] != day:
                now, base = number(close), number(prior)
                if now is not None and base is not None and min(now, base) > 0:
                    active[ticker] = (100*(now/base-1), cny)
                    continue
            excluded += cny
        if len(seen) != listed or abs(total*100-amount) > listed*10000:
            raise ValueError(f'{day} 深交所逐股数量或成交额与官方日报不符')
        return day, active, excluded, None
    except (ValueError, KeyError, StopIteration) as exc:
        return day, None, None, str(exc)
    finally:
        book.close()


def run(start, end, *, apply=False, block_archive=None):
    database, source = ROOT/'data/market.sqlite', ROOT/'data/raw/breadth/ashare_pit.duckdb'
    with source.open('rb') as stream:
        digest = file_digest(stream,'sha256').hexdigest()
    if digest != RELEASE_SHA:
        raise ValueError('PIT 个股行情与固定发布版摘要不符')
    inputs, anchors = {}, defaultdict(dict)
    with closing(reader(database)) as db:
        for day, scope, market, listed, up, down, flat, amount, path, raw_sha in db.execute("""
            SELECT b.trade_date,b.scope_id,r.exchange,b.listed_count,b.up_count,b.down_count,b.flat_count,
                   m.value,s.raw_path,s.sha256
            FROM market_breadth_daily b JOIN market_scope r USING(scope_id)
            JOIN market_daily m ON b.trade_date=m.trade_date AND b.scope_id=m.scope_id AND m.metric='turnover'
            JOIN market_daily u ON b.trade_date=u.trade_date AND b.scope_id=u.scope_id AND u.metric='up_count'
            JOIN source_snapshot s ON u.snapshot_id=s.snapshot_id
            WHERE b.scope_id IN ('SSE_A','SZSE_A') AND b.trade_date BETWEEN ? AND ?
              AND b.comparable_count IS NOT NULL AND m.value>0
              AND (b.scope_id='SSE_A' OR s.provider='SZSE-security-daily')""", (start,end)):
            anchors[day][scope] = dict(listed_count=listed,up_count=up,down_count=down,flat_count=flat,turnover=amount)
            if market == 'SZSE':
                inputs[day] = dict(path=path,digest=raw_sha)
    with duckdb.connect(str(source),read_only=True) as pit:
        pit.execute("""CREATE TEMP VIEW active AS SELECT b.security_id,b.trade_date,s.exchange,s.symbol,s.list_date,
               CASE WHEN b.tradestatus=1 AND b.volume>0 AND b.trade_date>s.list_date AND isfinite(pctChg)
                    THEN pctChg END AS ret,b.amount
            FROM bars b JOIN security_master s USING(security_id)
            WHERE b.adjustflag='3' AND (s.list_date IS NULL OR b.trade_date>=s.list_date)
              AND (s.delist_date IS NULL OR b.trade_date<=s.delist_date)
              AND NOT (symbol='302132' AND trade_date BETWEEN DATE '2025-01-01' AND DATE '2025-02-16')
              AND NOT (symbol='300114' AND trade_date>=DATE '2025-02-17')
              AND ((s.exchange='SSE' AND regexp_full_match(symbol, '6[0-9]{5}')) OR
                   (s.exchange='SZSE' AND regexp_full_match(symbol, '[03][0-9]{5}')))""")
        mismatch = []
        for day, up, down, flat in pit.execute("""SELECT CAST(trade_date AS VARCHAR),count_if(ret>0),
                count_if(ret<0),count_if(ret=0) FROM active WHERE exchange='SZSE'
                AND trade_date BETWEEN ? AND ? GROUP BY trade_date ORDER BY trade_date""", (start,end)).fetchall():
            if day in inputs and 'SSE_A' in anchors[day] and (up,down,flat) != tuple(
                    anchors[day]['SZSE_A'][m] for m in ('up_count','down_count','flat_count')):
                mismatch.append(day)
        if not mismatch:
            return []
        names, shanghai, tags, excluded = defaultdict(dict), defaultdict(dict), {}, defaultdict(Decimal)
        query = pit.execute("""WITH days AS (SELECT x.day,d.snap_date FROM (SELECT unnest(?::DATE[]) AS day) x
                 ASOF LEFT JOIN (SELECT DISTINCT snap_date FROM industry) d ON x.day>=d.snap_date)
            SELECT CAST(a.trade_date AS VARCHAR),a.exchange,a.symbol,CAST(a.list_date AS VARCHAR),
                    a.ret,a.amount,CAST(d.snap_date AS VARCHAR),i.industry
            FROM active a JOIN days d ON a.trade_date=d.day LEFT JOIN industry i
                 ON a.security_id=i.security_id AND d.snap_date=i.snap_date""", (mismatch,))
        labels = defaultdict(dict)
        while batch := query.fetchmany(20000):
            for day, market, symbol, listed, ret, amount, tag, industry in batch:
                ticker = symbol+'.'+('SH' if market=='SSE' else 'SZ')
                if ticker in labels[day]:
                    raise ValueError(f'{day} 重复历史证券 {ticker}')
                labels[day][ticker] = industry or ''
                tags[day] = tag
                if market == 'SZSE':
                    names[day][ticker] = listed
                elif ret is not None and amount is not None and amount > 0:
                    shanghai[day][ticker] = Decimal(str(ret)), Decimal(str(amount))
                elif amount and amount > 0:
                    excluded[day] += Decimal(str(amount))
    jobs = ((day,inputs[day],anchors[day]['SZSE_A']['listed_count'],anchors[day]['SZSE_A']['turnover'],names[day])
            for day in mismatch)
    output = []
    with ProcessPoolExecutor(6) as pool:
        for day, shenzhen, unclassified, error in pool.map(official_shenzhen,jobs,chunksize=3):
            try:
                if error is not None:
                    raise ValueError(error)
                supplemental, blocks = excluded[day], []
                sh_turnover = anchors[day]['SSE_A']['turnover']
                if block_archive is not None and 100*(sum(x[1] for x in shanghai[day].values()) + supplemental) < Decimal('.995')*sh_turnover:
                    blocks = acquire_block_trades(day, block_archive, persist=apply)
                    supplemental += shanghai_block_amount(blocks, day, labels[day], block_archive)
                b, s = summarize({**shanghai[day],**shenzhen},labels[day],anchors[day],day,
                                 {'SSE_A':supplemental,'SZSE_A':unclassified})
                value = dict(trade_date=day,asOf=tags[day],breadth=b,sectors=s,pit_sha256=digest,szse=inputs[day])
                if blocks:
                    value['shanghai_block_trades'] = blocks
                encoded = (json.dumps(value,ensure_ascii=False,separators=(',',':'))+'\n').encode()
                destination = OUTPUT/(day+'.json')
                changed = not destination.is_file() or destination.read_bytes()!=encoded
                if apply and changed:
                    atomic_bytes(destination,encoded)
                output.append(dict(day=day,issue=None,changed=changed,covered=b['SSE']['covered']+b['SZSE']['covered'],
                                   classified=sum(row[1] for row in s if row[0])))
            except (OSError, ValueError) as exc:
                output.append(dict(day=day,issue=str(exc)))
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start',required=True)
    parser.add_argument('--end',required=True)
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--block-archive',type=Path,help='补足沪市成交额所需的同日大宗原件档案')
    args = parser.parse_args()
    print(json.dumps(run(args.start,args.end,apply=args.apply,
                         block_archive=args.block_archive.resolve() if args.block_archive else None),
                     ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()

"""Reconcile early listed rosters and market breadth with the pinned historical bars."""
import argparse
from contextlib import closing
from decimal import Decimal
from hashlib import file_digest
import json
from pathlib import Path

import duckdb

from .breadth import BREADTH_RELEASE, RELEASE_SHA, insert_missing_count
from .daily_breadth import acquire_block_trades, read_record, shanghai_block_amount
from .exchange_replay import reader
from .pipeline import BREADTH, WARMUP, open_market_writer, snapshot
from .sources import ROOT, Snapshot, archive, parse_sse_daily

END = '2014-12-31'


def historical_rows(pit, dates):
    with duckdb.connect(str(pit), read_only=True) as source:
        return source.execute("""
            WITH sessions AS (SELECT unnest(?::DATE[]) AS day), eligible AS (
                SELECT day,security_id,exchange,list_date,symbol FROM sessions CROSS JOIN security_master
                WHERE list_date IS NOT NULL AND day>=list_date AND (delist_date IS NULL OR day<=delist_date)
                  AND ((exchange='SSE' AND regexp_full_match(symbol, '6[0-9]{5}')) OR
                       (exchange='SZSE' AND regexp_full_match(symbol, '[03][0-9]{5}')))
            ), matched AS (
                SELECT e.*,b.security_id AS actual,b.amount,b.tradestatus,b.volume,b.pctChg,
                    b.tradestatus=1 AND b.volume>0 AND isfinite(b.pctChg) AND day>list_date AS comparable
                FROM eligible e LEFT JOIN bars b ON e.security_id=b.security_id AND e.day=b.trade_date AND b.adjustflag='3'
            ) SELECT CAST(day AS VARCHAR),exchange,count(DISTINCT security_id),count(actual),count(DISTINCT actual),
                  coalesce(sum(amount),0),count(*) FILTER (WHERE comparable AND pctChg>0),
                  count(*) FILTER (WHERE comparable AND pctChg<0), count(*) FILTER (WHERE comparable AND pctChg=0),
                  count(*) FILTER (WHERE tradestatus=0 AND amount=0 AND volume=0),
                  count(*) FILTER (WHERE tradestatus=1 AND NOT coalesce(comparable,false)),list(DISTINCT symbol)
            FROM matched GROUP BY day,exchange ORDER BY 1,2
        """, (dates,)).fetchall()


def compare(db, rows, block_archive=None, *, persist=False):
    results = []
    for day, exchange, roster, bars, distinct, amount, *metrics, symbols in rows:
        scope = exchange+'_A'
        facts = {m: (v, provider, path, digest) for m,v,provider,path,digest in db.execute("""
            SELECT metric,value,provider,raw_path,sha256 FROM market_daily JOIN source_snapshot USING(snapshot_id)
            WHERE trade_date=? AND scope_id=? AND value IS NOT NULL""", (day, scope))}
        official_n = facts.get('listed_count', [None])[0]
        official_amount = facts.get('turnover', [None])[0]
        ratio = amount*100/official_amount if official_amount else None
        blocks = []
        if block_archive is not None and exchange == 'SSE' and ratio is not None and ratio < .995:
            try:
                records = acquire_block_trades(day, block_archive, persist=persist)
                block_amount = shanghai_block_amount(records, day, {code+'.SH' for code in symbols}, block_archive)
                ratio = float((Decimal(str(amount))+block_amount)*100/official_amount)
                blocks = records
            except (OSError, ValueError):
                pass
        if not official_n or roster != official_n or not roster == bars == distinct == sum(metrics):
            reason = 'dated_roster_mismatch'
        elif ratio is None or not .995 <= ratio <= 1.005:
            reason = 'turnover_mismatch'
        elif exchange != 'SSE':
            reason = 'independent_szse_roster_unverified'
        else:
            reason = None
            for metric in ('listed_count', 'turnover'):
                value, provider, path, digest = facts[metric]
                original = read_record({'path': path, 'digest': digest})
                if provider != 'SSE' or parse_sse_daily(original, day).get(scope, {}).get(metric) != value:
                    reason = 'official_anchor_mismatch'
                    break
        actual = {m: facts[m][0] for m in BREADTH if m in facts}
        expected = dict(zip(BREADTH, metrics, strict=True))
        if any(expected[m] != v for m,v in actual.items()):
            reason = 'existing_breadth_conflict'
        results.append(dict(day=day, scope=scope, expected=expected, before=actual, issue=reason, ratio=ratio,
                            official_listed=official_n, roster=roster, bars=bars, unique_bars=distinct,
                            block_trades=blocks))
    return results


def run(*, apply=False, block_archive=None):
    database = ROOT/'data/market.sqlite'
    path = ROOT/'data/raw/breadth/ashare_pit.duckdb'
    with path.open('rb') as stream:
        digest = file_digest(stream, 'sha256').hexdigest()
    if digest != RELEASE_SHA:
        raise ValueError('早期逐股档案摘要与发行版不符')
    with closing(reader(database)) as db:
        days = [day for day, in db.execute("SELECT day FROM calendar_day WHERE calendar_code='SSE' "
            "AND day BETWEEN ? AND ? AND session IN ('full','half') ORDER BY day", (WARMUP, END))]
        if not days:
            raise ValueError('2014 年 12 月缺少已知的沪深交易日日历')
        evidence = historical_rows(path, days)
        if {(r[0], r[1]) for r in evidence} != {(day, market) for day in days for market in ('SSE', 'SZSE')}:
            raise ValueError('逐股档案缺少交易日或交易所')
        before = compare(db, evidence, block_archive, persist=apply)
    if not apply:
        return dict(before=before)

    body = json.dumps({'archive':str(path.relative_to(ROOT)), 'sha256':digest,
                       'coverage':'BaoStock daily stock bars, includes delisted securities'}).encode()
    _, record = archive('breadth', BREADTH_RELEASE, body)
    with closing(open_market_writer(database)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        changes = db.total_changes
        sid = snapshot(db, record)
        for row in compare(db, evidence, block_archive):
            if row['issue'] is not None:
                continue
            note = (f'BaoStock未复权逐股日线，按当日有效挂牌名册逐代码校验，挂牌 {row["roster"]} 只，'
                    f'与上交所A股官方挂牌一致，成交额对账 {row["ratio"]:.4%}，全天停牌与首日单列。')
            for source in row['block_trades']:
                snapshot(db, Snapshot(**source))
                note += f' 加入同日大宗成交 {source["digest"][:12]}。'
            for metric, value in row['expected'].items():
                insert_missing_count(db, row['scope'], row['day'], metric, value, sid, note)
        sql_changes = db.total_changes - changes
    with closing(reader(database)) as db:
        after = compare(db, evidence, block_archive)
    if any(row['issue'] is None and row['before'] != row['expected'] for row in after):
        raise ValueError('早期宽度写后验收失败')
    return dict(before=before, after=after, sql_changes=sql_changes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--block-archive', type=Path, help='用于核对早期成交额的同日大宗成交原件')
    args = parser.parse_args()
    print(json.dumps(run(apply=args.apply, block_archive=args.block_archive.resolve() if args.block_archive else None),
                     ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

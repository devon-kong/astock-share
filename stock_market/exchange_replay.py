"""Verify and replay dated exchange reports from an existing public archive."""
import argparse
from contextlib import closing
from dataclasses import asdict
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

import requests

from .objects import lookup, write_capture
from .pipeline import daily_report_gaps, daily_report_scopes, open_market_writer, save_market_results, snapshot
from .sources import (BSE_DAILY_ENDPOINT, METRICS, SSE_DAILY_ENDPOINT, SZSE_DAILY_ENDPOINT, Snapshot, parse_bse_daily,
                      parse_sse_daily, parse_szse_daily, sse_daily_query, szse_daily_query)


def read_capture(root, provider, endpoint, query=None):
    url = requests.Request('GET', endpoint, params=query).prepare().url
    key = sha256(url.encode()).hexdigest()
    record = Snapshot(**json.loads(lookup(root, f'data/raw/{provider}/{key}.ref')))
    if (record.provider != provider or record.url != url
            or record.path != f'data/raw/{provider}/{record.digest}.raw'
            or datetime.fromisoformat(record.fetched).utcoffset() is None):
        raise ValueError(f'{provider} 原件记录不匹配')
    body = lookup(root, record.path)
    if sha256(body).hexdigest() != record.digest:
        raise ValueError(f'{provider} 原件哈希不符')
    return record, body


def captures(root, exchange, day):

    if exchange == 'SSE':
        record, body = read_capture(root, 'SSE', SSE_DAILY_ENDPOINT, sse_daily_query(day))
        return parse_sse_daily(body, day), [(record, body)]
    if exchange == 'SZSE':
        query = szse_daily_query(day)
        ref, page = read_capture(root, 'SZSE-json', SZSE_DAILY_ENDPOINT+'/data', {'SHOWTYPE': 'JSON', **query})
        record, body = read_capture(root, 'SZSE-day-xlsx', SZSE_DAILY_ENDPOINT, {'SHOWTYPE': 'xlsx', **query})
        return parse_szse_daily(page, body, day), [(record, body), (ref, page)]
    if exchange == 'BSE':
        record, body = read_capture(root, 'BSE', BSE_DAILY_ENDPOINT,
                                {'HQJSRQ': day.replace('-', ''), 'callback': 'marketReport'})
        return {'BSE_TOTAL': parse_bse_daily(body, day)}, [(record, body)]
    raise ValueError(f'未知交易所 {exchange}')


def reader(path):
    return sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)


def compare(db, day, reports):
    output = []
    for exchange, values in reports.items():
        session = db.execute('SELECT session FROM calendar_day WHERE calendar_code=? AND day=?',
                             (exchange, day)).fetchone()
        if session not in (('full',), ('half',)):
            raise ValueError(f'{day} {exchange} 非已登记交易日')
        actual = {(scope, metric): (value, status, path, digest) for scope, metric, value, status, path, digest
                  in db.execute('SELECT m.scope_id,m.metric,m.value,m.status,s.raw_path,s.sha256 '
                                'FROM market_daily m JOIN market_scope r USING(scope_id) '
                                'LEFT JOIN source_snapshot s USING(snapshot_id) '
                                'WHERE r.exchange=? AND m.trade_date=?', (exchange, day))}
        gaps = {(scope, metric): issue for scope, metric, issue in daily_report_gaps(db, exchange, day)}
        for scope in daily_report_scopes(db, exchange, day):
            for metric in METRICS:
                value = values.get(scope, {}).get(metric)
                if value is None or value < 0:
                    raise ValueError(f'{day} {scope} {metric} 原件未给出有效值')
                old = actual.get((scope, metric))
                if old and old[0] is not None and old[0] != value:
                    raise ValueError(f'{day} {scope} {metric} 与存量冲突：{old[0]} / {value}')
                output.append({'day': day, 'scope': scope, 'metric': metric, 'value': value,
                               'actual': old, 'gap': gaps.get((scope, metric))})
    return output


def run(root, source_root, day, exchanges, *, apply=False):
    database = root/'data/market.sqlite'
    records = {venue: captures(source_root, venue, day) for venue in exchanges}
    reports = {venue: values for venue, (values, _) in records.items()}
    with closing(reader(database)) as db:
        before = compare(db, day, reports)
    output = {'before': before, 'sources': [asdict(s) for _, raw in records.values() for s, _ in raw]}
    if not apply:
        return output

    for _, raw in records.values():
        for record, body in raw:
            write_capture(root, root/record.path, body, None, b'')
            if lookup(root, record.path) != body:
                raise ValueError(f'备存原件失败 {record.path}')

    with closing(open_market_writer(database)) as db, db:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        locked_before = compare(db, day, reports)
        gaps = {(row['scope'], row['metric']) for row in locked_before if row['gap']}
        changes = db.total_changes
        for exchange, (values, raw) in records.items():
            for record, _ in raw[1:]:
                snapshot(db, record)
            save_market_results(db, [((exchange, day), values, raw[0][0], None)], only=gaps)
        output['sql_changes'] = db.total_changes - changes
    with closing(reader(database)) as db:
        after = compare(db, day, reports)
    for row in after:
        if row['gap'] is not None:
            raise ValueError(f'写后仍有缺口 {row}')
        _, _, path, digest = row['actual']
        if sha256(lookup(root, path)).hexdigest() != digest:
            raise ValueError(f'写后原件哈希不符 {path}')
    return dict(output, after=after)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True, help='目标市场库根目录')
    parser.add_argument('--archive', type=Path, required=True, help='源市场原件目录')
    parser.add_argument('--date', type=date.fromisoformat, required=True)
    parser.add_argument('--exchange', choices=('SSE', 'SZSE', 'BSE'), action='append', required=True)
    parser.add_argument('--apply', action='store_true', help='将验证过的原件和逐字段事实写入目标库')
    args = parser.parse_args()
    result = run(args.root.resolve(), args.archive.resolve(), args.date.isoformat(), args.exchange, apply=args.apply)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

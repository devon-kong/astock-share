"""Replay original, timestamped Wayback captures of Sina's per-bucket buys and sells.

python -m stock_market.sina_flow_archive --capture --start 2025-01-02 --end 2026-12-01
Without --capture, replay and verify the packaged evidence offline. The Snapshot
uses the local retrieval time. The Wayback UTC capture time is encoded in its URL.
"""
import argparse
import base64
from .locking import exclusive
import gzip
import hashlib
import json
import os
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import exchange_calendars
import requests

from .sources import ROOT, Snapshot, atomic_bytes, from_cny, read_archive

STORE = ROOT / 'data/sina-flow-wayback'
CDX = 'https://web.archive.org/cdx/search/cdx'
HOST = 'vip.stock.finance.sina.com.cn'
API = '/quotes_service/api/json_v2.php/MoneyFlow.'
LIVE = API + 'ssi_ssfx_flzjtj'
HISTORY = API + 'ssl_qsfx_lscjfb'
SHANGHAI = ZoneInfo('Asia/Shanghai')
PROVIDER = 'Sina-moneyflow-close-Wayback'
_connections = threading.local()


def archive_get(url, **kwargs):
    if not hasattr(_connections, 'session'):
        http = requests.Session()
        retry = requests.adapters.Retry(total=2, backoff_factor=0.5, status_forcelist=(429, 502, 503, 504))
        http.mount('https://', requests.adapters.HTTPAdapter(max_retries=retry))
        _connections.session = http
    return _connections.session.get(url, **kwargs)


def symbol_from(url, path):
    parts = urlsplit(url)
    codes = parse_qs(parts.query).get('daima', [])
    if (parts.scheme not in ('http', 'https') or parts.netloc != HOST or parts.path != path
            or len(codes) != 1 or not re.fullmatch(r'(sh|sz)[0-9]{6}', codes[0])):
        raise ValueError(f'证券来源不符 {url}')
    return codes[0]


def closed_session(stamp, calendar):
    local = stamp.astimezone(SHANGHAI)
    day = local.date().isoformat()
    session = calendar.date_to_session(day, direction='previous')
    if str(session.date()) == day:
        if local.time() < time(9, 15):
            session = calendar.previous_session(session)
        elif stamp <= calendar.session_close(session):
            return None
    return str(session.date())


def archive_url(row):
    return f"https://web.archive.org/web/{row['timestamp']}id_/{row['original']}"


def validate_observation(row, observation, body):
    stamp = datetime.strptime(row['timestamp'], '%Y%m%d%H%M%S').replace(tzinfo=timezone.utc)
    if (row['statuscode'] != '200' or observation['url'] != archive_url(row)
            or parsedate_to_datetime(observation['memento']) != stamp
            or datetime.fromisoformat(observation['fetched']) < stamp
            or base64.b32encode(hashlib.sha1(body).digest()).decode() != row['digest']):
        raise ValueError(f'归档校验失败 {row["original"]} {stamp}')
    return stamp


def validate_capture(row, observation, body, calendar):
    symbol = symbol_from(row['original'], LIVE)
    day = closed_session(validate_observation(row, observation, body), calendar)
    if observation.get('date') and closed_session(parsedate_to_datetime(observation['date']), calendar) != day:
        raise ValueError('来源响应日期与归档时刻分属不同交易时段')
    return symbol, day


def confirm_amounts(live, dated):
    cents = from_cny
    if Decimal(live['trade']) != Decimal(dated['trade']) or cents(live['netamount']) != cents(dated['netamount']):
        raise ValueError('收盘价或净额不一致')
    totals, nets = [], []
    for i in range(4):
        buy, sell, amount = (cents(live[f'r{i}' + suffix]) for suffix in ('_in', '_out', ''))
        net = cents(dated[f'r{i}_net'])
        if (min(buy, sell) < 0 or amount < buy + sell or amount != cents(dated[f'r{i}'])
                or buy - sell != net):
            raise ValueError('收盘分档不一致')
        totals.append(amount)
        nets.append(net)
    if not any(totals) or sum(nets) != cents(dated['netamount']):
        raise ValueError('全零或分档净额无法核对')


def stored_bytes(directory, digest, compressed=False):
    if not re.fullmatch(r'[0-9a-f]{64}', digest):
        raise ValueError('原件哈希格式错误')
    content = (directory / (digest + ('.gz' if compressed else '.raw'))).read_bytes()
    data = gzip.decompress(content) if compressed else content
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f'原件 SHA256 不符 {digest}')
    return data


def save_bytes(directory, data, compressed=False):
    digest = hashlib.sha256(data).hexdigest()
    path = directory / (digest + ('.gz' if compressed else '.raw'))
    if not path.exists():
        atomic_bytes(path, gzip.compress(data, mtime=0) if compressed else data)
    return digest


def cdx_rows(data):
    table = json.loads(data)
    return [dict(zip(table[0], row, strict=True)) for row in table[1:]]


def dated_row(data, day):
    matches = [r for r in json.loads(data) if r['opendate'] == day]
    if len(matches) != 1:
        raise ValueError(f'带日期的新浪原表缺少唯一的 {day} 日记录')
    return matches[0]


def iter_verified_archives():
    """Yield (symbol, trade_date, Snapshot-as-dict) after offline source checks."""
    manifest = STORE / 'manifest.json'
    if not manifest.exists():
        return
    calendar = exchange_calendars.get_calendar('XSHG')
    indexes = {}
    for record in json.loads(manifest.read_bytes()):
        index = record['index']
        endpoint = urlsplit(record['index_url'])
        query = parse_qs(endpoint.query)
        if (endpoint._replace(query='', fragment='').geturl() != CDX
                or query.get('url') != [HOST + LIVE + '*']
                or not query['from'][0] <= record['timestamp'][:8] <= query['to'][0]):
            raise ValueError('CDX 证据来源或日期范围不符')
        if index not in indexes:
            rows = cdx_rows(stored_bytes(STORE, index, compressed=True))
            indexes[index] = {(r['timestamp'], r['original']): r for r in rows}
        row = indexes[index][record['timestamp'], record['original']]
        body = stored_bytes(STORE, record['body'])
        symbol, day = validate_capture(row, record['observation'], body, calendar)
        if not day or day != record['day'] or symbol_from(record['history_url'], HISTORY) != symbol:
            raise ValueError('资金快照交易日或证券不符')
        history = stored_bytes(STORE, record['history'], compressed=True)
        confirm_amounts(json.loads(body), dated_row(history, day))
        raw_path = (STORE / (record['body'] + '.raw')).relative_to(ROOT)
        yield symbol, day, vars(Snapshot(PROVIDER, archive_url(row), str(raw_path),
                                         record['body'], record['observation']['fetched']))


def download_capture(row):
    url = archive_url(row)
    response = archive_get(url, timeout=(12, 30))
    response.raise_for_status()
    evidence = dict(url=response.url, memento=response.headers['Memento-Datetime'],
                    warc=response.headers.get('x-archive-src'), date=response.headers.get('x-archive-orig-date'),
                    fetched=datetime.now(timezone.utc).isoformat(timespec='seconds'))
    return response.content, evidence


def capture(start, end, *, download=download_capture, workers=3, cached_index=False):
    params = {'url': HOST + LIVE + '*', 'output': 'json', 'from': start.replace('-', ''),
              'to': end.replace('-', ''), 'filter': 'statuscode:200', 'limit': 100000}
    manifest = STORE / 'manifest.json'
    index_url = requests.Request('GET', CDX, params=params).prepare().url
    if cached_index:
        matches = [r for r in json.loads(manifest.read_bytes()) if r['index_url'] == index_url]
        if not matches:
            raise ValueError('没有此日期范围的已归档 CDX 索引')
        index_data = stored_bytes(STORE, matches[-1]['index'], compressed=True)
    else:
        index = archive_get(CDX, params=params, timeout=45)
        index.raise_for_status()
        index_data = index.content
    rows = cdx_rows(index_data)
    if len(rows) >= params['limit']:
        raise ValueError('CDX 索引达到查询上限，请缩短日期范围')
    calendar = exchange_calendars.get_calendar('XSHG')
    STORE.mkdir(parents=True, exist_ok=True)
    lock = os.open(STORE / '.archive.lock', os.O_CREAT | os.O_RDWR, 0o600)
    failures, skipped = [], 0
    try:
        exclusive(lock)
        records = json.loads(manifest.read_bytes()) if manifest.exists() else []
        seen = {(r['original'], r['timestamp']) for r in records}
        existing = {(symbol_from(r['original'], LIVE), r['day']) for r in records}
        todo = [r for r in rows if (r['original'], r['timestamp']) not in seen]
        def retrieve(row):
            try:
                return row, download(row), None
            except (requests.RequestException, ValueError, KeyError, OSError) as exc:
                return row, None, str(exc)

        db = sqlite3.connect(f'file:{ROOT / "data/market.sqlite"}?mode=ro', uri=True)
        try:
            with ThreadPoolExecutor(workers) as pool:
                for row, result, error in pool.map(retrieve, todo):
                    if error:
                        failures.append((row['timestamp'], error))
                        continue
                    body, observation = result
                    try:
                        symbol, day = validate_capture(row, observation, body, calendar)
                        if not day or not start <= day <= end or (symbol, day) in existing:
                            skipped += 1
                            continue
                        history = db.execute("""SELECT s.source_url,s.raw_path,s.sha256
                            FROM stock_money_flow_daily f JOIN source_snapshot s ON f.snapshot_id=s.snapshot_id
                            WHERE f.symbol=? AND f.trade_date=?""", (symbol, day)).fetchone()
                        if not history or symbol_from(history[0], HISTORY) != symbol:
                            raise ValueError('缺少对应证券历史原表')
                        raw = read_archive(history[1])
                        if hashlib.sha256(raw).hexdigest() != history[2]:
                            raise ValueError('历史原表哈希不符')
                        confirm_amounts(json.loads(body), dated_row(raw, day))
                    except (ValueError, KeyError, TypeError, ArithmeticError, OSError) as exc:
                        failures.append((row['timestamp'], str(exc)))
                        continue
                    records.append(dict(day=day, original=row['original'], timestamp=row['timestamp'],
                                        observation=observation, body=save_bytes(STORE, body),
                                        history_url=history[0], history=save_bytes(STORE, raw, True),
                                        index_url=index_url, index=save_bytes(STORE, index_data, True)))
                    existing.add((symbol, day))
            records.sort(key=lambda r: (r['day'], r['original']))
            atomic_bytes(manifest, json.dumps(records, indent=2).encode() + b'\n')
        finally:
            db.close()
    finally:
        os.close(lock)
    return {'indexed': len(rows), 'added': len(records) - len(seen), 'skipped': skipped, 'failed': failures}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--capture', action='store_true')
    parser.add_argument('--cached-index', action='store_true', help='按已留存的同日期范围 CDX 索引补取缺件')
    parser.add_argument('--start', default='2025-01-02')
    parser.add_argument('--end', default='2026-12-01')
    opts = parser.parse_args()
    if opts.capture:
        print(json.dumps(capture(opts.start, opts.end, cached_index=opts.cached_index), ensure_ascii=False))
    verified = list(iter_verified_archives())
    print(f'复核共 {len(verified)} 个证券日，{len({day for _, day, _ in verified})} 个交易日')

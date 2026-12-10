"""Reconstruct daily market breadth from point-in-time or dated listings."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest
import json
import re

from bs4 import BeautifulSoup
import duckdb
import requests

from .pipeline import BREADTH, START, snapshot
from .sources import ROOT, archive, get, atomic_bytes, from_cny

BREADTH_RELEASE = 'https://github.com/noblechang/a-share-data/releases/download/FREE_DATA_v0/ashare_pit.duckdb'
RELEASE_SHA = '95601e2f1f5b62595a80e735a52da3a64c7446ebe7f8c984e3394b96f90e4778'
BSE_LIST = 'https://zh.wikipedia.org/wiki/%E5%8C%97%E4%BA%AC%E8%AF%81%E5%88%B8%E4%BA%A4%E6%98%93%E6%89%80%E4%B8%8A%E5%B8%82%E5%85%AC%E5%8F%B8%E5%88%97%E8%A1%A8'
BSE_OUTPUT = ROOT / 'data/raw/breadth/bse-daily.json'


def listed_bse():
    body, source = get('BSE-list', BSE_LIST)
    securities = {}
    for table in BeautifulSoup(body, 'html.parser').find_all('table'):
        rows = table.find_all('tr')
        if not rows:
            continue
        columns = [c.get_text(strip=True) for c in rows[0].find_all(['th', 'td'])]
        if '北交所上市日' not in columns:
            continue
        for row in rows[1:]:
            values = dict(zip(columns, [c.get_text(strip=True) for c in row.find_all(['th','td'])]))
            code = values.get('股票代码', '')
            first = re.search(r'20\d\d-\d\d-\d\d', values.get('北交所上市日', ''))
            last = re.search(r'20\d\d-\d\d-\d\d', values.get('北交所终止上市日', values.get('退市日', '')))
            if re.fullmatch(r'\d{6}', code) and first:
                securities[code] = (first.group(), last.group() if last else None)
    if len(securities) < 300:
        raise ValueError('BSE listing roster insufficient')
    return securities, source


def bars_bse(item):
    code, (start, delisted) = item
    endpoint = 'https://push2his.eastmoney.com/api/qt/stock/kline/get'
    for attempt in (False, True):
        try:
            body, record = get('Eastmoney-BSE-shares', endpoint, {
                'secid': f'0.{code}', 'klt': 101, 'fqt': 0, 'beg': start.replace('-',''),
                'end': '20500101', 'lmt': 3000, 'fields1':'f1,f2,f3,f4,f5,f6',
                'fields2': 'f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61'}, refresh=attempt)
            data = json.loads(body)['data']
            if not data or data['code'] != code:
                return code, {}, record
            rows = {}
            for line in data['klines']:
                day, _, _, _, _, volume, amount, _, pct, *_ = line.split(',')
                if start <= day and (delisted is None or day < delisted):
                    rows[day] = (float(amount), None if day == start or pct in ('-', '') else float(pct), int(volume))
            return code, rows, record
        except (requests.RequestException, KeyError, ValueError):
            continue
    return code, {}, None


def fetch_bse_breadth():
    securities, roster = listed_bse()
    daily = defaultdict(Counter)
    files = []
    with ThreadPoolExecutor(6) as pool:
        for code, rows, record in pool.map(bars_bse, securities.items()):
            if record:
                files.append([code, record.url, record.path, record.digest])
            for day, (amount, pct, volume) in rows.items():
                count = daily[day]
                count['amount'] += amount
                if volume > 0:
                    count['traded'] += 1
                    label = ('unclassified_count' if pct is None else
                             'up_count' if pct > 0 else 'down_count' if pct < 0 else 'flat_count')
                    count[label] += 1
    output = {'days': daily, 'roster': securities, 'roster_record': roster.__dict__, 'bars': files}
    atomic_bytes(BSE_OUTPUT, json.dumps(output, ensure_ascii=False).encode())
    print(f'BSE quote reconstruction: {len(securities)} securities, {len(daily)} dates', flush=True)


def write_breadth(db):
    from .bse_breadth_source import fill as fill_bse
    from .hs_breadth_source import MANIFEST, ingest as fill_hs

    write_pit_breadth(db)
    if MANIFEST.is_file():
        fill_hs(db)
    if BSE_OUTPUT.is_file():
        fill_bse(db)
    else:
        write_bse_sample(db)


def write_pit_breadth(db):
    pit = ROOT / 'data/raw/breadth/ashare_pit.duckdb'
    if pit.exists():
        with pit.open('rb') as stream:
            digest = file_digest(stream, 'sha256').hexdigest()
        if digest != RELEASE_SHA:
            raise ValueError('PIT dataset SHA-256 does not match the release')
        with duckdb.connect(str(pit), read_only=True) as source:
            hs = source.execute("""
                SELECT exchange, CAST(trade_date AS VARCHAR),
                    COUNT(*) FILTER (WHERE tradestatus = 1 AND volume>0 AND trade_date>list_date AND isfinite(pctChg) AND pctChg > 0),
                    COUNT(*) FILTER (WHERE tradestatus = 1 AND volume>0 AND trade_date>list_date AND isfinite(pctChg) AND pctChg < 0),
                    COUNT(*) FILTER (WHERE tradestatus = 1 AND volume>0 AND trade_date>list_date AND isfinite(pctChg) AND pctChg = 0),
                    COUNT(*) FILTER (WHERE tradestatus = 0),
                    COUNT(*) FILTER (WHERE tradestatus = 1 AND (list_date IS NULL OR trade_date=list_date OR pctChg IS NULL)),
                    COUNT(*),
                    SUM(amount) FILTER (WHERE tradestatus=1)
                FROM bars JOIN security_master USING(security_id)
                WHERE trade_date >= ? AND adjustflag='3'
                    -- SZSE daily rosters verified for the 2025 code change.
                    AND NOT (symbol='302132' AND trade_date BETWEEN DATE '2025-01-01' AND DATE '2025-02-16')
                    AND NOT (symbol='300114' AND trade_date>=DATE '2025-02-17')
                    AND (list_date IS NULL OR trade_date>=list_date)
                    AND (delist_date IS NULL OR trade_date<=delist_date)
                    AND ((exchange='SSE' AND LEFT(symbol,1)='6') OR
                         (exchange='SZSE' AND LEFT(symbol,1) IN ('0','3')))
                GROUP BY 1,2 ORDER BY 1,2
            """, [START]).fetchall()
        body = json.dumps({'archive': str(pit.relative_to(ROOT)), 'sha256': digest,
                           'coverage': 'BaoStock daily stock bars, includes delisted securities'}).encode()
        _, snap = archive('breadth', BREADTH_RELEASE, body)
        with db:
            sid = snapshot(db, snap)
            for exchange, day, *counts, covered, amount in hs:
                scope = exchange + '_A'
                anchors = dict(db.execute("""
                    SELECT metric,value FROM market_daily JOIN source_snapshot USING(snapshot_id)
                    WHERE scope_id=? AND trade_date=? AND metric IN ('listed_count','turnover')
                    AND provider IN ('SSE','SZSE','SZSE-day-xlsx')""", (scope, day)))
                exchange_total = db.execute("SELECT value FROM market_daily WHERE scope_id=? AND trade_date=? "
                                            "AND metric='turnover'", (exchange+'_TOTAL',day)).fetchone()
                total = exchange_total[0] if exchange_total else None
                reconciles = total and amount and .995 <= amount*100/total <= 1.0005
                listed, turnover = anchors.get('listed_count'), anchors.get('turnover')
                note = f'BaoStock 未复权日线，成交且有可比日涨跌幅，剔除上市首日。行情 {covered} 条'
                if (listed and turnover and amount and sum(counts[:3]) <= listed
                        and .99 <= covered/listed <= 1.01 and .995 <= amount*100/turnover <= 1.005):
                    known = dict(db.execute("SELECT metric,value FROM market_daily WHERE scope_id=? "
                                            "AND trade_date=? AND value IS NOT NULL", (scope, day)))
                    if all(known.get(k,v) == v for k,v in zip(BREADTH[:3],counts[:3])):
                        for metric, value in zip(BREADTH, counts):
                            insert_missing_count(db, scope, day, metric, value, sid,
                                note+f'，官方挂牌 {listed} 只，成交额对账 {amount*100/turnover:.3%}')
                if scope == 'SZSE_A' and reconciles:
                    db.execute("INSERT INTO market_daily VALUES(?,?,'turnover',?,'reconstructed',?,?) "
                               'ON CONFLICT(scope_id,trade_date,metric) DO UPDATE SET value=excluded.value,'
                               'status=excluded.status,snapshot_id=excluded.snapshot_id,method_note=excluded.method_note '
                               'WHERE market_daily.value IS NULL',
                               (scope,day,from_cny(amount),sid,note+'。个股金额加总'))
        print(f'SSE/SZSE historical breadth extracted: {len(hs)} market dates before coverage check', flush=True)


def insert_missing_count(db, scope, day, metric, value, sid, note):
    db.execute("""INSERT INTO market_daily VALUES(?,?,?,?,'reconstructed',?,?)
        ON CONFLICT(scope_id,trade_date,metric) DO UPDATE SET value=excluded.value,
        status=excluded.status,snapshot_id=excluded.snapshot_id,method_note=excluded.method_note
        WHERE market_daily.value IS NULL""", (scope,day,metric,value,sid,note))


def write_bse_sample(db):
    day = '2025-04-07'
    if not db.execute("SELECT 1 FROM market_daily WHERE scope_id='BSE_TOTAL' AND trade_date=? "
                      "AND metric='turnover' AND value IS NOT NULL", (day,)).fetchone():
        return
    url = 'https://stcn.com/article/detail/1642995.html'
    body, snap = get('BSE-sample-breadth', url)
    table = BeautifulSoup(body, 'html.parser').find('table')
    if table is None:
        return
    rows = [[cell.get_text(strip=True) for cell in row.find_all('td')] for row in table.find_all('tr')]
    trades = {row[0]: (float(row[3]), from_cny(row[5], 10**4)) for row in rows
              if len(row) == 6 and re.fullmatch(r'\d{6}', row[0])}
    official = dict(db.execute("SELECT metric,value FROM market_daily WHERE scope_id='BSE_TOTAL' AND trade_date=? "
                               "AND metric IN ('turnover','listed_count')", (day,)))
    if len(trades) != official.get('listed_count') or abs(sum(v[1] for v in trades.values()) - official['turnover']) > 265*5000:
        return
    counts = Counter('up_count' if pct > 0 else 'down_count' if pct < 0 else 'flat_count'
                     for pct, _ in trades.values())
    if counts['up_count'] != 14:
        raise ValueError('BSE sample breadth differs from the reported count')
    with db:
        sid = snapshot(db, snap)
        db.executemany("INSERT OR IGNORE INTO market_daily VALUES('BSE_TOTAL',?,?,?,'reconstructed',?,?)",
                       [(day,metric,counts[metric],sid,'证券时报265只个股日表，家数及金额与北交所日报对账')
                        for metric in ('up_count','down_count','flat_count')])


if __name__ == '__main__':
    fetch_bse_breadth()

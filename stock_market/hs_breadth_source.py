"""Replay the dated XLSX URLs and unadjusted BaoStock quotes archived in the manifest.

The compressed archive records the SDK methods, fields, bounds, per-symbol responses
and the pinned upstream release used to corroborate older Shenzhen suspensions.
"""
from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import gzip
import json
import re
import warnings

import openpyxl

from .pipeline import BREADTH, snapshot
from .sources import ROOT, Snapshot, read_archive

MANIFEST = ROOT / 'data/raw/hs-breadth/manifest.json'
SZSE_HEADER = ('交易日期', '证券代码', '证券简称', '前收', '今收', '成交量(万股)', '成交金额(万元)')


def checked(record):
    body = read_archive(record.path)
    if sha256(body).hexdigest() != record.digest:
        raise ValueError(f'Raw source checksum mismatch: {record.path}')
    return body


def number(value):
    if value in (None, '', '-', '--'):
        return None
    return Decimal(str(value).replace(',', ''))


def sign_metric(change):
    if change is None:
        return 'unclassified_count'
    if change > 0:
        return 'up_count'
    return 'down_count' if change < 0 else 'flat_count'


def direction(close, previous):
    if close is None or close <= 0 or previous is None or previous <= 0:
        return 'unclassified_count'
    return sign_metric(close - previous)


def price_check(records, day):
    quotes = {}
    count = None
    for record in records:
        result = json.loads(checked(record), parse_float=Decimal)['result']
        if result['pages'] != len(records) or (count is not None and count != result['count']):
            raise ValueError(f'Inconsistent independent price pages on {day}')
        count = result['count']
        for row in result['data']:
            code = row['SECUCODE']
            if row['TRADE_DATE'][:10] != day or code in quotes:
                raise ValueError(f'Duplicate or incorrectly dated independent quote: {day}, {code}')
            quotes[code] = row
    if len(quotes) != count:
        raise ValueError(f'Missing independent price rows on {day}')
    return {'sh.' + row['SECURITY_CODE']: row for key, row in quotes.items()
            if key == row['SECURITY_CODE'] + '.SH' and re.fullmatch(r'(?:60[0135]|68[89])\d{3}', row['SECURITY_CODE'])}


def shanghai(bundle, references=None):
    master = bundle['master']['rows']
    symbols = {r[0]: (r[2], r[3]) for r in master
               if r[4] == '1' and r[0].startswith('sh.6') and r[2]}
    days = bundle['trade_dates']
    quotes = defaultdict(dict)
    for symbol, series in bundle['bars'].items():
        if symbol not in symbols:
            continue
        for day, security, close, previous, volume, amount, status, _ in series:
            if security != symbol or symbol in quotes[day]:
                raise ValueError(f'Duplicate or mislabeled BaoStock quote: {day}, {symbol}')
            if day in days:
                quotes[day][symbol] = (close, previous, volume, amount, status)

    for day in days:
        expected = {s for s, (first, last) in symbols.items() if first <= day and (not last or day < last)}
        if set(quotes[day]) != expected:
            raise ValueError(f'SSE quote roster differs from the dated security master on {day}')
        reference = (references or {}).get(day)
        if reference is not None and set(reference) != expected:
            raise ValueError(f'Independent SSE symbol list disagrees on {day}')
        counts, turnover = Counter(), Decimal(0)
        for symbol, (close, previous, volume, amount, status) in quotes[day].items():
            amt, vol = number(amount), number(volume)
            price, prior = number(close), number(previous)
            if reference is not None:
                other = reference[symbol]
                pct = other['CHANGE_RATE']
                if price != other['CLOSE_PRICE']:
                    raise ValueError(f'Independent SSE close disagrees: {day}, {symbol}')
                if status == '1' and symbols[symbol][0] < day:
                    if direction(price, prior) != sign_metric(pct):
                        raise ValueError(f'Independent SSE direction disagrees: {day}, {symbol}')
            if status == '0' and not amt and not vol:
                counts['suspended_count'] += 1
                continue
            if status != '1' or amt is None or amt < 0 or vol is None or vol < 0:
                raise ValueError(f'Invalid BaoStock trading status/amount on {day} for {symbol}')
            turnover += amt
            metric = direction(price, prior)
            if symbols[symbol][0] == day or not amt or not vol:
                metric = 'unclassified_count'
            counts[metric] += 1
        yield day, counts, int((turnover * 100).to_integral_value())


def shenzhen(body, day, listings, suspended):
    with warnings.catch_warnings():
        warnings.filterwarnings('ignore', 'Workbook contains no default style')
        workbook = openpyxl.load_workbook(BytesIO(body), read_only=True)
    try:
        sheet = workbook.active
        sheet.reset_dimensions()  # The exchange's workbook declares A1 even when it contains thousands of rows.
        rows = iter(sheet.values)
        header = next(rows)
        columns = [header.index(name) for name in SZSE_HEADER]
        counts, turnover, seen = Counter(), Decimal(0), set()
        for row in rows:
            observed, code, name, prior, close, volume, amount = (row[i] for i in columns)
            if observed != day or not isinstance(code, str) or len(code) != 6 or not code.isdigit():
                raise ValueError(f'Unexpected SZSE security/date in report for {day}')
            if not code.startswith(('00', '30')):
                continue
            if code in seen or code not in listings:
                raise ValueError(f'Duplicate or unidentified SZSE share: {day}, {code}')
            seen.add(code)
            amt, vol = number(amount), number(volume)
            if amt is None or vol is None or amt < 0 or vol < 0:
                raise ValueError(f'Missing SZSE trading activity: {day}, {code}')
            turnover += amt
            if not amt and not vol:
                if code not in suspended:
                    raise ValueError(f'Unverified zero turnover/suspension: {day}, {code}')
                counts['suspended_count'] += 1
            elif listings[code] == day or name.startswith('N'):
                counts['unclassified_count'] += 1
            else:
                counts[direction(number(close), number(prior))] += 1
        return counts, int(turnover * 1_000_000)  # Source amounts are in 10,000 yuan.
    finally:
        workbook.close()


def ingest(db):
    """Verify the immutable input files and populate the archived market dates atomically."""
    manifest = json.loads(MANIFEST.read_bytes())
    bao_record = Snapshot(**manifest['baostock'])
    bundle = json.loads(gzip.decompress(checked(bao_record)))
    listings = {r[0][3:]: r[2] for r in bundle['master']['rows']
                if r[4] == '1' and r[0].startswith(('sz.00', 'sz.30')) and r[2]}
    suspended = {day: set(codes) for day, codes in bundle['historical_szse_suspensions'].items()}
    for code, series in bundle['bars'].items():
        if code.startswith('sz.'):
            for day, security, _, _, volume, amount, status, _ in series:
                if security != code:
                    raise ValueError(f'Mislabeled SZSE status in BaoStock archive: {code}')
                if status == '0' and not number(volume) and not number(amount):
                    suspended.setdefault(day, set()).add(code[3:])

    official_counts = defaultdict(dict)
    for scope, day, metric, value in db.execute(
            "SELECT scope_id,trade_date,metric,value FROM market_daily JOIN source_snapshot USING(snapshot_id) "
            "WHERE ((scope_id='SSE_A' AND provider='SSE') OR "
            "(scope_id='SZSE_A' AND provider IN ('SZSE','SZSE-day-xlsx'))) "
            "AND metric IN ('listed_count','turnover') AND value IS NOT NULL"):
        official_counts[scope, day][metric] = value

    blocks = {}
    for day, record in manifest.get('shanghai_block_trades', {}).items():
        record = Snapshot(**record)
        ledger = json.loads(checked(record), parse_float=Decimal)['result']
        if (ledger['pages'] != 1 or len(ledger['data']) != ledger['count'] or
                any(row['TRADE_DATE'][:10] != day for row in ledger['data'])):
            raise ValueError(f'Incomplete dated block trade file for {day}')
        amount = sum(row['DEAL_AMT'] for row in ledger['data'] if row['SECURITY_TYPE'] == 'EQA'
                     and row['SECUCODE'].endswith('.SH')
                     and re.fullmatch(r'(?:60[0135]|68[89])\d{3}', row['SECURITY_CODE']))
        blocks[day] = (record, int(amount * 100))
    price_sources = {day: [Snapshot(**rec) for rec in pages]
                     for day, pages in manifest.get('shanghai_price_check', {}).items()}
    reference = {day: price_check(records, day) for day, records in price_sources.items()}

    def validated(scope, day, counts, amount):
        anchors = official_counts[scope, day]
        if not anchors.get('turnover') or not anchors.get('listed_count'):
            return None
        n, total = sum(counts.values()), anchors['turnover']
        if anchors.get('listed_count') != n:
            raise ValueError(f'{scope} listed count mismatch: {day}, {n}/{anchors.get("listed_count")}')
        if scope == 'SZSE_A':
            if abs(total - amount) > n * 10000:
                raise ValueError(f'SZSE turnover mismatch: {day}')
            return (f'深交所逐股行情，独立 A 股 {n} 只与挂牌数相符，个股万元表与类别日报金额之差'
                    f'{(total - amount) / 100:,.2f} 元。按收盘与当日前收分类，首日单列，'
                    f'零成交已核停牌。BaoStock 核验资料 {bao_record.digest[:12]}')
        ratio = amount / total
        check = f'逐股金额为上交所 A 股日报的 {ratio:.3%}'
        if not .995 <= ratio <= 1.001:
            if day not in blocks or day not in reference or amount > total:
                raise ValueError(f'SSE turnover mismatch: {day}, {ratio:.4%}')
            record, block_amount = blocks[day]
            combined = (amount + block_amount) / total
            if not .995 <= combined <= 1.001:
                raise ValueError(f'SSE turnover including block trades differs on {day}: {combined:.4%}')
            check += (f'，与同日沪市 A 股大宗交易 {block_amount / 1e10:.4f} 亿元合计为 {combined:.3%}'
                      f'（逐笔大宗表 {record.digest[:12]}）。另与东财全量估值日表逐股核对'
                      f' {n} 只代码、收盘和可比涨跌方向')
        return (f'BaoStock 未复权日线，按上市和终止日核对每只证券。当日 {n} 条等于交易所挂牌数，'
                f'{check}。使用收盘与当日可比昨收，首日及停牌单列。')

    results = []
    for day, counts, amount in shanghai(bundle, reference):
        if note := validated('SSE_A', day, counts, amount):
            results.append(('SSE_A', day, counts, bao_record, note))
    for day, data in manifest['shenzhen'].items():
        if ('SZSE_A', day) not in official_counts:
            continue
        source = Snapshot(**data)
        counts, amount = shenzhen(checked(source), day, listings, suspended.get(day, set()))
        if note := validated('SZSE_A', day, counts, amount):
            results.append(('SZSE_A', day, counts, source, note))

    with db:
        for record, _ in blocks.values():
            snapshot(db, record)
        for records in price_sources.values():
            for record in records:
                snapshot(db, record)
        snapshot(db, bao_record)
        source_ids = {record: snapshot(db, record) for record in {r[3] for r in results}}
        db.executemany(
            'INSERT INTO market_daily(scope_id,trade_date,metric,value,status,snapshot_id,method_note) '
            "VALUES(?,?,?,?,'reconstructed',?,?) ON CONFLICT(scope_id,trade_date,metric) DO UPDATE SET "
            'value=excluded.value,status=excluded.status,snapshot_id=excluded.snapshot_id,method_note=excluded.method_note '
            "WHERE market_daily.status <> 'observed' OR market_daily.value IS NULL",
            [(scope, day, metric, counts[metric], source_ids[record], note)
             for scope, day, counts, record, note in results for metric in BREADTH])
    return dict(Counter(scope for scope, *_ in results))

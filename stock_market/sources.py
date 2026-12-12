"""Public source adapters. Parsing validates historical dates and units."""
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from html import unescape
from io import BytesIO
from pathlib import Path
from datetime import datetime, timezone
import json
import os
import threading

from .objects import atomic_bytes, lookup, write_capture
import warnings
from zipfile import BadZipFile

import openpyxl
import requests

PROJECT = Path(__file__).resolve().parents[1]
ROOT = Path(os.environ.get('VRA_MARKET_ROOT') or Path(os.environ.get('VRA_DATA_ROOT') or PROJECT / '.local') / 'market').resolve()
SSE = 'https://www.sse.com.cn/'
SZSE = 'https://www.szse.cn/market/overview/index.html'
BSE = 'https://www.bse.cn/static/statisticdata.html'
EM = 'https://data.eastmoney.com/hsgt/index.html'
BSE_START = '2021-11-15'
BSE_INDEX_START = '2022-04-29'
BSE_INDEX_PUBLISHED = '2022-11-21'
BSE_BACKFILL_PROVIDER = 'BSE-index-close-backfill'
CONNECT_CUT = '2024-08-19'
INDEXES = {
    '000001.SH': ('上证综指', 'SSE', '1.000001', '1990-12-19', '1991-07-15', SSE + 'market/sseindex/overview/'),
    '399001.SZ': ('深证成指', 'SZSE', '0.399001', '1994-07-20', '1995-05-05', 'https://www.cnindex.com.cn/docs/gz_399001.pdf'),
    '399106.SZ': ('深证综指', 'SZSE', '0.399106', '1991-04-03', '1991-04-04', 'https://www.cnindex.com.cn/docs/gz_399106.pdf'),
    '899050.BJ': ('北证50', 'BSE', '0.899050', BSE_INDEX_START, BSE_INDEX_PUBLISHED, 'https://www.bse.cn/important_news/200013826.html'),
}
CHANNELS = {
    'SH_NORTH': ('001', 'CNY', '2014-11-17'),
    'SZ_NORTH': ('003', 'CNY', '2016-12-05'),
    'SH_SOUTH': ('002', 'HKD', '2014-11-17'),
    'SZ_SOUTH': ('004', 'HKD', '2016-12-05'),
}
METRICS = ('turnover', 'total_cap', 'float_cap', 'listed_count')
BOARDS = {
    'SSE_MAIN_A': ('SSE', '沪市主板A股', '2015-01-01', None),
    'SSE_MAIN_B': ('SSE', '沪市主板B股', '2015-01-01', None),
    'SSE_STAR': ('SSE', '科创板', '2019-07-22', None),
    'SZSE_MAIN_A': ('SZSE', '深市主板A股', '2015-01-01', None),
    'SZSE_MAIN_B': ('SZSE', '深市主板B股', '2015-01-01', None),
    'SZSE_SME_A': ('SZSE', '中小板A股', '2015-01-01', '2021-04-02'),
    'SZSE_GEM': ('SZSE', '创业板A股', '2015-01-01', None),
}

@dataclass(frozen=True)
class Snapshot:
    provider: str
    url: str
    path: str
    digest: str
    fetched: str

    def db_values(self):
        return self.provider, self.url, self.fetched, self.path, self.digest

_local = threading.local()

def read_archive(path):
    return lookup(ROOT, path)


def get(provider, url, params=None, referer=None, refresh=False, *, session=None, user_agent='Mozilla/5.0', pointer=True):
    prepared = requests.Request('GET', url, params=params).prepare().url
    key = sha256(prepared.encode()).hexdigest()
    pointer_path = ROOT / 'data/raw' / provider / (key + '.ref') if pointer else None
    if not refresh and pointer_path is not None:
        try:
            saved = read_archive(pointer_path)
        except FileNotFoundError:
            pass
        else:
            info = Snapshot(**json.loads(saved))
            return read_archive(info.path), info
    if session is None:
        if not hasattr(_local, 'session'):
            _local.session = requests.Session()
            retry = requests.adapters.Retry(total=2, backoff_factor=.4, status_forcelist=[429, 502, 503, 504])
            _local.session.mount('https://', requests.adapters.HTTPAdapter(max_retries=retry))
        session = _local.session
    headers = {'User-Agent': user_agent}
    if refresh and not pointer:
        headers['Cache-Control'] = 'no-cache, no-store'
        headers['Pragma'] = 'no-cache'
    if referer:
        headers['Referer'] = referer
    response = session.get(prepared, headers=headers, timeout=(6, 13))
    response.raise_for_status()
    return archive(provider, prepared, response.content, pointer_path)


def archive(provider, url, body, pointer=None):
    digest = sha256(body).hexdigest()
    path = ROOT / 'data/raw' / provider / f'{digest}.raw'
    info = Snapshot(provider, url, path.relative_to(ROOT).as_posix(), digest,
                    datetime.now(timezone.utc).isoformat(timespec='seconds'))
    write_capture(ROOT, path, body, pointer, json.dumps(vars(info), separators=(',', ':')).encode())
    return body, info


def from_cny(value, multiplier=1):
    if value in (None, '', '-', '--', '—'):
        return None
    return int((Decimal(str(value).replace(',', '')) * multiplier * 100).quantize(
        Decimal(1), rounding=ROUND_HALF_UP))


def pack(values, scale):
    return {metric: (int(str(value).replace(',', '')) if value not in (None, '-', '', '--') else None)
            if metric == 'listed_count' else from_cny(value, scale)
            for metric, value in zip(METRICS, values, strict=True)}


def join_scopes(rows, keys):
    return {metric: sum(values) if all(value is not None for value in values) else None
            for metric in METRICS
            for values in [[rows.get(key, {}).get(metric) for key in keys]]}


def index_series(index_id, start, end, refresh=False):
    secid = INDEXES[index_id][2]
    body, snap = get('Eastmoney-index', 'https://push2his.eastmoney.com/api/qt/stock/kline/get',
                     {'secid': secid, 'klt': 101, 'fqt': 0, 'beg': start.replace('-', ''),
                      'end': end.replace('-', ''), 'lmt': 5000,
                      'fields1': 'f1,f2,f3,f4,f5,f6', 'fields2': 'f51,f52,f53,f54,f55,f56,f57'},
                     'https://quote.eastmoney.com/', refresh)
    data = json.loads(body)['data']
    if not data or data['code'] != secid.split('.')[1] or not data['klines']:
        raise ValueError(f'Invalid index history: {index_id}')
    rows = {}
    for line in data['klines']:
        day, opening, close, high, low, *_ = line.split(',')
        rows[day] = tuple(map(float, (opening, high, low, close)))
    return rows, snap


def sse_daily_query(day):
    if day < '2021-12-27':
        return {'searchDate': day, 'sqlId': 'COMMON_SSE_SJ_GPSJ_CJGK_DAYCJGK_C', 'stockType': '90'}
    return {'sqlId': 'COMMON_SSE_SJ_GPSJ_CJGK_MRGK_C', 'PRODUCT_CODE': '01,02,03,11,17',
            'type': 'inParams', 'SEARCH_DATE': day}


def parse_sse_daily(body, day):
    old = day < '2021-12-27'
    if old:
        keys = {'1': 'SSE_MAIN_A', '2': 'SSE_MAIN_B', '48': 'SSE_STAR', '12': 'SSE_TOTAL'}
        fields = ('TX_AMOUNT_FULL', 'MKT_VALUE_FULL', 'NEGOTIABLE_VALUE_FULL', 'TX_NUM')
        date_field, type_field = 'CAL_DATE', 'PRODUCT_TYPE'
    else:
        keys = {'01': 'SSE_MAIN_A', '02': 'SSE_MAIN_B', '03': 'SSE_STAR', '17': 'SSE_TOTAL'}
        fields = ('TRADE_AMT', 'TOTAL_VALUE', 'NEGO_VALUE', 'LIST_NUM')
        date_field, type_field = 'TRADE_DATE', 'PRODUCT_CODE'
    rows = {}
    for row in json.loads(body)['result']:
        scope = keys.get(row.get(type_field))
        if scope is None or row[date_field][:10].replace('-', '') != day.replace('-', ''):
            continue
        if scope in rows:
            raise ValueError(f'Duplicate SSE board for {day}: {scope}')
        rows[scope] = pack([row.get(key) for key in fields], 10**8)
    a_boards = ['SSE_MAIN_A'] + (['SSE_STAR'] if day >= '2019-07-22' else [])
    rows['SSE_A'] = join_scopes(rows, a_boards)
    if 'SSE_TOTAL' not in rows:
        rows['SSE_TOTAL'] = join_scopes(rows, a_boards + ['SSE_MAIN_B'])
    return rows


SSE_DAILY_ENDPOINT = 'https://query.sse.com.cn/commonQuery.do'
SZSE_DAILY_ENDPOINT = 'https://www.szse.cn/api/report/ShowReport'
BSE_DAILY_ENDPOINT = 'https://www.bse.cn/marketStatController/dailyReport.do'


def sse_daily(day, refresh):
    body, snap = get('SSE', SSE_DAILY_ENDPOINT, sse_daily_query(day), SSE, refresh)
    return parse_sse_daily(body, day), snap


def szse_daily_query(day):
    return {'CATALOGID': '1803_sczm', 'TABKEY': 'tab1', 'txtQueryDate': day}


def parse_szse_daily(page, body, day):
    payload = json.loads(page)
    if not isinstance(payload, list):
        raise ValueError(f'Invalid SZSE daily report for {day}')
    tables = [table for table in payload if table['metadata'].get('tabkey') == 'tab1']
    if len(tables) != 1 or not tables[0].get('data'):
        raise ValueError(f'SZSE report has no daily records for {day}')
    report = tables[0]
    meta = report['metadata']
    if meta.get('subname') != day or meta.get('catalogid') != szse_daily_query(day)['CATALOGID']:
        raise ValueError(f'SZSE report date or category mismatch for {day}')
    fields = ('cjje', 'sjzz', 'ltsz', 'zqsl')
    if any('亿元' not in meta['cols'][field] for field in fields[:3]):
        raise ValueError(f'Unexpected SZSE JSON monetary unit for {day}')
    reference = {unescape(row['lbmc']).strip(): pack([row[key] for key in fields], 10**8)
                 for row in report['data']}
    with warnings.catch_warnings():
        warnings.filterwarnings('ignore', 'Workbook contains no default style')
        book = openpyxl.load_workbook(BytesIO(body), read_only=True)
    try:
        sheet = book.active
        sheet.reset_dimensions()
        iterator = iter(sheet.values)
        header = next(iterator)
        positions = [header.index(column) for column in ('成交金额(元)', '总市值(元)', '流通市值(元)', '数量(只)')]
        keys = {'股票': 'SZSE_TOTAL', '主板A股': 'SZSE_MAIN_A', '主板B股': 'SZSE_MAIN_B',
                '创业板A股': 'SZSE_GEM', '创业板': 'SZSE_GEM', '中小板': 'SZSE_SME_A',
                '中小企业板': 'SZSE_SME_A', '中小板A股': 'SZSE_SME_A'}
        rows = {}
        for row in iterator:
            category = str(row[0]).strip()
            if category in keys:
                values = pack([row[i] for i in positions], 1)
                for metric, value in values.items():
                    shown = reference[category][metric]
                    # JSON truncates to 0.01 亿元. XLSX carries the original RMB cents.
                    unit = 1 if metric == 'listed_count' else 100_000_000
                    if value is None and shown is None:
                        continue
                    if value is None or shown is None or value // unit * unit != shown:
                        raise ValueError(f'SZSE XLSX/dated JSON disagree on {day} {category} {metric}')
                scope = keys[category]
                if scope in rows:
                    raise ValueError(f'Duplicate SZSE board for {day}: {scope}')
                rows[scope] = values
    finally:
        book.close()
    a_boards = ['SZSE_MAIN_A', 'SZSE_GEM'] + (['SZSE_SME_A'] if day < '2021-04-06' else [])
    rows['SZSE_A'] = join_scopes(rows, a_boards)
    return rows


def szse_daily(day, refresh):
    query = szse_daily_query(day)
    page, _ = get('SZSE-json', SZSE_DAILY_ENDPOINT + '/data', {'SHOWTYPE': 'JSON', **query}, SZSE, refresh)
    body, snap = get('SZSE-day-xlsx', SZSE_DAILY_ENDPOINT, {'SHOWTYPE': 'xlsx', **query}, SZSE, refresh)
    return parse_szse_daily(page, body, day), snap


def parse_bse_daily(body, day):
    compact = day.replace('-', '')
    body = body.strip().removesuffix(b';')
    if not body.startswith(b'marketReport(') or not body.endswith(b')'):
        raise ValueError('Invalid BSE report response')
    rows = json.loads(body[len(b'marketReport('):-1], parse_float=Decimal)
    if not isinstance(rows, list):
        raise ValueError('Invalid BSE report rows')
    matching = [row for row in rows if row.get('xxzrlx') == '2' and row.get('rq') == compact]
    if len(matching) > 1:
        raise ValueError(f'Duplicate BSE stock total for {day}')
    values = matching[0] if matching else {}
    return pack([values.get(k) for k in ('hqcjje', 'zsz', 'ltsz', 'gpgsjs')], 1)


def bse_daily(day, refresh, *, session=None):
    body, snap = get('BSE', BSE_DAILY_ENDPOINT,
                     {'HQJSRQ': day.replace('-', ''), 'callback': 'marketReport'}, BSE, refresh,
                     session=session)
    return {'BSE_TOTAL': parse_bse_daily(body, day)}, snap


def daily_scopes(exchange, day):
    if exchange == 'BSE':
        return ['BSE_TOTAL'] if day >= BSE_START else []
    scopes = [exchange + '_TOTAL', exchange + '_A']
    scopes.extend(scope for scope, (venue, _, first, last) in BOARDS.items()
                  if venue == exchange and first <= day and (last is None or day <= last))
    return sorted(scopes)


def market_day(item, refresh=False):
    exchange, day = item
    providers = {'SSE': sse_daily, 'SZSE': szse_daily, 'BSE': bse_daily}
    scopes = daily_scopes(exchange, day)
    expected_count = len(scopes) * len(METRICS)
    best_count = 0
    best_rows, best_snap = {}, None
    caught = None
    for recheck in (refresh, True):
        try:
            rows, snap = providers[exchange](day, recheck)
            count = sum(rows.get(scope, {}).get(metric) is not None for scope in scopes for metric in METRICS)
            if count == expected_count:
                return item, rows, snap, None
            if count >= best_count and count > 0:
                best_count, best_rows, best_snap = count, rows, snap
            caught = f'交易所日报只返回 {best_count}/{expected_count} 项'
        except (requests.RequestException, ValueError, KeyError, OSError, StopIteration, BadZipFile) as exc:
            caught = str(exc).splitlines()[0][:200]
    return item, best_rows, best_snap, caught


def connect_series(channel, refresh=False, *, trade_date=None):
    code, currency, _ = CHANNELS[channel]
    filters = f'(MUTUAL_TYPE="{code}")'
    if trade_date is not None:
        filters += f"(TRADE_DATE='{trade_date}')"
    result = []
    page = 1
    while True:
        body, snap = get('Eastmoney-connect', 'https://datacenter-web.eastmoney.com/api/data/v1/get',
                         {'reportName': 'RPT_MUTUAL_DEAL_HISTORY', 'columns': 'ALL',
                          'filter': filters, 'sortColumns': 'TRADE_DATE',
                          'sortTypes': '-1', 'pageNumber': page, 'pageSize': 500}, EM, refresh)
        data = json.loads(body, parse_float=Decimal)['result']
        if not data or not data['data']:
            raise ValueError(f'No Connect rows: {channel} page {page}')
        for row in data['data']:
            day = row['TRADE_DATE'][:10]
            if row['MUTUAL_TYPE'] != code:
                raise ValueError(f'Unexpected channel: {row["MUTUAL_TYPE"]}')
            if trade_date is not None and day != trade_date:
                raise ValueError(f'Unexpected Connect date: {channel} {day}')
            buy, sell, total = [from_cny(row.get(key), 10**6) for key in ('BUY_AMT', 'SELL_AMT', 'DEAL_AMT')]
            if channel.endswith('NORTH') and day >= CONNECT_CUT:
                buy, sell, status = None, None, 'not_disclosed'
            elif buy is None or sell is None:
                buy, sell, status = None, None, 'missing'
            else:
                status = 'available'
                if total is None:
                    total = buy + sell
                if abs(total - buy - sell) > 2_000_000:
                    raise ValueError(f'Buy/sell not reconcilable: {channel} {day}')
            result.append(((channel, day, 'channel_total', currency, buy, sell, total, status), snap))
        if page >= data['pages']:
            return result
        page += 1

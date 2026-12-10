"""Reconstruct BSE breadth from dated membership, individual bars and the exchange daily totals."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

from .breadth import BSE_OUTPUT
from .pipeline import snapshot
from .sources import BSE, BSE_START, ROOT, archive, from_cny, get, read_archive

LIST_PAGE = 'https://www.bse.cn/nq/listedcompany.html'
LIST_API = 'https://www.bse.cn/nqxxController/nqxxCnzq.do'
MAPPING = 'https://www.bse.cn/service/code_mapping.html'
BARS = 'https://push2his.eastmoney.com/api/qt/stock/kline/get'
DIRECTIONS = ('up_count', 'down_count', 'flat_count', 'unclassified_count')


def checked_file(path, digest):
    body = read_archive(path)
    if sha256(body).hexdigest() != digest:
        raise ValueError(f'BSE source digest mismatch: {path}')
    return body


def jsonp(body):
    data = body.strip().removesuffix(b';')
    if not data.startswith(b'marketReport(') or not data.endswith(b')'):
        raise ValueError('Invalid BSE daily or listing feed')
    return json.loads(data[13:-1], parse_float=Decimal)


def memberships(legacy, refresh):
    def roster_page(page):
        body, source = get('BSE-breadth-official', LIST_API, {
            'page': page, 'typejb': 'T', 'xxfcbj[]': '2', 'xxzqdm': '',
            'sortfield': 'xxzqdm', 'sorttype': 'asc', 'callback': 'marketReport',
        }, LIST_PAGE, refresh)
        data, = jsonp(body)
        if data['number'] != page or len(data['content']) != data['numberOfElements']:
            raise ValueError(f'BSE roster page mismatch: {page}')
        return data, source

    first, first_source = roster_page(0)
    with ThreadPoolExecutor(4) as pool:
        pages = [(first, first_source), *pool.map(roster_page, range(1, first['totalPages']))]
    roster, as_of = {}, set()
    for page, _ in pages:
        for row in page['content']:
            code = row['xxzqdm']
            if code in roster or row['xxfcbj'] != '2':
                raise ValueError(f'Invalid BSE security in current roster: {code}')
            roster[code] = (date.fromisoformat(row['fxssrq']).isoformat(), None)
            as_of.add(row['xxjsrq'])
    if len(roster) != first['totalElements'] or len(as_of) != 1:
        raise ValueError('Incomplete or mixed-date BSE roster')

    # The exchange publishes pre-opening Select Tier listing dates in its concordance.
    body, mapping_source = get('BSE-breadth-official', MAPPING, referer=BSE, refresh=refresh)
    mapping = {}
    for row in BeautifulSoup(body, 'html.parser').select('tr'):
        cells = [cell.get_text(strip=True) for cell in row.select('td')]
        if len(cells) == 5 and cells[-1].isdigit():
            year, month, day = map(int, cells[2].split('/'))
            mapping[cells[-1]] = (cells[-2], date(year, month, day).isoformat())
    if not mapping:
        raise ValueError('Empty BSE code concordance')
    for code, (first_day, _) in roster.items():
        if code in mapping and mapping[code][1] != first_day:
            raise ValueError(f'BSE listing date disagrees with code concordance: {code}')

    retired_source = legacy['roster_record']
    retired_html = checked_file(retired_source['path'], retired_source['digest'])
    for table in BeautifulSoup(retired_html, 'html.parser').select('table'):
        rows = table.select('tr')
        titles = [cell.get_text(strip=True) for cell in rows[0].select('th,td')] if rows else []
        if '北交所上市日' not in titles or not {'北交所终止上市日', '退市日'}.intersection(titles):
            continue
        for row in rows[1:]:
            data = dict(zip(titles, [cell.get_text(strip=True) for cell in row.select('td')]))
            code = data.get('股票代码', '')
            if not code.isdigit():
                continue
            last = data.get('退市日') or data['北交所终止上市日']
            start = data['北交所上市日'] if data['新三板精选层挂牌日'] == '不適用' else data['新三板精选层挂牌日']
            roster[code] = (date.fromisoformat(start[:10]).isoformat(), date.fromisoformat(last[:10]).isoformat())
            if code in mapping and roster[code][0] != mapping[code][1]:
                raise ValueError(f'BSE retired listing date mismatch: {code}')

    evidence = [source.__dict__ for _, source in pages] + [mapping_source.__dict__, retired_source]
    return roster, date.fromisoformat(as_of.pop()).isoformat(), evidence


def comparable_returns(code, trading_days, end, refresh):
    """Get the published return on the ex-rights reference price for every traded day."""
    start = BSE_START
    body, source = get('BSE-breadth-returns', 'https://datacenter-web.eastmoney.com/api/data/v1/get', {
        'reportName': 'RPT_VALUEANALYSIS_DET',
        'columns': 'SECUCODE,TRADE_DATE,CHANGE_RATE,CLOSE_PRICE,TRADE_MARKET',
        'filter': f"(SECUCODE=\"{code}.BJ\")(TRADE_DATE>='{start}')(TRADE_DATE<='{end}')",
        'pageSize': 1500, 'pageNumber': 1, 'sortColumns': 'TRADE_DATE', 'sortTypes': 1,
    }, refresh=refresh)
    payload = json.loads(body, parse_float=Decimal)
    sources = [[source.url, source.path, source.digest]]
    quotes = {}
    result = payload['result']
    if result is not None:
        if not payload['success'] or result['pages'] != 1 or result['count'] != len(result['data']):
            raise ValueError(f'Incomplete BSE valuation history: {code}')
        for row in result['data']:
            day = row['TRADE_DATE'][:10]
            if row['SECUCODE'] != code + '.BJ' or row['TRADE_MARKET'] != '069001017' or day in quotes:
                raise ValueError(f'Invalid BSE valuation row on {day}: {code}')
            if row['CHANGE_RATE'] is not None:
                quotes[day] = (row['CLOSE_PRICE'], row['CHANGE_RATE'])
    elif payload.get('code') != 9201:
        raise ValueError(f'Invalid BSE valuation response: {code}')

    missing = trading_days.difference(quotes)
    if missing:
        # The valuation archive omits some delisted securities. The daily Sohu quote
        # preserves both direction fields across its historical column-format change.
        body, source = get('BSE-breadth-returns-sohu', 'https://q.stock.sohu.com/hisHq', {
            'code': 'cn_' + code, 'start': start.replace('-', ''), 'end': max(trading_days).replace('-', ''),
            'period': 'd',
        }, 'https://q.stock.sohu.com', refresh)
        sources.append([source.url, source.path, source.digest])
        result, = json.loads(body)
        if result.get('status') != 0 or result.get('code') != 'cn_' + code:
            raise ValueError(f'Invalid Sohu quote identity: {code}')
        covered = set()
        for day, _, close, change, percent, *_ in result['hq']:
            if day not in missing:
                continue
            movement, rate = Decimal(change), Decimal(percent.removesuffix('%'))
            if day in covered or (movement > 0, movement < 0) != (rate > 0, rate < 0):
                raise ValueError(f'Inconsistent Sohu return on {day}: {code}')
            covered.add(day)
            quotes[day] = (Decimal(close), movement)
        if covered != missing:
            raise ValueError(f'Missing comparable BSE quotes: {code} {sorted(missing - covered)[:3]}')
    return quotes, sources


def collect_bars(roster, legacy, end, refresh):
    previous = {code: (url, path, digest) for code, url, path, digest in legacy['bars']}

    def fetch(code):
        start, delisted = roster[code]
        if code in previous and not refresh:
            url, path, digest = previous[code]
            data = json.loads(checked_file(path, digest))['data']
            lines = (data or {}).get('klines', [])
            query_start = parse_qs(urlsplit(url).query)['beg'][0]
            if (delisted or (lines and lines[-1].split(',')[0] >= end)) and (
                query_start <= max(start, BSE_START).replace('-', '') or
                (lines and lines[0].split(',')[0] <= max(start, BSE_START))
            ):
                return code, data, [url, path, digest]
        body, source = get('BSE-breadth-quotes', BARS, {
            'secid': '0.' + code, 'klt': 101, 'fqt': 0, 'beg': '20211115',
            'end': end.replace('-', ''), 'lmt': 3000, 'fields1': 'f1,f2,f3,f4,f5,f6',
            'fields2': 'f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61',
        }, 'https://quote.eastmoney.com/', refresh)
        return code, json.loads(body)['data'], [source.url, source.path, source.digest]

    def security_days(code):
        _, data, source = fetch(code)
        if data is not None and data['code'] != code:
            raise ValueError(f'BSE individual quote identity mismatch: {code}')
        first, last = roster[code]
        bars = {}
        for line in (data or {}).get('klines', []):
            day, _, close, _, _, volume, amount, *_ = line.split(',')
            if day < max(first, BSE_START) or day > end or (last and day >= last) or int(volume) <= 0:
                continue
            if day in bars:
                raise ValueError(f'Duplicate BSE bar: {day} {code}')
            bars[day] = (Decimal(close), from_cny(amount))
        if not bars:
            return code, source, [], {}
        returns, evidence = comparable_returns(code, set(bars), end, refresh)
        classified = {}
        for day, (close, amount) in bars.items():
            checked_close, change = returns[day]
            if checked_close != close:
                raise ValueError(f'BSE closing prices disagree on {day}: {code}')
            direction = 'unclassified_count' if day == first else (
                'up_count' if change > 0 else 'down_count' if change < 0 else 'flat_count')
            classified[day] = (amount, direction)
        return code, source, evidence, classified

    daily, inputs, return_inputs = defaultdict(dict), {}, {}
    with ThreadPoolExecutor(5) as pool:
        for code, source, evidence, classified in pool.map(security_days, sorted(roster)):
            inputs[code] = source
            return_inputs[code] = evidence
            for day, bar in classified.items():
                daily[day][code] = bar
    return daily, inputs, return_inputs


def reconcile(day, listed, turnover, official, roster, bars):
    rows = {row['xxzrlx']: row for row in official if row['rq'] == day.replace('-', '')}
    total = rows['2']
    traded = total.get('hqcjzs')
    if traded is None:
        other = rows['B']
        if (other['gpgsjs'], other['hqcjje']) != (total['gpgsjs'], total['hqcjje']):
            raise ValueError(f'BSE trading-count source mismatch: {day}')
        traded = other['hqcjzs']
    members = {code for code, (first, last) in roster.items()
               if first <= day and (last is None or day < last)}
    if len(members) != listed or listed != total['gpgsjs'] or from_cny(total['hqcjje']) != turnover:
        raise ValueError(f'BSE roster or official total mismatch: {day}')
    if not bars.keys() <= members or len(bars) != traded:
        raise ValueError(f'BSE coverage mismatch on {day}: {len(bars)} bars, {traded} traded')
    cents = [amount for amount, _ in bars.values()]
    difference = turnover - sum(cents)
    # Early Eastmoney individual amounts are truncated to whole yuan.
    if difference and not (all(c % 100 == 0 for c in cents) and 0 < difference < 100 * traded):
        raise ValueError(f'BSE turnover mismatch on {day}: {difference} cents')
    counts = Counter(label for _, label in bars.values())
    output = {metric: counts[metric] for metric in DIRECTIONS}
    if traded == listed:
        output['suspended_count'] = 0
    note = (f'按可比昨收的逐股涨跌方向，收盘价与未复权日线逐笔核对；上市{listed}只、实际成交{traded}只均与北交所日报一致；'
            f'个股金额合计较日报少{difference}分。开市前精选层平移股保留可比昨收，新股首日单列。')
    return output, note


def fill(db, refresh=False):
    """Upsert complete, reconciled breadth days; return the number of days processed."""
    reports = db.execute("""SELECT a.trade_date, l.value, a.value, s.raw_path, s.sha256, s.source_url
        FROM market_daily a JOIN market_daily l ON a.trade_date=l.trade_date AND a.scope_id=l.scope_id
        JOIN source_snapshot s ON s.snapshot_id=a.snapshot_id
        WHERE a.scope_id='BSE_TOTAL' AND a.metric='turnover' AND l.metric='listed_count'
          AND a.value IS NOT NULL AND l.value IS NOT NULL AND s.provider='BSE'
        ORDER BY a.trade_date""").fetchall()
    if not reports:
        return 0
    legacy = json.loads(BSE_OUTPUT.read_bytes())
    roster, roster_date, sources = memberships(legacy, refresh)
    end = reports[-1][0]
    if end > roster_date:
        raise ValueError(f'BSE listing snapshot ends on {roster_date}; refresh the roster for {end}')
    daily, files, returns = collect_bars(roster, legacy, end, refresh)
    evidence = {'rosters': sources, 'bars': files, 'comparable_returns': returns, 'exchange_daily': {}}
    validated = []
    for day, listed, turnover, path, digest, url in reports:
        official = jsonp(checked_file(path, digest))
        counts, note = reconcile(day, listed, turnover, official, roster, daily[day])
        evidence['exchange_daily'][day] = [url, path, digest]
        validated.extend((day, metric, value, note) for metric, value in counts.items())
    _, manifest = archive('BSE-breadth-reconciliation', LIST_PAGE, json.dumps(
        evidence, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode())
    with db:
        source = snapshot(db, manifest)
        db.executemany("""INSERT INTO market_daily VALUES('BSE_TOTAL',?,?,?,'reconstructed',?,?)
            ON CONFLICT(scope_id,trade_date,metric) DO UPDATE SET
                value=excluded.value,status=excluded.status,snapshot_id=excluded.snapshot_id,
                method_note=excluded.method_note WHERE market_daily.status != 'observed'""",
            [(day, metric, value, source, note) for day, metric, value, note in validated])
    return len(reports)

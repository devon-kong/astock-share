"""Archive and replay one close using the three official A-share rosters by count.

Run python -m stock_market.daily_breadth YYYY-MM-DD after the official totals are
available. Tencent supplies a live snapshot, so capture it on the trading day.
Subsequent runs check the saved files and work offline.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal
from hashlib import sha256
import json
import re
import sqlite3
from statistics import median

from .national_breadth_source import API, SCOPES, dabanke_counts, full_day_suspensions
from .pipeline import BREADTH, open_market_writer, snapshot
from .sources import ROOT, Snapshot, atomic_bytes, get, read_archive

DIRECTORY = ROOT / 'data/raw/daily-breadth'
SCOPE = {'SH': 'SSE_A', 'SZ': 'SZSE_A', 'BJ': 'BSE_TOTAL'}
RETURN_COLUMNS = 'SECUCODE,TRADE_DATE,CHANGE_RATE,CLOSE_PRICE,TRADE_MARKET'


def read_record(record):
    raw = read_archive(record['path'])
    if sha256(raw).hexdigest() != record['digest']:
        raise ValueError(f'原表校验失败 {record["path"]}')
    return raw


def report_rows(record, allow_empty=False):
    data = json.loads(read_record(record), parse_float=Decimal, parse_int=Decimal)
    if allow_empty and data['result'] is None and data['code'] == 9201 and data['message'] == '返回数据为空':
        return []
    result = data['result']
    if not data['success'] or not result or result['pages'] != 1 or result['count'] != len(result['data']):
        raise ValueError(f'原表不完整 {record["path"]}')
    return result['data']


def prices(record, day):
    result = {}
    for row in report_rows(record):
        code = row['SECUCODE']
        if (not re.fullmatch(r'(6\d{5}\.SH|[03]\d{5}\.SZ|\d{6}\.BJ)', code)
                or code in result or row['TRADE_DATE'][:10] != day or not row['CLOSE_PRICE']
                or row['CLOSE_PRICE'] <= 0):
            raise ValueError(f'逐股收盘代码、日期或价格错误 {code} {day}')
        result[code] = row
    return result


def acquire(day, previous):
    def source(name, params, provider):
        return get(provider, API, {'reportName': name, **params})[1].__dict__

    def valuation(date, columns):
        return source('RPT_VALUEANALYSIS_DET', {
            'columns': columns, 'filter': f"(TRADE_DATE='{date}')", 'pageSize': 6000, 'pageNumber': 1,
            'sortColumns': 'SECUCODE', 'sortTypes': 1}, 'national-breadth-valuations')

    sources = {
        'valuations': valuation(day, 'ALL'), 'previous_valuations': valuation(previous, RETURN_COLUMNS),
        'ipos': source('RPTA_APP_IPOAPPLY', {'columns': 'ALL', 'filter': f"(LISTING_DATE='{day}')",
                        'pageSize': 500}, 'national-breadth-ipo'),
        'suspensions': source('RPT_CUSTOM_SUSPEND_DATA_INTERFACE', {
            'columns': 'ALL', 'filter': f"""(MARKET="全部")(DATETIME='{day}')""", 'pageSize': 100},
            'national-breadth-suspensions'),
        'distributions': source('RPT_SHAREBONUS_DET', {
            'columns': 'ALL', 'filter': f"(EX_DIVIDEND_DATE='{day}')", 'pageSize': 200},
            'daily-breadth-dividend'),
        'dabanke': get('national-breadth-dabanke',
                       'https://www.dabanke.com/index-' + day.replace('-', '') + '.html')[1].__dict__,
    }
    codes = sorted(prices(sources['valuations'], day))

    def tencent(batch):
        symbols = ','.join(code[-2:].lower() + code[:6] for code in batch)
        return get('daily-quotes-tencent', 'https://qt.gtimg.cn/q=' + symbols, {'date': day})[1].__dict__

    with ThreadPoolExecutor(4) as pool:
        sources['tencent'] = list(pool.map(tencent, (codes[i:i+200] for i in range(0, len(codes), 200))))
    return sources


def tencent_quotes(records, day):
    quotes = {}
    for record in records:
        for line in read_record(record).decode('gb18030').splitlines():
            fields = line.split('~')
            ticker = fields[2] + '.' + fields[0][2:4].upper()
            stamp = fields[30]
            if (not re.fullmatch(day.replace('-', '') + r'\d{6}', stamp) or stamp[8:] < '150000'
                    or ticker in quotes or fields[0][4:10] != fields[2]):
                raise ValueError(f'腾讯行情非指定收盘、重复或标识错误 {day} {ticker}')
            close, volume, amount = map(Decimal, fields[35].split('/'))
            reference = Decimal(fields[4])
            if (close != Decimal(fields[3]) or volume != Decimal(fields[6]) or amount < 0
                    or volume < 0 or bool(volume) != bool(amount) or reference <= 0):
                raise ValueError(f'腾讯成交价、量、额或参考价异常 {day} {ticker}')
            quotes[ticker] = close, reference, volume, amount
    return quotes


def official_anchors(db, day):
    official = {}
    for scope, metric, value, provider, digest in db.execute("""
        SELECT scope_id,metric,value,provider,sha256 FROM market_daily JOIN source_snapshot USING(snapshot_id)
        WHERE trade_date=? AND scope_id IN ('SSE_A','SZSE_A','BSE_TOTAL')
          AND metric IN ('listed_count','turnover') AND value IS NOT NULL""", (day,)):
        if provider not in SCOPES[scope]:
            raise ValueError(f'非交易所日报 {scope} {day} {metric}')
        official.setdefault(scope, {})[metric] = {'value': value, 'source': digest}
    if set(official) != set(SCOPES) or any(len(row) != 2 for row in official.values()):
        raise ValueError(f'{day} 尚无三所当日挂牌与成交额日报')
    return official


def analyze(day, previous, sources, official):
    current = prices(sources['valuations'], day)
    prior = prices(sources['previous_valuations'], previous)
    quotes = tencent_quotes(sources['tencent'], day)
    if quotes.keys() != current.keys():
        raise ValueError(f'{day} 腾讯与东财证券代码不一致')
    suspension_data = json.loads(read_record(sources['suspensions']))
    if suspension_data['result'] is None:
        report_rows(sources['suspensions'], allow_empty=True)
        suspended = set()
    else:
        suspended = full_day_suspensions(suspension_data, day)
    if suspended != {code for code, (_, _, vol, _) in quotes.items() if not vol}:
        raise ValueError(f'{day} 无成交证券与全天停牌区间不一致')

    ipos = {r['SECUCODE']: r for r in report_rows(sources['ipos'], allow_empty=True)}
    if (current.keys() - prior.keys() != ipos.keys() or suspended & ipos.keys()
            or any(r['LISTING_DATE'][:10] != day for r in ipos.values())):
        raise ValueError(f'{day} 新增证券与上市首日清单不符')
    dividends = {r['SECUCODE']: r for r in report_rows(sources['distributions'], allow_empty=True)}
    if any(r['EX_DIVIDEND_DATE'][:10] != day for r in dividends.values()):
        raise ValueError(f'{day} 除权除息清单日期不符')
    counts = {scope: Counter() for scope in SCOPES}
    amounts, adjusted, rounded = Counter(), {}, Counter()
    returns = {scope: [] for scope in SCOPES}
    for code, row in current.items():
        scope = SCOPE[code[-2:]]
        close, ref, volume, amount = quotes[code]
        counts[scope]['listed_count'] += 1
        amounts[scope] += amount
        if close != row['CLOSE_PRICE']:
            raise ValueError(f'{day} {code} 两源收盘不符')
        if not volume:
            counts[scope]['suspended_count'] += 1
            continue
        rate = row['CHANGE_RATE']
        if rate is None or abs(100 * (close / ref - 1) - rate) > Decimal('.000001'):
            raise ValueError(f'{day} {code} 参考价重算涨跌幅与东财不符')
        shown = round(rate, 2)
        rounded['up_count' if shown > 0 else 'down_count' if shown < 0 else 'flat_count'] += 1
        if code in ipos:
            if ref != ipos[code]['ISSUE_PRICE'] or close != ipos[code]['CLOSE_PRICE']:
                raise ValueError(f'{day} {code} 首日发行价或收盘价不符')
            counts[scope]['unclassified_count'] += 1
            continue
        prior_close = prior[code]['CLOSE_PRICE']
        if prior_close != ref:
            if code not in dividends:
                raise ValueError(f'{day} {code} 参考价变化缺少可核对的除权除息记录')
            adjusted[code] = {'prior_close': str(prior_close), 'reference': str(ref), 'close': str(close),
                              'change_pct': str(rate), 'plan': dividends[code]['IMPL_PLAN_PROFILE']}
        returns[scope].append(rate)
        counts[scope]['up_count' if rate > 0 else 'down_count' if rate < 0 else 'flat_count'] += 1

    published, universe = dabanke_counts(read_record(sources['dabanke']), day)
    if universe != len(current) or rounded != Counter(published):
        raise ValueError(f'{day} 打板客收盘挂牌数或有效涨跌家数与逐股行情不符')
    distribution = {}
    for scope, cnt in counts.items():
        amount = official[scope]['turnover']['value']
        if (cnt['listed_count'] != official[scope]['listed_count']['value']
                or sum(cnt[m] for m in BREADTH) != cnt['listed_count']
                or not Decimal('.995') <= amounts[scope] * 100 / amount <= Decimal('1.005')):
            raise ValueError(f'{day} {scope} 逐股计数、成交额与官方日报对账失败')
        distribution[scope] = {m: cnt[m] for m in ('listed_count', *BREADTH)}
    returns['SHSZ_A'] = returns['SSE_A'] + returns['SZSE_A']
    stats = {scope: {'comparable': len(values), 'median_pct': str(median(values)),
                     'above3': sum(pct > 3 for pct in values), 'below3': sum(pct < -3 for pct in values)}
             for scope, values in returns.items()}
    return {'trade_date': day, 'previous_session': previous, 'official': official, 'by_scope': distribution,
            'return_distribution': stats, 'suspended': sorted(suspended), 'first_listings': sorted(ipos),
            'adjusted_reference_prices': adjusted, 'dabanke_published': published,
            'security_turnover_cny': {scope: str(total) for scope, total in amounts.items()}, 'sources': sources}


def collect(db, day):
    official = official_anchors(db, day)
    previous = db.execute("SELECT max(day) FROM calendar_day WHERE calendar_code='SSE' AND day<? "
                          "AND session IN ('full','half')", (day,)).fetchone()[0]
    if not previous:
        raise ValueError(f'{day} 缺少前一交易日历')
    path = DIRECTORY / (day + '.json')
    sources = json.loads(path.read_bytes())['sources'] if path.is_file() else acquire(day, previous)
    result = analyze(day, previous, sources, official)
    atomic_bytes(path, (json.dumps(result, indent=2, ensure_ascii=False) + '\n').encode())
    return result


def ingest(db, day):
    result = collect(db, day)
    sources = result['sources']
    note = (f'东财未舍入涨跌幅；腾讯同日成交、收盘与可比参考价逐股核对；交易所挂牌与成交额对账。'
            f'全天停牌和首日单列。校验清单 data/raw/daily-breadth/{day}.json')
    with db:
        for key, entry in sources.items():
            for record in (entry if key == 'tencent' else [entry]):
                snapshot(db, Snapshot(**record))
        source_id = snapshot(db, Snapshot(**sources['valuations']))
        for scope, counts in result['by_scope'].items():
            db.executemany("""
                INSERT INTO market_daily(scope_id,trade_date,metric,value,status,snapshot_id,method_note)
                VALUES(?,?,?,?,'reconstructed',?,?) ON CONFLICT(scope_id,trade_date,metric) DO UPDATE SET
                    value=excluded.value,status=excluded.status,snapshot_id=excluded.snapshot_id,
                    method_note=excluded.method_note WHERE market_daily.status<>'observed' OR market_daily.value IS NULL
                """, [(scope, day, m, counts[m], source_id, note) for m in BREADTH])
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('day')
    parser.add_argument('--apply', action='store_true', help='写入 SQLite 的三个交易所涨跌家数')
    args = parser.parse_args()
    path = ROOT / 'data/market.sqlite'
    connection = open_market_writer(path) if args.apply else sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)
    with closing(connection) as db, db:
        result = (ingest if args.apply else collect)(db, args.day)
    print(json.dumps(result['by_scope'], ensure_ascii=False))

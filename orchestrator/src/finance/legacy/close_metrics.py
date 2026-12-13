"""Independent, dated market aggregates when the detailed industry archive is incomplete."""
import gzip
import json
import sqlite3
import sys
import threading
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime
from zoneinfo import ZoneInfo
from decimal import Decimal
from statistics import median

import requests
from stock_market.daily_breadth import (API, DIRECTORY as BREADTH_DIRECTORY, SCOPE, collect as collect_breadth,
                                        official_anchors, prices, read_record, report_rows, tencent_quotes)
from stock_market.daily_structure import style_returns
from stock_market.money_flow import BUCKETS, board_for, cents, close_amounts, industries
from stock_market.national_breadth_source import full_day_suspensions
from stock_market.payload_codec import encode_payload
from stock_market.pipeline import open_market_writer
from stock_market.sources import ROOT, atomic_bytes, get

DIRECTORY = ROOT / 'data/raw/review-close'
FLOWS = 'https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssl_qsfx_lscjfb'
CLIENT = threading.local()


def pack(path, value):
    atomic_bytes(path, gzip.compress(json.dumps(value, separators=(',', ':')).encode(), mtime=0))


def publish(db, day, kind, payload):
    with db:
        db.execute('CREATE TABLE IF NOT EXISTS vra_review_close (trade_date TEXT, kind TEXT, payload TEXT, '
                   'PRIMARY KEY(trade_date,kind)) WITHOUT ROWID')
        db.execute('INSERT INTO vra_review_close VALUES (?,?,?) ON CONFLICT (trade_date,kind) DO UPDATE SET '
                   'payload=excluded.payload WHERE vra_review_close.payload IS NOT excluded.payload',
                   (day, kind, encode_payload(json.dumps(payload))))


def report(name, params, provider):
    return vars(get(provider, API, {'reportName': name, **params})[1])


def sample(db, day):
    path = DIRECTORY / (day + '-roster.json.gz')
    if path.exists():
        return json.loads(gzip.decompress(path.read_bytes()))
    official = official_anchors(db, day)
    val = report('RPT_VALUEANALYSIS_DET', dict(columns='ALL', filter=f"(TRADE_DATE='{day}')",
                 pageSize=6000, pageNumber=1, sortColumns='SECUCODE', sortTypes=1), 'national-breadth-valuations')
    ipo = report('RPTA_APP_IPOAPPLY', dict(columns='ALL', filter=f"(LISTING_DATE='{day}')", pageSize=500), 'national-breadth-ipo')
    first = {r['SECUCODE'] for r in report_rows(ipo, allow_empty=True) if r['LISTING_DATE'][:10] == day}
    rows = prices(val, day)
    codes = sorted(rows)
    def quotes(batch):
        symbols = ','.join(code[-2:].lower()+code[:6] for code in batch)
        return vars(get('daily-quotes-tencent', 'https://qt.gtimg.cn/q='+symbols, {'date': day})[1])
    with ThreadPoolExecutor(4) as pool:
        refs = list(pool.map(quotes, [codes[i:i+200] for i in range(0,len(codes),200)]))
    bars = tencent_quotes(refs, day)
    if bars.keys() != rows.keys() or not first <= rows.keys():
        raise ValueError('两源证券名录或新股名单不一致')
    totals, counts, stocks = Counter(), Counter(), {}
    for code, row in rows.items():
        close, base, vol, amount = bars[code]
        scope = SCOPE[code[-2:]]
        totals[scope] += amount
        counts[scope] += 1
        rate = row['CHANGE_RATE']
        if close != row['CLOSE_PRICE'] or (vol and (rate is None or abs(100*(close/base-1)-rate)>Decimal('.000001'))):
            raise ValueError(f'{day} {code} 收盘与涨跌幅核对失败')
        stocks[code] = [str(close), str(rate) if vol and code not in first else None, bool(vol)]
    for scope, anchor in official.items():
        ratio = totals[scope]*100/Decimal(str(anchor['turnover']['value']))
        if counts[scope] != anchor['listed_count']['value'] or not Decimal('.995') <= ratio <= Decimal('1.005'):
            raise ValueError(f'{day} {scope} 挂牌数或成交额与交易所不符')
    result = dict(day=day, stocks=stocks, official=official, sources=[val,ipo,*refs])
    pack(path, result)
    return result


def distribution(db, day):
    if (BREADTH_DIRECTORY/(day+'.json')).is_file():
        result = collect_breadth(db, day)
        breadth = {}
        for exchange in ('SSE', 'SZSE'):
            counts = result['by_scope'][exchange+'_A']
            stats = result['return_distribution'][exchange+'_A']
            breadth[exchange] = dict(up=counts['up_count'], down=counts['down_count'], flat=counts['flat_count'],
                                     covered=stats['comparable'], listed=counts['listed_count'],
                                     median=float(stats['median_pct']), above3=stats['above3'], below3=stats['below3'])
        breadth['combinedMedian'] = float(result['return_distribution']['SHSZ_A']['median_pct'])
        publish(db, day, 'breadth', breadth)
        return
    rows = sample(db, day)['stocks']
    by = {scope:[Decimal(rate) for code, (_,rate,_) in rows.items() if code.endswith(suffix) and rate is not None]
          for scope,suffix in [('SSE','.SH'),('SZSE','.SZ')]}
    breadth = {k:dict(covered=len(v), median=float(median(v)), above3=sum(x>3 for x in v),
                      below3=sum(x< -3 for x in v)) for k,v in by.items()}
    breadth['combinedMedian'] = float(median(by['SSE']+by['SZSE']))
    publish(db,day,'breadth',breadth)


def style(db, day):
    dates = [r[0] for r in db.execute("SELECT day FROM calendar_day WHERE calendar_code='SSE' AND "
             "session IN ('full','half') AND day<=? ORDER BY day DESC LIMIT 6",(day,))][::-1]
    if len(dates)!=6 or dates[-1]!=day:
        raise ValueError('缺少指数所需六个连续交易日')
    values, refs = style_returns(dates)
    publish(db, day, 'style', dict(values=values,sources=refs))


def history_sample(db, day):
    """Use the dated roster and full-day halt disclosures, never a live quote for a past day."""
    official = official_anchors(db, day)
    val = report('RPT_VALUEANALYSIS_DET', dict(columns='ALL', filter=f"(TRADE_DATE='{day}')",
                 pageSize=6000, pageNumber=1, sortColumns='SECUCODE', sortTypes=1), 'national-breadth-valuations')
    halt = report('RPT_CUSTOM_SUSPEND_DATA_INTERFACE', dict(columns='ALL', pageSize=100,
                  filter=f"""(MARKET="全部")(DATETIME='{day}')"""), 'national-breadth-suspensions')
    rows = prices(val, day)
    suspended = full_day_suspensions(json.loads(read_record(halt)), day) if report_rows(halt, allow_empty=True) else set()
    ipo = report('RPTA_APP_IPOAPPLY', dict(columns='ALL', filter=f"(LISTING_DATE='{day}')", pageSize=500), 'national-breadth-ipo')
    new = {r['SECUCODE'] for r in report_rows(ipo, allow_empty=True)}
    counts = Counter(SCOPE[code[-2:]] for code in rows)
    if not (suspended | new) <= rows.keys() or any(counts[k] != v['listed_count']['value'] for k,v in official.items()):
        raise ValueError(f'{day} 挂牌名录不完整')
    excluded = suspended | new
    return {code: [str(r['CLOSE_PRICE']), r['CHANGE_RATE'] if code not in excluded else None,
                   code not in suspended] for code,r in rows.items()}


def sina_request(url, params):
    if not hasattr(CLIENT, 'session'):
        CLIENT.session = requests.Session()
        retry = requests.adapters.Retry(total=2, backoff_factor=.4, status_forcelist=[429, 502, 503, 504])
        CLIENT.session.mount('https://', requests.adapters.HTTPAdapter(max_retries=retry))
    response = CLIENT.session.get(url, params=params, timeout=(5,12))
    response.raise_for_status()
    return response.json()


def dated_fund_row(symbol, day, size):
    page, before = 1, None
    while True:
        rows = sina_request(FLOWS, dict(daima=symbol, num=size, page=page, sort='opendate', asc=0))
        matches = [r for r in rows if r['opendate'] == day]
        if len(matches) == 1:
            return matches[0]
        if matches or len(rows) < size or rows[-1]['opendate'] <= day or (before and rows[-1]['opendate'] >= before):
            raise ValueError(f'{symbol} 缺少唯一的 {day} 新浪分档')
        page, before = page+1, rows[-1]['opendate']


def funds(db, day):
    now = datetime.now(ZoneInfo('Asia/Shanghai'))
    today = now.date().isoformat()
    if day > today or (day == today and now.hour < 15):
        raise ValueError('资金明细尚未收盘')
    roster_path = DIRECTORY / (day+'-roster.json.gz')
    stocks = sample(db,day)['stocks'] if day == today or roster_path.exists() else history_sample(db,day)
    path = DIRECTORY / (day+'-sina.json.gz')
    records = json.loads(gzip.decompress(path.read_bytes())) if path.exists() else {}
    sides_path = DIRECTORY / (day+'-sina-sides.json.gz')
    saved_sides = json.loads(gzip.decompress(sides_path.read_bytes())) if sides_path.exists() else {}
    # Older cached bodies have no per-symbol timestamp or original reference.
    # They cannot establish same-session single-side coverage.
    sides = {}
    for code, ref in saved_sides.items():
        if 'fetched' not in ref:
            continue
        stamp = datetime.fromisoformat(ref['fetched']).astimezone(ZoneInfo('Asia/Shanghai'))
        if stamp.date().isoformat() == day and stamp.hour >= 15:
            sides[code] = ref
    active = {s for s,(_,_,traded) in stocks.items() if traded}
    history_size = max(3, (now.date()-date.fromisoformat(day)).days+2)
    for dest, saved, current in [(path,records,False),(sides_path,sides,True)]:
        pending = sorted(active-saved.keys())
        if not pending:
            continue
        if current and (day!=now.date().isoformat() or now.hour<15):
            continue
        def fetch(code):
            symbol = code[-2:].lower()+code[:6]
            if not current:
                return code, dated_fund_row(symbol, day, min(history_size,500))
            body, ref = get('Sina-moneyflow-close', FLOWS.rsplit('.',1)[0]+'.ssi_ssfx_flzjtj',
                            {'daima':symbol}, refresh=True, pointer=False)
            stamp = datetime.fromisoformat(ref.fetched).astimezone(ZoneInfo('Asia/Shanghai'))
            if stamp.date().isoformat() != day or stamp.hour < 15:
                raise ValueError('新浪单边不是同日盘后原件')
            close_amounts(json.loads(body), records[code])
            return code,vars(ref)
        try:
            with ThreadPoolExecutor(6) as pool:
                for i,(code,row) in enumerate(pool.map(fetch,pending),1):
                    saved[code]=row
                    if i%500==0:
                        pack(dest,saved)
        except (requests.RequestException, ValueError, KeyError):
            if not current:
                raise
        finally:
            pack(dest,saved)
    if records.keys()!=active or not sides.keys() <= active:
        raise ValueError('逐股资金样本未齐')
    labels = industries()
    labels = labels[max(d for d in labels if d <= day)]
    details = []
    result = defaultdict(Counter)
    for code,row in records.items():
        if row['opendate']!=day:
            raise ValueError(f'{code} 新浪日期或收盘价无法核对')
        amounts_by_side = close_amounts(json.loads(read_record(sides[code])),row) if code in sides else None
        net = cents(row['netamount'])
        nets = [cents(row[f'r{i}_net']) for i in range(4)]
        amounts = [cents(row[f'r{i}']) for i in range(4)]
        if abs(sum(nets)-net)>4 or any(a<0 or abs(n)>a+1 for n,a in zip(nets,amounts)):
            raise ValueError(f'{code} 分档资金未闭合')
        metrics = dict(net_minor=net, **{k+'_net_minor':n for k,n in zip(BUCKETS,nets)},
                       **{k+'_amount_minor':a for k,a in zip(BUCKETS,amounts)})
        if amounts_by_side:
            for i,k in enumerate(BUCKETS):
                metrics[k+'_in_minor'] = amounts_by_side[i]
                metrics[k+'_out_minor'] = amounts_by_side[4+i]
        symbol = code[-2:].lower()+code[:6]
        rate = stocks[code][1]
        details.append((day,symbol,SCOPE[code[-2:]],board_for(symbol),labels.get(symbol,'未分类'),
                        net,*nets[:2],*amounts,float(rate) if rate is not None else None))
        metrics['price_differences'] = int(Decimal(row['trade'])!=Decimal(stocks[code][0]))
        metrics['traded_count'] = 1
        for scope in ('ALL_A',SCOPE[code[-2:]]):
            result[scope].update(metrics)
    for code in stocks.keys()-active:
        symbol = code[-2:].lower()+code[:6]
        details.append((day,symbol,SCOPE[code[-2:]],board_for(symbol),labels.get(symbol,'未分类'),
                        0,0,0,0,0,0,0,None))
    for scope, metrics in result.items():
        codes = active if scope == 'ALL_A' else {code for code in active if SCOPE[code[-2:]] == scope}
        if not codes <= sides.keys():
            for k in BUCKETS:
                metrics.pop(k+'_in_minor', None)
                metrics.pop(k+'_out_minor', None)
        metrics['sides_complete'] = int(codes <= sides.keys())
        metrics['same_day_sides'] = len(codes & sides.keys())
    with db:
        db.execute('''CREATE TABLE IF NOT EXISTS vra_stock_flow (
            trade_date TEXT, symbol TEXT, scope_id TEXT, board TEXT, industry TEXT,
            net_minor INTEGER, super_net_minor INTEGER, large_net_minor INTEGER,
            super_amount_minor INTEGER, large_amount_minor INTEGER, small_amount_minor INTEGER,
            retail_amount_minor INTEGER, return_pct REAL, PRIMARY KEY(trade_date,symbol)) WITHOUT ROWID''')
        db.execute('DELETE FROM vra_stock_flow WHERE trade_date=?', (day,))
        db.executemany('INSERT INTO vra_stock_flow VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',details)
        publish(db,day,'funds',result)
    if day == today and sides.keys() != active:
        raise ValueError(f'逐股净额与行业资金已归档；当日单边买卖明细只核齐 {len(sides)}/{len(active)}')


def collect(kind, day):
    with closing(open_market_writer(ROOT/'data/market.sqlite')) as db, db:
        if kind == 'funds' and db.execute('SELECT 1 FROM stock_money_flow_daily WHERE trade_date=? LIMIT 1',(day,)).fetchone():
            return
        errors = []
        for fn in ([style,distribution] if kind=='structure' else [funds]):
            try:
                fn(db,day)
            except Exception as exc:
                errors.append(str(exc))
        if errors:
            raise ValueError('；'.join(errors))


def collect_fund_range(start, end):
    with sqlite3.connect(ROOT/'data/market.sqlite') as db:
        days = [row[0] for row in db.execute("SELECT day FROM calendar_day WHERE calendar_code='SSE' "
                "AND session IN ('full','half') AND day BETWEEN ? AND ? ORDER BY day DESC", (start,end))]
    for day in days:
        collect('funds',day)


if __name__=='__main__':
    collect(*sys.argv[1:])

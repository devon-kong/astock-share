"""Independent, dated market aggregates when the detailed industry archive is incomplete."""
import gzip
import json
import sqlite3
import sys
import threading
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo
from decimal import Decimal
from statistics import median

import requests
from stock_market.daily_breadth import API, SCOPE, official_anchors, prices, report_rows, tencent_quotes
from stock_market.daily_structure import style_returns
from stock_market.money_flow import BUCKETS, cents, close_amounts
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
        db.execute('INSERT OR REPLACE INTO vra_review_close VALUES (?,?,?)', (day, kind, json.dumps(payload)))


def sample(db, day):
    path = DIRECTORY / (day + '-roster.json.gz')
    if path.exists():
        return json.loads(gzip.decompress(path.read_bytes()))
    official = official_anchors(db, day)
    def report(name, params, provider):
        return vars(get(provider, API, {'reportName': name, **params})[1])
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


def funds(db, day):
    stocks = sample(db,day)['stocks']
    path = DIRECTORY / (day+'-sina.json.gz')
    records = json.loads(gzip.decompress(path.read_bytes())) if path.exists() else {}
    sides_path = DIRECTORY / (day+'-sina-sides.json.gz')
    sides = json.loads(gzip.decompress(sides_path.read_bytes())) if sides_path.exists() else {}
    active = {s for s,(_,_,traded) in stocks.items() if traded}
    now = datetime.now(ZoneInfo('Asia/Shanghai'))
    for dest, saved, current in [(path,records,False),(sides_path,sides,True)]:
        pending = sorted(active-saved.keys())
        if not pending:
            continue
        if current and (day!=now.date().isoformat() or now.hour<15):
            raise ValueError('新浪买卖明细须在本交易日收盘后留存')
        def fetch(code):
            if not hasattr(CLIENT,'session'):
                CLIENT.session = requests.Session()
            params = dict(daima=code[-2:].lower()+code[:6])
            url = FLOWS
            if current:
                url = FLOWS.rsplit('.',1)[0]+'.ssi_ssfx_flzjtj'
            else:
                params.update(num=3,page=1,sort='opendate',asc=0)
            response = CLIENT.session.get(url, params=params, timeout=(5,12))
            response.raise_for_status()
            rows = response.json()
            if current:
                close_amounts(rows, records[code])
                return code,rows
            matches = [r for r in rows if r['opendate']==day]
            if len(matches)!=1:
                raise ValueError(f'{code} 缺少 {day} 的新浪分档')
            return code,matches[0]
        try:
            with ThreadPoolExecutor(6) as pool:
                for i,(code,row) in enumerate(pool.map(fetch,pending),1):
                    saved[code]=row
                    if i%500==0:
                        pack(dest,saved)
        finally:
            pack(dest,saved)
    if records.keys()!=active or sides.keys()!=active:
        raise ValueError('逐股资金样本未齐')
    result = defaultdict(Counter)
    for code,row in records.items():
        if row['opendate']!=day:
            raise ValueError(f'{code} 新浪日期或收盘价无法核对')
        amounts_by_side = close_amounts(sides[code],row)
        buys, sells = amounts_by_side[:4], amounts_by_side[4:]
        net = cents(row['netamount'])
        nets = [cents(row[f'r{i}_net']) for i in range(4)]
        amounts = [cents(row[f'r{i}']) for i in range(4)]
        if abs(sum(nets)-net)>4 or any(a<0 or abs(n)>a+1 for n,a in zip(nets,amounts)):
            raise ValueError(f'{code} 分档资金未闭合')
        metrics = dict(net_minor=net, **{k+'_net_minor':n for k,n in zip(BUCKETS,nets)},
                       **{k+'_amount_minor':a for k,a in zip(BUCKETS,amounts)})
        for i,k in enumerate(BUCKETS):
            metrics[k+'_in_minor'] = buys[i]
            metrics[k+'_out_minor'] = sells[i]
        metrics['price_differences'] = int(Decimal(row['trade'])!=Decimal(stocks[code][0]))
        metrics['traded_count'] = 1
        for scope in ('ALL_A',SCOPE[code[-2:]]):
            result[scope].update(metrics)
    publish(db,day,'funds',result)


def collect(kind, day):
    with sqlite3.connect(ROOT/'data/market.sqlite') as db:
        errors = []
        for fn in ([style,distribution] if kind=='structure' else [funds]):
            try:
                fn(db,day)
            except Exception as exc:
                errors.append(str(exc))
        if errors:
            raise ValueError('；'.join(errors))


if __name__=='__main__':
    collect(*sys.argv[1:])

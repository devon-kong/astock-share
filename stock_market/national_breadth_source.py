"""Build an auditable national cross-check without writing market_daily.

Run with python -m stock_market.national_breadth_source. The dated evidence
covers the remaining 40 sessions after the September 2026 PIT release.
"""
from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
import re
import sqlite3

from bs4 import BeautifulSoup
from pypdf import PdfReader

from .sources import ROOT, atomic_bytes, get

START = '2026-09-25'
END = '2026-11-27'
API = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
OUTPUT = ROOT / 'data/raw/national-breadth/reference.json'
METRICS = ('up_count', 'flat_count', 'down_count')
SCOPES = {'SSE_A': {'SSE'}, 'SZSE_A': {'SZSE', 'SZSE-day-xlsx'}, 'BSE_TOTAL': {'BSE'}}
SUSPEND_NOTICE = 'https://static.cninfo.com.cn/finalpage/2026-08-29/1225533920.PDF'
RESUME_NOTICE = 'https://static.cninfo.com.cn/finalpage/2026-09-21/1225575962.PDF'


def yyqyx_counts(raw, day):
    page = BeautifulSoup(raw, 'html.parser', from_encoding='utf-8')
    market = page.select_one('h2#market')
    if market is None or not page.h1 or day not in page.h1.get_text():
        raise ValueError(f'{day}: 大波浪页面日期或大盘区块不匹配')
    card = market.parent
    contents = card.get_text('', strip=True)
    if (not contents.startswith('大盘' + day)
            or '按日线涨跌幅统计' not in contents
            or '含北交所，停牌股当日不进日线表因此不计入' not in contents):
        raise ValueError(f'{day}: 大波浪收盘统计口径不匹配')
    if f'收盘后统计，交易日 {day}' not in page.get_text('', strip=True):
        raise ValueError(f'{day}: 缺少指定日期收盘标记')
    legend = card.select_one('.blegend')
    counts = re.fullmatch(r'上涨(\d+)只（[\d.]+%）平盘(\d+)只下跌(\d+)只',
                          re.sub(r'[\s,]', '', legend.get_text()) if legend else '')
    if not counts:
        raise ValueError(f'{day}: 上涨、平盘、下跌只数不全')
    return dict(zip(METRICS, map(int, counts.groups()), strict=True))


def dabanke_counts(raw, day):
    page = BeautifulSoup(raw, 'html.parser', from_encoding='utf-8')
    section = page.select_one('section.home-market-distribution')
    if section is None:
        raise ValueError(f'{day}: 缺少全市场分布')
    meta = section.select_one('.home-market-meta')
    if (meta.select_one('span').get_text(strip=True) != day
            or '沪深京 A 股 · 含 ST' not in meta.get_text(' ', strip=True)
            or not meta.select_one('.is-final')
            or meta.select_one('.is-final').get_text(strip=True) != '收盘数据'):
        raise ValueError(f'{day}: 打板客日期、范围或状态有误')
    n = re.search(r'有效\s*(\d+)\s*/\s*(\d+)', meta.get_text(' ', strip=True))
    if not n:
        raise ValueError(f'{day}: 缺少有效数及样本数')
    counts = {m: int(section.select_one(f'.market-total-{k} strong').get_text(strip=True))
              for m, k in zip(METRICS, ('rise', 'flat', 'fall'), strict=True)}
    if sum(counts.values()) != int(n[1]):
        raise ValueError(f'{day}: 打板客三项之和与有效数不匹配')
    return counts, int(n[2])


def full_day_suspensions(payload, day):
    rows = payload['result']['data']
    if not payload['success'] or payload['result']['count'] != len(rows):
        raise ValueError(f'{day}: 停复牌结果不完整')
    # This endpoint also returns later events for the same security and
    # temporary intraday halts. Use the actual interval, not the request date.
    return {row['SECUCODE'] for row in rows if row['SECURITY_TYPE_CODE'] == '058001001'
            and row['SUSPEND_START_TIME'] <= day + ' 09:30:00'
            and (not row['SUSPEND_END_TIME'] or row['SUSPEND_END_TIME'] >= day + ' 15:00:00')}


def check_security_returns(raw, day, official, suspended, ipos, published, other):
    """Resolve direction changes lost when a provider displays two decimals."""
    result = json.loads(raw, parse_float=Decimal)['result']
    rows = result['data']
    if result['count'] != len(rows) or result['pages'] != 1:
        raise ValueError(f'{day}: 有效证券行情分页不全')
    by_scope = {scope: Counter() for scope in official}
    mapping = {'SH': 'SSE_A', 'SZ': 'SZSE_A', 'BJ': 'BSE_TOTAL'}
    exact, rounded = Counter(), Counter()
    changed = {}
    seen = set()

    def direction(pct):
        return 'up_count' if pct > 0 else 'down_count' if pct < 0 else 'flat_count'

    for row in rows:
        ticker, pct = row['SECUCODE'], row['CHANGE_RATE']
        if row['TRADE_DATE'][:10] != day or ticker in seen or pct is None:
            raise ValueError(f'{day} {ticker}: 逐股记录无涨跌幅、重复或日期错误')
        seen.add(ticker)
        counts = by_scope[mapping[ticker[-2:]]]
        counts['listed_count'] += 1
        if ticker in suspended:
            counts['suspended_count'] += 1
            continue
        label = direction(pct)
        shown = direction(round(pct, 2))
        exact[label] += 1
        rounded[shown] += 1
        if label != shown:
            changed[ticker] = str(pct)
        if ticker in ipos:
            if label != ipos[ticker]['direction']:
                raise ValueError(f'{day} {ticker}: 个股方向与上市首日不匹配')
            counts['unclassified_count'] += 1
        else:
            counts[label] += 1
    if ((set(ipos) | suspended) - seen
            or any(counts['listed_count'] != official[scope]['listed'] for scope, counts in by_scope.items())
            or exact != Counter(published) or rounded != Counter(other)):
        raise ValueError(f'{day}: 高精度逐股数据未能重现双方收盘统计')
    return {'by_scope': {scope: {m: counts[m] for m in (*METRICS, 'unclassified_count',
                      'suspended_count', 'listed_count')} for scope, counts in by_scope.items()},
            'nonzero_returns_rounded_to_zero_pct': changed}


def collect(db):
    sources = {}

    def evidence(provider, url, params=None):
        body, source = get('national-breadth-' + provider, url, params)
        if sha256(body).hexdigest() != source.digest:
            raise ValueError(f'原始快照与摘要不匹配: {source.path}')
        sources[source.digest] = {'url': source.url, 'raw_path': source.path, 'fetched_at': source.fetched}
        return body, source.digest

    ipo_raw, ipo_source = evidence('ipo', API, {
        'reportName': 'RPTA_APP_IPOAPPLY', 'columns': 'ALL',
        'filter': f"(LISTING_DATE>='{START}')(LISTING_DATE<='{END}')",
        'sortColumns': 'LISTING_DATE,SECURITY_CODE', 'sortTypes': '1,1', 'pageSize': '500'})
    payload = json.loads(ipo_raw)
    result = payload['result']
    if not payload['success'] or result['pages'] != 1 or result['count'] != len(result['data']):
        raise ValueError('IPO 清单不完整')
    ipos = defaultdict(dict)
    for row in result['data']:
        ticker, day = row['SECUCODE'], row['LISTING_DATE'][:10]
        if not START <= day <= END or ticker in ipos[day]:
            raise ValueError('IPO 日期或代码冲突')
        price, close = (Decimal(str(row[key])) for key in ('ISSUE_PRICE', 'CLOSE_PRICE'))
        pct = Decimal(str(row['LD_CLOSE_CHANGE']))
        if price <= 0 or close <= 0 or abs((close / price - 1) * 100 - pct) > Decimal('.001'):
            raise ValueError(f'{day} {ticker}: 发行价、首日收盘及涨跌幅不匹配')
        raw, key = evidence('first-quotes', 'https://www.yyqyx.com/s/' + ticker)
        # The daily table shows only the most recent 20 bars. Its unadjusted
        # chart also exposes older daily OHLC and volumes as accessible text.
        page = BeautifulSoup(raw, 'html.parser', from_encoding='utf-8')
        if not page.h1 or ticker not in page.h1.get_text():
            raise ValueError(f'{ticker}: 个股身份不匹配')
        heading = page.find('h2', string=re.compile(r'K线图（近 \d+ 个交易日）$'))
        daily_chart = heading.find_next_sibling('svg') if heading else None
        bars = [t.get_text(strip=True) for t in (daily_chart.select('rect title') if daily_chart else [])
                if t.get_text().startswith(day[5:] + ' ')]
        # Require an independently dated market-data window for month/day labels.
        quote_day = page.find(string=lambda t: t and t.strip() == '行情数据日')
        quote_end = quote_day.parent.parent.get_text(' ', strip=True) if quote_day else ''
        if len(bars) != 1 or day[:4] not in quote_end:
            raise ValueError(f'{day} {ticker}: 找不到指定日期的成交记录')
        hit = re.search(r' 收([\d.]+) .*?量([\d.]+)万手', bars[0])
        if not hit or Decimal(hit[1]) != close or Decimal(hit[2]) <= 0:
            raise ValueError(f'{day} {ticker}: 复盘站首日日线与 IPO 公告数据不符')
        direction = 'up_count' if pct > 0 else 'down_count' if pct < 0 else 'flat_count'
        ipos[day][ticker] = {'issue_price': str(price), 'close': str(close),
                             'first_return_pct': str(pct), 'direction': direction, 'quote_source': key}

    # The source returns only a later intraday halt for this delisted stock.
    # Its two dated issuer announcements establish the full suspension interval.
    notices = []
    for url, statement in ((SUSPEND_NOTICE, '公司股票将于2026年8月31日'),
                           (RESUME_NOTICE, '2026年9月30日复牌')):
        pdf, key = evidence('suspension-notice', url)
        content = ''.join(''.join(p.extract_text().split()) for p in PdfReader(BytesIO(pdf)).pages)
        if '301139' not in content or statement not in content:
            raise ValueError('元道通信停复牌公告的证券或日期不匹配')
        notices.append(key)

    official = defaultdict(dict)
    for day, scope, value, provider, url, path, digest, fetched in db.execute("""
        SELECT trade_date, scope_id, value, provider, source_url, raw_path, sha256, fetched_at
        FROM market_daily JOIN source_snapshot USING(snapshot_id)
        WHERE metric='listed_count' AND trade_date BETWEEN ? AND ?
          AND scope_id IN ('SSE_A','SZSE_A','BSE_TOTAL') AND value IS NOT NULL
        """, (START, END)):
        if provider not in SCOPES[scope]:
            raise ValueError(f'{day}: 非交易所挂牌数来源 {provider}')
        sources[digest] = {'url': url, 'raw_path': path, 'fetched_at': fetched}
        official[day][scope] = {'listed': value, 'source': digest}

    days = [x[0] for x in db.execute("""SELECT day FROM calendar_day WHERE calendar_code='SZSE'
            AND session IN ('full','half') AND day BETWEEN ? AND ? ORDER BY day""", (START, END))]
    if set(ipos) - set(days) or not days:
        raise ValueError('发行记录未匹配交易日历')
    checked = {}
    for day in days:
        if set(official[day]) != set(SCOPES):
            raise ValueError(f'{day}: 三所挂牌对账数据不全')
        listed = sum(x['listed'] for x in official[day].values())
        raw, summary_key = evidence('yyqyx', 'https://www.yyqyx.com/limit-up/' + day)
        counts = yyqyx_counts(raw, day)
        raw, susp_key = evidence('suspensions', API, {
            'reportName': 'RPT_CUSTOM_SUSPEND_DATA_INTERFACE', 'columns': 'ALL', 'pageSize': '100',
            'filter': f"""(MARKET="全部")(DATETIME='{day}')"""})
        suspended = full_day_suspensions(json.loads(raw), day)
        notice_keys = []
        if '2026-08-31' <= day < '2026-09-30':
            suspended.add('301139.SZ')
            notice_keys = notices
        if listed != sum(counts.values()) + len(suspended) or set(ipos[day]) & suspended:
            raise ValueError(f'{day}: 有效日线、停牌名单与交易所挂牌数无法对账')
        url = 'https://www.dabanke.com/index-' + day.replace('-', '') + '.html'
        raw, dabanke_key = evidence('dabanke', url)
        other, universe = dabanke_counts(raw, day)
        if listed != universe or sum(counts.values()) != sum(other.values()):
            raise ValueError(f'{day}: 两站有效样本数或官方挂牌总数有差异')

        security_check = None
        # 10/16 has a weaker Shanghai turnover tie-out; 11/23 includes a Beijing IPO.
        if counts != other or day in ('2026-09-30','2026-10-16','2026-11-04','2026-11-23', END):
            raw, row_key = evidence('valuations', API, {
                'reportName': 'RPT_VALUEANALYSIS_DET',
                'columns': 'SECUCODE,TRADE_DATE,CHANGE_RATE,CLOSE_PRICE,TRADE_MARKET',
                'filter': f"(TRADE_DATE='{day}')", 'pageSize': 6000, 'pageNumber': 1,
                'sortColumns': 'SECUCODE', 'sortTypes': 1})
            security_check = check_security_returns(raw, day, official[day], suspended,
                                                    ipos[day], counts, other)
            security_check['source'] = row_key

        firsts = Counter(ipo['direction'] for ipo in ipos[day].values())
        comparable = {m: counts[m] - firsts[m] for m in METRICS}
        if min(comparable.values()) < 0:
            raise ValueError(f'{day}: 上市首日数量超过原始分类数')
        checked[day] = {
            'official_listed': official[day], 'listed_count': listed,
            'published': counts, 'dabanke_published': other, 'direction_counts_agree': counts == other,
            'comparable': comparable, 'security_return_check': security_check,
            'suspended_securities': sorted(suspended), 'first_listings': ipos[day],
            'summary_source': summary_key, 'dabanke_source': dabanke_key,
            'suspensions_source': susp_key, 'additional_suspension_sources': notice_keys,
        }
    return {
        'scope': '沪深京人民币普通股票，含ST；单位为只；收盘日线涨跌幅',
        'method': 'published取大波浪全市场日线计数，按可得打板客历史页交叉核对。'
                  '两站行情的上游独立性未证实。comparable剔除有实际成交的上市首日，保留未舍入涨跌幅的方向。两家有差异的日期以逐股原始涨跌幅及保留两位小数的涨跌幅分别复算，对照两家统计。'
                  '挂牌数来自三所当日日表，全天停牌名单来自东财停复牌区间及发行人公告。',
        'ipo_source': ipo_source, 'days': checked, 'sources': sources,
    }


if __name__ == '__main__':
    db_path = (ROOT / 'data/market.sqlite').as_uri()
    with sqlite3.connect(db_path + '?mode=ro', uri=True) as db:
        report = collect(db)
    atomic_bytes(OUTPUT, (json.dumps(report, ensure_ascii=False, indent=2) + '\n').encode())
    print(f'{len(report["days"])} 个交易日，{OUTPUT}')

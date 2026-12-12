"""Rebuild dated market structure from archived stock returns, amounts and industry classifications."""
import argparse
from collections import defaultdict
from decimal import Decimal
import gzip
from hashlib import sha256
from io import BytesIO
import json
import sqlite3
from statistics import median
import warnings
from pathlib import Path

import openpyxl

from .daily_breadth import (DIRECTORY as BREADTH_DIR, analyze, official_anchors, prices, read_record,
                            shanghai_block_amount, tencent_quotes)
from .exchange_replay import read_capture
from .hs_breadth_source import MANIFEST, SZSE_HEADER, number
from .objects import lookup, write_capture
from .sources import ROOT, atomic_bytes, get

DIRECTORY = ROOT / 'data/raw/daily-structure'
INDUSTRY = ROOT / 'data/raw/daily-structure-industry'
MARKETS = {'SH': 'SSE', 'SZ': 'SZSE'}
STYLE_NOTE = ('沪深 300 代表大盘，中证 1000 代表小盘。正差表示大盘相对领先。'
              '取自上交所指数行情，逐日核对发布的昨收与前一交易日收盘，近 5 日按连续五段收盘收益计算。')
SECTOR_NOTE = ('采用 BaoStock 提供的证监会行业分类，逐日使用当时已发布的快照。每个行业至少 5 只有效个股。'
               '近 5 日复合各日等权收益，超额与同期国证 A 指比较。当日成交份额的分母为沪深全部有效个股成交额。')
BREADTH_NOTE = ('东财逐股未舍入涨跌幅，经腾讯收盘、可比参考价及成交核对。剔除全天停牌、零成交、上市首日。'
                '沪深中位数合并两市个股计算。')


def local_record(path):
    return {'path': str(path.relative_to(ROOT)), 'digest': sha256(path.read_bytes()).hexdigest()}


def industry_rosters(start, end, archive=None):
    rosters, sources = {}, []
    directory = INDUSTRY if archive is None else archive/INDUSTRY.relative_to(ROOT)
    paths = sorted(directory.glob('*.ref'))
    preceding = [p for p in paths if p.stem <= start]
    if not preceding:
        raise ValueError(f'缺少 {start} 可用的行业分类')
    for path in [preceding[-1]] + [p for p in paths if start < p.stem <= end]:
        record = json.loads(path.read_bytes())
        if archive is not None:
            body = lookup(archive, record['path'])
            if sha256(body).hexdigest() != record['digest']:
                raise ValueError(f'行业原件摘要不符 {path}')
            write_capture(ROOT, ROOT/record['path'], body, None, b'')
            target = INDUSTRY/path.name
            if not target.is_file():
                atomic_bytes(target, path.read_bytes())
            elif target.read_bytes() != path.read_bytes():
                raise ValueError(f'同日行业来源原件冲突 {path}')
        payload = json.loads(gzip.decompress(read_record(record)))
        if payload['date'] != path.stem or payload['fields'] != [
                'updateDate', 'code', 'code_name', 'industry', 'industryClassification']:
            raise ValueError(f'行业分类标识异常 {path}')
        rows = payload['rows']
        dates = {r[0] for r in rows}
        if len(dates) != 1 or max(dates) > path.stem:
            raise ValueError(f'行业快照日期异常 {path}')
        roster = {code[3:] + '.' + code[:2].upper(): industry for _, code, _, industry, label in rows
                  if label == '证监会行业分类' or not industry}
        if len(roster) != len(rows):
            raise ValueError(f'行业重复代码或分类口径错误 {path}')
        as_of = dates.pop()
        if as_of in rosters and rosters[as_of] != roster:
            raise ValueError(f'同日行业快照不一致 {as_of}')
        rosters[as_of] = roster
        sources.append(record)
    return rosters, sources


def active_quotes(evidence, day):
    quotes = tencent_quotes(evidence['sources']['tencent'], day)
    closes = prices(evidence['sources']['valuations'], day)
    excluded = set(evidence['suspended']) | set(evidence['first_listings'])
    if evidence['trade_date'] != day or quotes.keys() != closes.keys():
        raise ValueError(f'当日逐股范围异常 {day}')
    return {ticker: (row['CHANGE_RATE'], quotes[ticker][3])
            for ticker, row in closes.items()
            if ticker[-2:] in MARKETS and ticker not in excluded and quotes[ticker][2] > 0}


def historical_quotes(bundle, xlsx, day, excluded_amounts=None):
    listings = {row[0]: row[2] for row in bundle['master']['rows'] if row[4] == '1'}
    records = {}
    for code, values in bundle['bars'].items():
        if not code.startswith('sh.6') or not listings.get(code) or listings[code] > day:
            continue
        for d, symbol, close, prior, volume, amount, status, _ in values:
            if d != day or status != '1' or not number(volume):
                continue
            if symbol != code:
                raise ValueError(f'沪股证券代码异常 {day} {code}')
            if listings[code] == day:
                if excluded_amounts is not None:
                    excluded_amounts['SSE_A'] += number(amount)
                continue
            records[code[3:]+'.SH'] = (100*(number(close)/number(prior)-1), number(amount))
    with warnings.catch_warnings():
        warnings.filterwarnings('ignore', 'Workbook contains no default style')
        workbook = openpyxl.load_workbook(BytesIO(read_record(xlsx)), read_only=True)
    try:
        sheet = workbook.active
        sheet.reset_dimensions()
        rows = iter(sheet.values)
        header = next(rows)
        columns = [header.index(k) for k in SZSE_HEADER]
        for row in rows:
            d, code, name, prior, close, volume, amount = (row[i] for i in columns)
            if d != day:
                raise ValueError(f'深股日期异常 {day} {d}')
            if not code.startswith(('00', '30')) or not number(volume):
                continue
            if name.startswith('N') or listings.get('sz.'+code) == day:
                if excluded_amounts is not None:
                    excluded_amounts['SZSE_A'] += 10000*number(amount)
                continue
            if not listings.get('sz.'+code) or listings['sz.'+code] >= day or code+'.SZ' in records:
                raise ValueError(f'深股挂牌或代码异常 {day} {code}')
            records[code+'.SZ'] = (100*(number(close)/number(prior)-1), 10000*number(amount))
    finally:
        workbook.close()
    return records


def summarize(records, roster, official, day, reconciliation=None):
    groups = defaultdict(list)
    values = defaultdict(list)
    amounts = defaultdict(Decimal)
    for ticker, (ret, amount) in records.items():
        if ret is None or not ret.is_finite() or amount is None or amount <= 0:
            raise ValueError(f'个股成交或收益异常 {day} {ticker}')
        market = MARKETS[ticker[-2:]]
        groups[roster.get(ticker, '')].append((ret, amount))
        values[market].append(ret)
        amounts[market] += amount
    breadth = {}
    for market in MARKETS.values():
        sample = values[market]
        anchor = official[market+'_A']
        directions = dict(up=sum(x > 0 for x in sample), down=sum(x < 0 for x in sample), flat=sample.count(0))
        amount = amounts[market] + (reconciliation or {}).get(market+'_A', 0)
        if (any(n != anchor[k+'_count'] for k, n in directions.items())
                or not Decimal('.995') <= amount*100 / anchor['turnover'] <= Decimal('1.005')):
            raise ValueError(f'{day} {market} 方向或成交金额对账异常 {directions} {amounts[market]}')
        breadth[market] = dict(directions, covered=len(sample), listed=anchor['listed_count'],
                               median=round(float(median(sample)), 6), above3=sum(x > 3 for x in sample),
                               below3=sum(x < -3 for x in sample), method='reconciled')
    breadth['combinedMedian'] = round(float(median(values['SSE']+values['SZSE'])), 6)
    sectors = [[name, len(pairs), float(sum(r for r, _ in pairs)/len(pairs)), float(sum(a for _, a in pairs))]
               for name, pairs in sorted(groups.items())]
    return breadth, sectors


def style_returns(dates, archive=None):
    style, sources = [], []
    for code in ('000300', '000852'):
        url = 'https://yunhq.sse.com.cn:32042/v1/sh1/dayk/'+code
        query = {'select':'date,close,prevClose,change', 'begin':dates[0].replace('-', ''),
                 'end':dates[-1].replace('-', '')}
        if archive is None:
            body, snapshot = get('daily-structure-index', url, query, 'https://www.sse.com.cn/')
        else:
            snapshot, body = read_capture(archive, 'daily-structure-index', url, query)
            write_capture(ROOT, ROOT/snapshot.path, body, None, b'')
        if sha256(body).hexdigest() != snapshot.digest:
            raise ValueError(f'指数原表摘要异常 {code}')
        payload = json.loads(body, parse_float=Decimal)
        bars = payload['kline']
        if payload['code'] != code or [str(b[0]) for b in bars] != [d.replace('-', '') for d in dates]:
            raise ValueError(f'指数交易日不符 {code}')
        for previous, (_, close, preclose, change) in zip(bars, bars[1:]):
            # The archived close has three significant decimals on some sessions,
            # while the live session quotes the reference to four decimals.
            if close <= 0 or abs(previous[1]-preclose) > Decimal('.001') or close-preclose != change:
                raise ValueError(f'指数收盘或昨收核验未通过 {code}')
        style.extend(round(float(100*(bars[-1][1]/base-1)), 6) for base in (bars[-1][2], bars[0][1]))
        sources.append(vars(snapshot))
    return style, sources


def build(db, day, archive=None):
    prior = [r[0] for r in db.execute("SELECT day FROM calendar_day WHERE calendar_code='SSE' AND day<? "
                                       "AND session IN ('full','half') ORDER BY day DESC LIMIT 5", (day,))]
    if len(prior) != 5:
        raise ValueError(f'缺少 5 个前序交易日 {day}')
    dates = prior[::-1]+[day]
    rosters, sources = industry_rosters(dates[1], day, archive)
    manifest, bundle = {}, None
    windows = {}
    for d in dates[1:]:
        path = BREADTH_DIR / (d+'.json')
        reconciliation = {}
        if path.exists():
            evidence = json.loads(path.read_bytes())
            if d == day:
                checked = analyze(day, dates[-2], evidence['sources'], official_anchors(db, day))
                for key in ('by_scope', 'return_distribution', 'first_listings', 'suspended'):
                    if checked[key] != evidence[key]:
                        raise ValueError(f'宽度原件与统计不符 {day} {key}')
            quotes = active_quotes(evidence, d)
            anchors = {k: dict(v, turnover=evidence['official'][k]['turnover']['value'])
                       for k, v in evidence['by_scope'].items()}
            if 'block_trades' in evidence['sources']:
                reconciliation['SSE_A'] = shanghai_block_amount(evidence['sources']['block_trades'], d,
                                                                 prices(evidence['sources']['valuations'], d))
            sources.append(local_record(path))
        else:
            if d == day:
                raise ValueError(f'请先归档 {d} 的复盘逐股行情')
            if bundle is None:
                if not MANIFEST.is_file():
                    continue
                manifest = json.loads(MANIFEST.read_bytes())
                if d not in manifest['shenzhen']:
                    continue
                bundle = json.loads(gzip.decompress(read_record(manifest['baostock'])))
                sources.append(manifest['baostock'])
            if d not in manifest['shenzhen']:
                continue
            shenzhen = manifest['shenzhen'][d]
            quotes = historical_quotes(bundle, shenzhen, d)
            sources.append(shenzhen)
            anchors = {s: dict(listed_count=n, up_count=u, down_count=f, flat_count=z, turnover=a)
                       for s, n, u, f, z, a in db.execute("""
                       SELECT b.scope_id,b.listed_count,b.up_count,b.down_count,b.flat_count,m.value
                       FROM market_breadth_daily b JOIN market_daily m USING(scope_id,trade_date)
                       WHERE b.trade_date=? AND b.scope_id IN ('SSE_A','SZSE_A') AND m.metric='turnover'""", (d,))}
        as_of = max(date for date in rosters if date <= d)
        breadth, sectors = summarize(quotes, rosters[as_of], anchors, d, reconciliation)
        if path.exists():
            stats = evidence['return_distribution']
            for market in MARKETS.values():
                row, expected = breadth[market], stats[market+'_A']
                if (row['median'] != round(float(expected['median_pct']), 6) or row['above3'] != expected['above3']
                        or row['below3'] != expected['below3']):
                    raise ValueError(f'逐股分布复核不符 {d} {market}')
            if breadth['combinedMedian'] != round(float(stats['SHSZ_A']['median_pct']), 6):
                raise ValueError(f'沪深中位数复核不符 {d}')
        windows[d] = dict(asOf=as_of, breadth=breadth, sectors=sectors)
    style, index_sources = style_returns(dates, archive)
    missing = [d for d in dates[1:] if d not in windows]
    report = dict(trade_date=day, dates=dates, windows=windows, style=style, sources=sources+index_sources, missing=missing)
    path = DIRECTORY / (day+'.json')
    encoded = (json.dumps(report, ensure_ascii=False, indent=1)+'\n').encode()
    old = path.read_bytes() if path.is_file() else None
    if old is not None and set(json.loads(old)['windows']) - set(windows):
        raise ValueError(f'{day} 本次结构原件将丢失曾验证的交易日')
    if old != encoded:
        atomic_bytes(path, encoded)
    return report


def load_daily_structure(data):
    from .report import rank_review_sectors
    sessions = [d for d, (session, _) in data['calendar']['SSE'].items() if session in ('full', 'half')]
    for path in sorted(DIRECTORY.glob('*.json')):
        day = path.stem
        if day not in sessions:
            continue
        report = json.loads(path.read_bytes())
        end = sessions.index(day)+1
        if report['trade_date'] != day or sessions[end-6:end] != report['dates']:
            raise ValueError(f'归档与沪市交易日历不符 {day}')
        rows, breadth = [], {}
        for d, window in report['windows'].items():
            breadth[d] = window['breadth']
            for market in MARKETS.values():
                actual = data['markets'][market+'_A'].get(d, {})
                if any(actual.get(k+'_count') != breadth[d][market][k] for k in ('up','down','flat')):
                    raise ValueError(f'市场宽度与结构样本不符 {d} {market}')
            rows.extend([d, window['asOf'], *row] for row in window['sectors'])
        missing = report.get('missing', [])
        if day not in breadth or sorted(set(breadth) | set(missing)) != report['dates'][1:] or set(breadth) & set(missing):
            raise ValueError(f'缺少行业样本日 {day}')
        sector = rank_review_sectors(rows, data, breadth).get(day)
        if sector:
            data['reviewSectors'][day] = dict(sector, sourceNote=SECTOR_NOTE)
        data['reviewBreadth'][day] = dict(breadth[day], sourceNote=report.get('breadth_note', BREADTH_NOTE))
        data['reviewStyle'][day] = report['style']
        data.setdefault('reviewStyleNotes', {})[day] = STYLE_NOTE


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('day')
    parser.add_argument('--archive', type=Path, help='从已有原件目录读取行业和风格指数')
    args = parser.parse_args()
    with sqlite3.connect((ROOT/'data/market.sqlite').as_uri()+'?mode=ro', uri=True) as db:
        result = build(db, args.day, args.archive.resolve() if args.archive else None)
        print(json.dumps({'style': result['style'], 'missing': result['missing']}, ensure_ascii=False))

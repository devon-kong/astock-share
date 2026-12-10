"""Point-in-time industry flow, participation and returns from the same daily stock universe."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
import gzip
from heapq import heappush, heappushpop
import json
from math import prod

import pandas as pd

from .daily_breadth import read_record
from .daily_structure import INDUSTRY
from .money_flow import RAW, gross_sql, jsonp


COLUMNS = {
    'name': '行业', 'big': '大单净流入（亿元）', 'all': '全单净流入（亿元）',
    'turn': '新浪四档成交额（亿元）', 'strength': '大单强度（%）',
    'positive': '大单净买入股数', 'active': '有成交记录股数', 'coverage': '买盘覆盖率（%）',
    'concentration': '前三正贡献占比（%）', 'positiveSum': '全部正贡献合计（亿元）',
    'fiveBig': '近5日大单净流入（亿元）', 'fiveTurn': '近5日新浪四档成交额（亿元）',
    'fiveStrength': '近5日大单强度（%）', 'positiveDays': '近5日大单净流入为正天数',
    'ret': '行业等权涨跌幅（%）', 'up': '上涨股数', 'comparable': '可比涨跌股数',
    'upShare': '上涨占比（%）', 'fiveRet': '行业近5日复合涨跌幅（%）',
    'relative': '近5日相对国证A指收益（百分点）', 'buys': '大单净买入前三（亿元）',
    'sells': '大单净卖出前三（亿元）', 'grossBuy': '全单单边流入（亿元）', 'grossSell': '全单单边流出（亿元）',
}
MONEY_UNIT = 10_000_000_000


def pct(value, total):
    return 100 * value / total if total else None


def record_leader(heap, magnitude, symbol):
    item = (magnitude, symbol)
    if len(heap) < 3:
        heappush(heap, item)
    else:
        heappushpop(heap, item)


@dataclass
class Participation:
    positive: int = 0
    positive_sum: int = 0
    up: int = 0
    comparable: int = 0
    return_sum: float = 0.
    buys: list = field(default_factory=list)
    sells: list = field(default_factory=list)

    def add(self, symbol, big, ret):
        if big > 0:
            self.positive += 1
            self.positive_sum += big
            record_leader(self.buys, big, symbol)
        elif big < 0:
            record_leader(self.sells, -big, symbol)
        if ret is not None:
            self.comparable += 1
            self.up += int(ret > 0)
            self.return_sum += ret


def historical_names():
    # Only dated rosters supply display names. Earlier dates keep the security code.
    by_venue = {}
    for venue, paths in [('mainland', sorted(INDUSTRY.glob('????-??-??.ref'))),
                         ('bj', sorted((RAW/'BSE-industry').glob('????-??-??.json')))]:
        days, rosters = [], []
        for path in paths:
            evidence = json.loads(path.read_bytes())
            if venue == 'bj':
                names = {'bj'+r['xxzqdm']: r['xxzqjc'] for rec in evidence
                         for r in jsonp(read_record(rec))[0]['content']}
            else:
                rows = json.loads(gzip.decompress(read_record(evidence)))['rows']
                names = {code.replace('.', ''): name for _, code, name, _, _ in rows}
            days.append(path.stem)
            rosters.append(names)
        by_venue[venue] = (days, rosters)
    return by_venue


def industry_payload(db, start, end):
    all_days = [r[0] for r in db.execute("""SELECT day FROM calendar_day WHERE calendar_code='SSE'
        AND session IN ('full','half') AND day<=? ORDER BY day""", (end,))]
    first = bisect_left(all_days, start)
    days = all_days[max(0, first - 5):]
    empty = dict(columns=list(COLUMNS), rows={}, days=[], names=[], stocks=[], breadthCheck={})
    if not days:
        return empty
    span = (days[0], end)
    columns = {r[1] for r in db.execute('PRAGMA table_info(stock_money_flow_daily)')}
    if not columns:
        return empty
    ret_column = 'return_pct' if 'return_pct' in columns else 'NULL'
    participation = defaultdict(Participation)
    # Reading in primary-key (stock) order is substantially faster for a full replay.
    scan = ' NOT INDEXED' if len(days) > 100 else ''
    for day, name, symbol, big, ret in db.execute(f"""SELECT trade_date,industry,symbol,
            super_net_minor+large_net_minor,{ret_column} FROM stock_money_flow_daily{scan}
            WHERE trade_date BETWEEN ? AND ?
            AND super_amount_minor+large_amount_minor+small_amount_minor+retail_amount_minor>0""", span):
        participation[(day, name)].add(symbol, big, ret)
    market = dict(db.execute("""SELECT trade_date,close_points FROM benchmark_close_daily
        WHERE benchmark_code='399317' AND trade_date BETWEEN ? AND ?""", span))
    reference_up = dict(db.execute("""SELECT trade_date,sum(value) FROM market_daily WHERE metric='up_count'
        AND scope_id IN ('SSE_A','SZSE_A','BSE_TOTAL') AND trade_date BETWEEN ? AND ?
        GROUP BY trade_date HAVING count(value)=3""", span))
    rosters = historical_names()
    names, stocks, history = {}, {}, defaultdict(dict)
    rows, breadth_check = {}, {}
    market_columns = {r[1] for r in db.execute('PRAGMA table_info(market_money_flow_daily)')}
    direct = 'gross' if 'gross_in_minor' in market_columns else None
    for i, day in enumerate(days):
        day_row = []
        total_up = total_comparable = 0
        dated_names = {}
        for name_days, snapshots in rosters.values():
            j = bisect_right(name_days, day)
            if j:
                dated_names.update(snapshots[j-1])

        def leaders(heap, sign):
            result = []
            for amount, symbol in sorted(heap, reverse=True):
                key = (symbol, dated_names.get(symbol, ''))
                result.append([stocks.setdefault(key, len(stocks)), round(sign*amount/MONEY_UNIT, 7)])
            return result

        for name, big, total, turnover, active, buy, sell in db.execute(f"""SELECT scope_id,
                super_net_minor+large_net_minor,net_minor,
                super_amount_minor+large_amount_minor+small_amount_minor+retail_amount_minor,traded_count,
                {gross_sql('in',direct)},{gross_sql('out',direct)}
                FROM market_money_flow_daily WHERE trade_date=? AND dimension='industry' ORDER BY scope_id""", (day,)):
            part = participation.pop((day, name), Participation())
            total_up += part.up
            total_comparable += part.comparable
            ret = part.return_sum / part.comparable if part.comparable else None
            series = history[name]
            series[i] = (big, turnover, ret)
            window = [series[j] for j in range(i-4, i+1) if j in series]
            five_big = five_turn = five_strength = positive_days = five_ret = relative = None
            if len(window) == 5 and all(t > 0 for _, t, _ in window):
                five_big = sum(b for b, _, _ in window)
                five_turn = sum(t for _, t, _ in window)
                five_strength = pct(five_big, five_turn)
                positive_days = sum(b > 0 for b, _, _ in window)
                if all(r is not None for _, _, r in window):
                    five_ret = 100 * (prod(1+r/100 for _, _, r in window)-1)
                    if i >= 5 and market.get(days[i-5]) and market.get(day):
                        relative = five_ret - 100 * (market[day]/market[days[i-5]]-1)
            if day < start:
                continue
            item = dict(name=names.setdefault(name, len(names)), big=big/MONEY_UNIT,
                        all=total/MONEY_UNIT, turn=turnover/MONEY_UNIT, strength=pct(big, turnover),
                        positive=part.positive, active=active, coverage=pct(part.positive, active),
                        concentration=pct(sum(n for n, _ in part.buys), part.positive_sum),
                        positiveSum=part.positive_sum/MONEY_UNIT,
                        fiveBig=five_big/MONEY_UNIT if five_big is not None else None,
                        fiveTurn=five_turn/MONEY_UNIT if five_turn is not None else None,
                        fiveStrength=five_strength, positiveDays=positive_days,
                        ret=ret, up=part.up, comparable=part.comparable, upShare=pct(part.up, part.comparable),
                        fiveRet=five_ret, relative=relative, buys=leaders(part.buys, 1), sells=leaders(part.sells, -1),
                        grossBuy=buy/MONEY_UNIT if buy is not None else None,
                        grossSell=sell/MONEY_UNIT if sell is not None else None)
            day_row.append([round(item[k], 7) if isinstance(item[k], float) else item[k] for k in COLUMNS])
        if day_row:
            rows[day] = day_row
            if total_comparable and day in reference_up:
                breadth_check[day] = [total_up, reference_up[day]]
    return dict(columns=list(COLUMNS), rows=rows, days=[d for d in days if d >= start],
                names=list(names), stocks=list(stocks), breadthCheck=breadth_check)


def industry_csv(payload):
    def records():
        for day, items in payload['rows'].items():
            for item in items:
                row = dict(zip(payload['columns'], item))
                row['name'] = payload['names'][row['name']]
                for side in ('buys', 'sells'):
                    values = []
                    for idx, amount in row[side]:
                        symbol, name = payload['stocks'][idx]
                        values.append(f'{name} {symbol} {amount:+.7f}'.strip())
                    row[side] = ' / '.join(values)
                checks = payload['breadthCheck'].get(day, [None, None])
                yield [day, *(row[k] for k in COLUMNS), *checks]
    return pd.DataFrame.from_records(records(), columns=['日期', *COLUMNS.values(),
                                     '全国上涨家数（新浪逐股涨跌幅）','全国上涨家数（复盘行情）'])

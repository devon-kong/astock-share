"""Monthly A-share unlock market value and the dates on which we observed it."""
from datetime import date, datetime
from decimal import Decimal
import json
from zoneinfo import ZoneInfo

from .sources import BSE_START, ROOT, atomic_bytes, from_cny, get

SOURCE = 'https://data.eastmoney.com/dxf/marketStatistics.html'
API = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
STORE = ROOT / 'data/calendar-unlocks.json'


def unlock_payload(as_of, path=STORE):
    snapshots = json.loads(path.read_text()) if path.exists() else {}
    return {'source': '东方财富', 'url': SOURCE,
            'snapshots': {day: changes for day, changes in sorted(snapshots.items()) if day <= as_of}}


def source_rows(report, period, market, extra_filter, refresh):
    rows = []
    page = 1
    while True:
        params = {'reportName': report, 'columns': f'{period},INDEX_CODE,MARKET_CAP',
                  'filter': f'(INDEX_CODE="{market}")' + extra_filter,
                  'sortColumns': period, 'sortTypes': '1', 'pageSize': 500, 'pageNumber': page}
        raw, snap = get('Eastmoney-calendar-unlocks', API, params, SOURCE, refresh)
        response = json.loads(raw, parse_float=Decimal)
        result = response.get('result')
        if not response.get('success') or not result or not result.get('data'):
            raise ValueError(f'{report} 未返回解禁统计')
        for row in result['data']:
            if row['INDEX_CODE'] != market:
                raise ValueError(f'{report} 返回其他市场的数据')
            rows.append(row)
        if page == result['pages']:
            break
        page += 1
    if len(rows) != result['count'] or len({r[period] for r in rows}) != len(rows):
        raise ValueError(f'{report} 分页不完整或日期重复')
    observed = datetime.fromisoformat(snap.fetched).astimezone(ZoneInfo('Asia/Shanghai')).date()
    return rows, observed


def monthly_amounts(months, pre_open):
    amounts = {}
    for row in months:
        month = date.fromisoformat(row['LIFT_MON'] + '-01').isoformat()[:7]
        # Eastmoney's MARKET_CAP is in 万元. Store integer RMB fen.
        amount = from_cny(row['MARKET_CAP'], 10_000)
        if amount is not None:
            amounts[month] = amount
    for row in pre_open:
        day = date.fromisoformat(row['FREE_DATE'][:10]).isoformat()
        amount = from_cny(row['MARKET_CAP'], 10_000)
        if day >= BSE_START or amount is None or amount < 0:
            raise ValueError(f'北交所开市前解禁记录异常 {day}')
        if day[:7] in amounts:
            amounts[day[:7]] -= amount
    if not amounts or min(amounts.values()) < 0:
        raise ValueError('A 股解禁市值缺失或为负')
    return amounts


def save_snapshot(path, day, amounts):
    snapshots = json.loads(path.read_text()) if path.exists() else {}
    if snapshots and day < max(snapshots):
        raise ValueError('解禁数据采集日早于现有快照')
    previous = {}
    for observed, changes in sorted(snapshots.items()):
        if observed < day:
            previous.update(changes)
    # Null withdraws a previously listed month. A missing month is never zero.
    snapshots[day] = {m: amounts.get(m) for m in previous.keys() | amounts.keys()
                      if previous.get(m) != amounts.get(m)}
    atomic_bytes(path, (json.dumps(snapshots, sort_keys=True, indent=2) + '\n').encode())


def update_unlocks(as_of, refresh):
    if not refresh and STORE.exists():
        return
    months, monthly_day = source_rows('RPT_CUSTOM_LIFT_STA_MONTH', 'LIFT_MON', '000300', '', refresh)
    # The all-market series includes the pre-exchange Beijing Selected Layer.
    early, early_day = source_rows('RPT_LIFTDAY_STA', 'FREE_DATE', '999999',
                                   f"(FREE_DATE<'{BSE_START}')", refresh)
    observed = max(monthly_day, early_day)
    if observed > as_of:
        raise ValueError(f'解禁数据采集于 {observed}，晚于所选快照日')
    amounts = monthly_amounts(months, early)
    save_snapshot(STORE, observed.isoformat(), amounts)
    print(f'A 股限售解禁市值  {len(amounts)} 个月  采集于 {observed}', flush=True)

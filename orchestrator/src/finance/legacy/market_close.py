"""Incrementally archive verified close data using the installed stock_market writers."""
import json
import math
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from stock_market.national_index import load_cni
from stock_market.pipeline import calendar_dates, connect_db, get_markets, preceding_session, seed
from stock_market.sources import CHANNELS, INDEXES, ROOT, get, index_series


def fetch_index(index_id, start, end, sessions, anchor):
    try:
        rows, source = index_series(index_id, start, end, True)
        if sessions <= rows.keys():
            return rows, source
    except Exception as exc:
        print(f'{index_id} 主源未返回日线 ({type(exc).__name__})', flush=True)
    code, venue = index_id.split('.')
    symbol = venue.lower() + code
    if venue == 'BJ':
        # Tencent only supplies the final bar for this index. Sina includes the previous closes.
        body, source = get('Sina-index', 'https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData',
                           {'symbol': symbol, 'scale': 240, 'datalen': 64}, refresh=True)
        items = [(r['day'], r['open'], r['close'], r['high'], r['low']) for r in json.loads(body)]
    else:
        body, source = get('Tencent-index', 'https://web.ifzq.gtimg.cn/appstock/app/fqkline/get',
                           {'param': f'{symbol},day,{start},{end},64,'}, refresh=True)
        payload = json.loads(body)
        if payload['code'] != 0:
            raise ValueError(f'{index_id} 腾讯日线不可用')
        items = payload['data'][symbol]['day']
    rows = {}
    for day, op, cl, hi, lo, *_ in items:
        opening, high, low, close = map(float, (op, hi, lo, cl))
        if (day in rows or not all(map(math.isfinite, (opening, high, low, close)))
                or not 0 < low <= min(opening, close) <= max(opening, close) <= high):
            raise ValueError(f'{index_id} {day} 日线核验失败')
        rows[day] = opening, high, low, close
    if not sessions <= rows.keys():
        raise ValueError(f'{index_id} 缺少指定交易日的日线')
    # Cold start has no private archive to compare against. Require the preceding
    # exchange session as well as the requested bars; retain raw source and provenance.
    if not anchor:
        print(f'{index_id} 首次建库：备源日期/OHLC 已核验，无本地连续性锚点', flush=True)
    elif anchor[0] not in rows or abs(rows[anchor[0]][3] - anchor[1]) > .011:
        raise ValueError(f'{index_id} 备源与最近归档收盘无法衔接')
    return rows, source


def main(end, start):
    cal = calendar_dates(end)
    if end not in cal[0]:
        print('指定日期不是 A 股交易日')
        return 3
    days = {d for d in cal[0] if start <= d <= end}
    warm = (date.fromisoformat(start) - timedelta(days=15)).isoformat()
    required = days | {preceding_session(min(days), cal[0])}
    issues = []
    with connect_db(ROOT / 'data/market.sqlite') as db:
        with ThreadPoolExecutor(4) as pool:
            tasks = {}
            for code in INDEXES:
                anchor = db.execute('SELECT trade_date,close_points FROM index_daily WHERE index_id=? '
                                    'AND trade_date<? ORDER BY trade_date DESC LIMIT 1', (code, start)).fetchone()
                tasks[code] = pool.submit(fetch_index, code, warm, end, required, anchor)
            indices = {}
            for code, task in tasks.items():
                try:
                    indices[code] = task.result()
                except Exception as exc:
                    issues.append(f'{code} 日线未归档 ({exc})')
        # seed expects an entry per Connect channel, including when no disclosures are ingested.
        seed(db, indices, {channel: [] for channel in CHANNELS}, cal, end, days)
        get_markets(db, days, 4, True)
        for day in sorted(days):
            for scope in ('SSE_A', 'SZSE_A', 'BSE_TOTAL'):
                count, = db.execute("SELECT count(*) FROM market_daily WHERE trade_date=? AND scope_id=? "
                                    "AND metric IN ('turnover','total_cap','float_cap') AND value IS NOT NULL",
                                    (day, scope)).fetchone()
                if count != 3:
                    issues.append(f'{day} {scope} 成交额或市值未齐')
        load_cni(db, end, True, start=start)
    if issues:
        raise ValueError('；'.join(issues))
    print('市场指数、交易日、三所成交与市值已归档', end)
    return 0


if __name__ == '__main__':
    sys.exit(main(*sys.argv[1:]))

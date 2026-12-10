"""Load the cross-exchange CNI A Share price benchmark from its publisher."""
import json
import math
from datetime import datetime, time
from zoneinfo import ZoneInfo

from .pipeline import WARMUP, snapshot
from .sources import get


def benchmark_quotes(payload):
    """Read close, open, high, low in order from either official archive format."""
    data = payload['data']
    if 'picupdata' in data:
        if payload['code'] != '0' or data['code'] != '399317' or data['name'].replace('Ａ', 'A') != '国证A指':
            raise ValueError('深交所国证 A 指标识不匹配')
        return {day: [float(close), float(opening), float(high), float(low)]
                for day, opening, close, low, high, *_ in data['picupdata']}
    if data['indexCode'] != '399317' or data['indexName'] != '国证A指':
        raise ValueError('国证 A 指标识不匹配')
    columns = data['item']
    day = columns.index('timestamp')
    fields = [columns.index(k) if k in columns else None for k in ('close', 'open', 'high', 'low')]
    return {row[day]: [row[i] if i is not None else None for i in fields] for row in data['data']}


def load_cni(db, end, refresh=False, *, start=WARMUP):
    dates = [row[0] for row in db.execute(
        "SELECT day FROM calendar_day WHERE calendar_code='SZSE' AND session IN ('full','half') "
        "AND day BETWEEN ? AND ? ORDER BY day", (start, end))]
    if not dates:
        raise ValueError('先导入研究区间的交易日历')
    code = '399317'
    url = 'https://hq.cnindex.com.cn/market/market/getIndexDailyDataWithDataFormat'
    body, source = get('CNI-index', url, {
        'indexCode': code, 'startDate': start, 'endDate': dates[-1], 'frequency': 'day'
    }, 'https://www.cnindex.com.cn/', refresh)
    quotes = benchmark_quotes(json.loads(body))
    rows = {day: (record[0], source) for day, record in quotes.items()}
    # The publisher's historical feed can lag the exchange's final daily bar.
    if set(dates) - rows.keys() == {dates[-1]}:
        day = dates[-1]
        now = datetime.now(ZoneInfo('Asia/Shanghai'))
        if day == now.date().isoformat() and now.time() < time(15):
            raise ValueError('深交所当日交易尚未收盘')
        url = 'https://www.szse.cn/api/market/ssjjhq/getHistoryData'
        params = {'cycleType': '32', 'marketId': '1', 'code': code}
        body, exchange = get('SZSE-index', url, params, 'https://www.szse.cn/', refresh)
        payload = json.loads(body)
        daily = benchmark_quotes(payload)
        if not refresh and day not in daily:
            body, exchange = get('SZSE-index', url, params, 'https://www.szse.cn/', True)
            payload = json.loads(body)
            daily = benchmark_quotes(payload)
        previous = db.execute("SELECT MAX(day) FROM calendar_day WHERE calendar_code='SZSE' "
                              "AND session IN ('full','half') AND day<?", (day,)).fetchone()[0]
        if previous in rows:
            anchor = rows[previous][0]
        elif db.execute("SELECT 1 FROM sqlite_master WHERE name='benchmark_close_daily'").fetchone():
            record = db.execute('SELECT close_points FROM benchmark_close_daily WHERE benchmark_code=? AND trade_date=?',
                                (code, previous)).fetchone()
            anchor = record[0] if record else None
        else:
            anchor = None
        if anchor is None and previous in daily:
            # Empty archive: validate the preceding close against the exchange's
            # own published daily change; do not manufacture a prior observation.
            anchor = daily[previous][0]
        if day in daily and previous in daily and anchor is not None and abs(daily[previous][0] - anchor) <= .0051:
            close, opening, high, low = daily[day]
            change = float(next(r[5] for r in payload['data']['picupdata'] if r[0] == day))
            if 0 < low <= min(opening, close) <= max(opening, close) <= high and abs(close - anchor - change) <= .011:
                rows[day] = (close, exchange)
    if sorted(rows) != dates or not all(math.isfinite(close) and close > 0 for close, _ in rows.values()):
        raise ValueError('国证 A 指收盘或交易日历校验未通过')
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS benchmark_close_daily (
            benchmark_code TEXT NOT NULL, trade_date TEXT NOT NULL,
            close_points REAL NOT NULL CHECK (close_points>0),
            snapshot_id INTEGER NOT NULL REFERENCES source_snapshot(snapshot_id),
            PRIMARY KEY (benchmark_code,trade_date))""")
        ids = {record.path: snapshot(db, record) for record in {record for _, record in rows.values()}}
        db.executemany("""INSERT INTO benchmark_close_daily VALUES(?,?,?,?)
            ON CONFLICT(benchmark_code,trade_date) DO UPDATE SET
            close_points=excluded.close_points,snapshot_id=excluded.snapshot_id""",
            ((code, day, close, ids[record.path]) for day, (close, record) in rows.items()))
    print(f'国证 A 指 {len(rows)} 天，{dates[0]} 至 {dates[-1]}')

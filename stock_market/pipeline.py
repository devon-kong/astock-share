from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3

import exchange_calendars as calendars
import pandas as pd

from .sources import (ROOT, BSE_START, BSE_INDEX_START, BSE_INDEX_PUBLISHED, BSE_BACKFILL_PROVIDER, BOARDS, CHANNELS,
                      INDEXES, METRICS, archive, atomic_bytes, connect_series, daily_scopes, index_series, market_day)

START = '2015-01-01'
WARMUP = '2014-12-01'
SAMPLE = '2025-04-07'
MARKETS = ('SSE', 'SZSE', 'BSE')
PROBE_DATES = ('2015-01-05', '2016-12-05', '2019-07-22', '2021-04-06', '2021-11-15',
               '2021-12-24', '2021-12-27', '2022-04-29', '2022-11-21', '2024-08-16',
               '2024-08-19', '2025-04-07', '2026-11-27')
SCHEMA = Path(__file__).with_name('schema.sql')
BREADTH = ('up_count', 'down_count', 'flat_count', 'suspended_count', 'unclassified_count')
BREADTH_VIEW = Path(__file__).with_name('breadth_daily.sql')


def snapshot(db, record):
    db.execute('INSERT OR IGNORE INTO source_snapshot(provider,source_url,fetched_at,raw_path,sha256)'
               ' VALUES(?,?,?,?,?)', record.db_values())
    return db.execute('SELECT snapshot_id FROM source_snapshot WHERE source_url=? AND sha256=?',
                      (record.url, record.digest)).fetchone()[0]


def open_market_writer(path, *, create=False):
    db = sqlite3.connect(path) if create else sqlite3.connect(path.resolve().as_uri()+'?mode=rw', uri=True)
    try:
        # Enable on the existing database before the first writer transaction.
        # A bulk replay must not take an exclusive main-file lock on cache spill.
        if db.execute('PRAGMA journal_mode=WAL').fetchone()[0] != 'wal':
            raise sqlite3.OperationalError('market.sqlite could not enable WAL')
        # Keep SQLite's default passive autocheckpoint; trim a reused journal
        # after a large batch. This is not a limit on the active transaction.
        db.execute('PRAGMA journal_size_limit=8388608')
        return db
    except BaseException:
        db.close()
        raise


def connect_db(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = open_market_writer(path, create=True)
    try:
        db.execute('PRAGMA foreign_keys = ON')
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='source_snapshot'").fetchone():
            db.executescript(SCHEMA.read_text())
        db.execute(BREADTH_VIEW.read_text())
        return db
    except BaseException:
        db.close()
        raise


def calendar_dates(end):
    xshg = calendars.get_calendar('XSHG', start=WARMUP, end=end)
    xhkg = calendars.get_calendar('XHKG', start=WARMUP, end=end)
    mainland = {day.date().isoformat() for day in xshg.sessions}
    hk = {day.date().isoformat() for day in xhkg.sessions}
    half = {day.date().isoformat() for day in xhkg.early_closes}
    return mainland, hk, half


def index_validation(data, mainland, end):
    for index_id, (rows, _) in data.items():
        active = BSE_INDEX_START if index_id == '899050.BJ' else WARMUP
        unexpected = set(rows) - mainland
        missing = {day for day in mainland if active <= day <= end} - rows.keys()
        print(f'{index_id}: {len(rows)} index dates, {len(missing)} missing, '
              f'{len(unexpected)} session conflicts', flush=True)
        if any(day >= START for day in unexpected):
            raise ValueError(f'Index/calendar date conflict for {index_id}: {sorted(unexpected)}')


def seed(db, indexes, connects, date_sets, end, limit=None):
    mainland, hk, half = date_sets
    connect_days = {channel: {row[1] for row, _ in values} for channel, values in connects.items()}
    dates = pd.date_range(WARMUP if limit is None else min(limit), end if limit is None else max(limit))
    with db:
        for exchange in MARKETS:
            first = BSE_START if exchange == 'BSE' else WARMUP
            for suffix, label, scope_type in [('TOTAL', '股票合计', 'exchange_stocks'), ('A', 'A股', 'a_shares')]:
                if exchange != 'BSE' or suffix == 'TOTAL':
                    db.execute('INSERT OR IGNORE INTO market_scope VALUES(?,?,?,?,?,?,?)',
                               (exchange + '_' + suffix, exchange, label, scope_type, first, None,
                                '交易所股票合计' if suffix == 'TOTAL' else '相应交易日各A股板块合计'))
        for scope, (exchange, name, first, last) in BOARDS.items():
            db.execute('INSERT OR IGNORE INTO market_scope VALUES(?,?,?,?,?,?,?)',
                       (scope, exchange, name, 'board', first, last, '交易所板块原表'))
        for index_id, (name, market, _, history, published, url) in INDEXES.items():
            db.execute('INSERT OR IGNORE INTO index_definition VALUES(?,?,?,?,?,?)',
                       (index_id, name, market, history, published, url))
        calendar_payload = json.dumps({'XSHG': sorted(mainland), 'XHKG': sorted(hk),
                                       'XHKG_early_closes': sorted(half), 'connect_observed':
                                       {code: sorted(days) for code, days in connect_days.items()}}, indent=2)
        _, calendar_snap = archive('calendar', 'https://github.com/gerrymanoim/exchange_calendars',
                                   calendar_payload.encode())
        cal_id = snapshot(db, calendar_snap)
        for timestamp in dates:
            day = timestamp.date().isoformat()
            for code in (*MARKETS, 'XHKG', *CHANNELS):
                reason = None
                if (code == 'BSE' and day < BSE_START) or (code in CHANNELS and day < CHANNELS[code][2]):
                    session = 'not_launched'
                elif code in CHANNELS:
                    if day in connect_days[code]:
                        session = 'half' if day in half and code.endswith('SOUTH') else 'full'
                    elif day not in mainland or day not in hk:
                        session = 'closed'
                        reason = '沪深或香港市场休市'
                    else:
                        # Both markets open is necessary but can be insufficient for historic Connect calendars.
                        continue
                elif code == 'XHKG':
                    session = 'half' if day in half else 'full' if day in hk else 'closed'
                elif day in ('2016-01-04', '2016-01-07'):
                    session, reason = 'half', '熔断提前收市'
                else:
                    session = 'full' if day in mainland else 'closed'
                db.execute('REPLACE INTO calendar_day VALUES(?,?,?,?,?)', (code, day, session, reason, cal_id))
        for index_id, (rows, record) in indexes.items():
            source_id = snapshot(db, record)
            for day, (opening, high, low, close) in sorted(rows.items()):
                if limit is not None and day not in limit:
                    continue
                # Previous close must be the preceding scheduled session.
                prev = preceding_session(day, dates=mainland)
                previous_close = rows[prev][3] if prev in rows else None
                backfill = index_id == '899050.BJ' and day < BSE_INDEX_PUBLISHED
                if backfill:
                    opening = high = low = None
                db.execute('INSERT INTO index_daily VALUES(?,?,?,?,?,?,?,?,?) '
                           'ON CONFLICT(index_id,trade_date) DO UPDATE SET open_points=excluded.open_points, '
                           'high_points=excluded.high_points,low_points=excluded.low_points, '
                           'close_points=excluded.close_points,previous_close_points=excluded.previous_close_points, '
                           'history_type=excluded.history_type,snapshot_id=excluded.snapshot_id '
                           "WHERE excluded.history_type<>'official_backfill' OR NOT EXISTS ("
                           'SELECT 1 FROM source_snapshot WHERE snapshot_id=index_daily.snapshot_id AND provider=?)',
                           (index_id, day, opening, high, low, close, previous_close,
                            'official_backfill' if backfill else 'published', source_id, BSE_BACKFILL_PROVIDER))
        for values in connects.values():
            for row, record in values:
                if (limit is None and WARMUP <= row[1] <= end) or (limit is not None and row[1] in limit):
                    db.execute('INSERT INTO connect_daily VALUES(?,?,?,?,?,?,?,?,?) '
                               'ON CONFLICT(channel,trade_date,product_scope,currency) DO UPDATE SET '
                               'buy_minor=excluded.buy_minor,sell_minor=excluded.sell_minor, '
                               'turnover_minor=excluded.turnover_minor,buy_sell_status=excluded.buy_sell_status, '
                               "snapshot_id=excluded.snapshot_id WHERE excluded.buy_sell_status<>'missing' "
                               "OR connect_daily.buy_sell_status<>'available'", (*row, snapshot(db, record)))


def preceding_session(day, dates):
    current = date.fromisoformat(day)
    for offset in range(1, 40):
        prior = (current - timedelta(days=offset)).isoformat()
        if prior in dates:
            return prior
    return None


def daily_report_scopes(db, exchange, day):
    scopes = [row[0] for row in db.execute(
        'SELECT scope_id FROM market_scope WHERE exchange=? AND valid_from<=?'
        ' AND (valid_to IS NULL OR valid_to>=?) ORDER BY scope_id', (exchange, day, day))]
    expected = daily_scopes(exchange, day)
    if not scopes or scopes != expected:
        raise ValueError(f'{day} {exchange} 交易所日报适用范围定义有误：{scopes} / {expected}')
    return scopes


def daily_report_gaps(db, exchange, day):
    actual = {(scope, metric): (value, status, provider) for scope, metric, value, status, provider in db.execute(
        'SELECT m.scope_id,m.metric,m.value,m.status,s.provider FROM market_daily m '
        'JOIN market_scope r USING(scope_id) LEFT JOIN source_snapshot s USING(snapshot_id) '
        'WHERE r.exchange=? AND m.trade_date=?', (exchange, day))}
    gaps = []
    providers = {exchange, 'SZSE-day-xlsx'} if exchange == 'SZSE' else {exchange}
    for scope in daily_report_scopes(db, exchange, day):
        for metric in METRICS:
            row = actual.get((scope, metric))
            if row is None:
                issue = 'missing_row'
            elif row[0] is None:
                issue = 'missing_value'
            elif row[1] not in ('observed', 'reconstructed') or row[2] not in providers:
                issue = 'invalid_evidence'
            else:
                continue
            gaps.append((scope, metric, issue))
    return gaps


def save_market_results(db, results, *, only=None):
    for (exchange, day), rows, record, error in results:
        source_id = snapshot(db, record) if record is not None else None
        scopes = daily_report_scopes(db, exchange, day)
        for scope in scopes:
            for metric in METRICS:
                if only is not None and (scope, metric) not in only:
                    continue
                value = rows.get(scope, {}).get(metric)
                if value is None:
                    note = error or '当前报表缺少该分项'
                    status = 'missing'
                else:
                    status = 'observed'
                    note = None
                    if scope in ('SSE_A', 'SZSE_A'):
                        status, note = 'reconstructed', '同一官方日表的A股板块相加'
                    if scope == 'SSE_TOTAL':
                        delta = value - sum(rows.get(board, {}).get(metric) or 0
                                            for board in ('SSE_A', 'SSE_MAIN_B'))
                        if metric == 'turnover' and day < '2019-07-22':
                            note = '历史股票合计按官方原表，可能含股票回购'
                        elif day >= '2021-12-27' and abs(delta) <= (2_000_000 if metric != 'listed_count' else 0):
                            note = '官方日表或同日报表股票分项汇总，金额原表单位亿元'
                db.execute('INSERT INTO market_daily VALUES(?,?,?,?,?,?,?) '
                           'ON CONFLICT(scope_id,trade_date,metric) DO UPDATE SET value=excluded.value, '
                           'status=excluded.status,snapshot_id=excluded.snapshot_id,method_note=excluded.method_note '
                           'WHERE (excluded.value IS NOT NULL OR market_daily.value IS NULL) AND '
                           '(market_daily.value IS NOT excluded.value OR market_daily.status IS NOT excluded.status '
                           'OR market_daily.snapshot_id IS NOT excluded.snapshot_id '
                           'OR market_daily.method_note IS NOT excluded.method_note)',
                           (scope, day, metric, value, status, source_id, note))


def get_markets(db, days, workers, refresh=False, markets=MARKETS):
    targets = [(market, day) for day in sorted(days) for market in markets if market != 'BSE' or day >= BSE_START]
    if not refresh:
        targets = [(market, day) for market, day in targets if daily_report_gaps(db, market, day)]
    for offset in range(0, len(targets), 150):
        batch = targets[offset:offset + 150]
        with ThreadPoolExecutor(max_workers=workers) as executor:
            results = list(executor.map(lambda item: market_day(item, refresh), batch))
        with db:
            save_market_results(db, results)
        failures = [(item, error) for item, _, _, error in results if error]
        print(f'{min(len(targets), offset + len(batch))}/{len(targets)} market requests, '
              f'{len(failures)} unverified in batch', flush=True)
        if failures:
            print('  ', failures[:3], flush=True)


def write_csv(path, header, rows):
    from io import StringIO
    stream = StringIO(newline='')
    writer = csv.writer(stream)
    writer.writerow(header)
    writer.writerows(rows)
    atomic_bytes(path, stream.getvalue().encode('utf-8-sig'))


def sample_values(db, directory):
    expected = {'000001.SH': 3096.58, '399001.SZ': 9364.50, '399106.SZ': 1777.37, '899050.BJ': 1044.07}
    rows = []
    for label, points in expected.items():
        actual = db.execute('SELECT close_points,previous_close_points,open_points FROM index_daily '
                            'WHERE index_id=? AND trade_date=?', (label, SAMPLE)).fetchone()
        assert actual and abs(actual[0] - points) <= .005, (label, actual, points)
        rows.append((label, '收盘点位', actual[0], points, '一致'))
        rows.append((label, '昨收至今开 (%)', round((actual[2]/actual[1]-1)*100, 4), '', '日线复算'))
        rows.append((label, '今开至今收 (%)', round((actual[0]/actual[2]-1)*100, 4), '', '日线复算'))
    for market in MARKETS:
        scopes = [market + '_TOTAL'] + ([market + '_A'] if market != 'BSE' else [])
        for scope in scopes:
            for metric in METRICS:
                field = db.execute('SELECT value,snapshot_id FROM market_daily WHERE scope_id=? AND trade_date=? '
                                   'AND metric=?', (scope, SAMPLE, metric)).fetchone()
                assert field and field[0] and field[1], (scope, metric, field)
                rows.append((scope, f'{metric} (亿元)', round(field[0]/10**10, 6), '', '官方当日原表'))
    assert abs(db.execute("SELECT value FROM market_daily WHERE scope_id='BSE_TOTAL' AND metric='turnover' "
                          "AND trade_date=?", (SAMPLE,)).fetchone()[0] / 10**10 - 308.89) <= .005
    fields = db.execute('SELECT channel,currency,turnover_minor,net_buy_minor,buy_sell_status '
                        'FROM connect_daily_analysis WHERE trade_date=? ORDER BY channel', (SAMPLE,)).fetchall()
    assert len(fields) == 4 and all(row[2] for row in fields), fields
    assert all(row[3] is None and row[4] == 'not_disclosed' for row in fields if row[0].endswith('NORTH'))
    south_net = sum(row[3] for row in fields if row[0].endswith('SOUTH')) / 10**10
    assert abs(south_net - 153.73) <= .005
    for channel, ccy, gross, net, status in fields:
        rows.append((channel, f'成交总额 (亿{ccy})', gross/10**10, '', '逐通道'))
        rows.append((channel, f'净买入 (亿{ccy})', net/10**10 if net is not None else '', '', status))
    rows.append(('港股通合计', '净买入 (亿HKD)', south_net, 153.73, '按披露精度吻合'))
    total, = db.execute("SELECT SUM(value) FROM market_daily WHERE scope_id IN ('SSE_TOTAL','SZSE_TOTAL') "
                        "AND metric='turnover' AND trade_date=?", (SAMPLE,)).fetchone()
    rows.append(('沪深交易所合计', '官方股票成交额 (亿元)', total/10**10, 15878,
                 '报道为约数，官方股票与行情报价口径存在差异'))
    mappings = db.execute("SELECT calendar_code,reaction_date,reaction_phase FROM event_market m "
                          "JOIN market_event e USING(event_id) WHERE e.title LIKE '中国公布对美关税%'").fetchall()
    assert len(mappings) == 3, mappings
    for market, reaction, phase in mappings:
        assert (reaction, phase) == (SAMPLE, 'open')
        rows.append((market, '关税反制首次可交易时间', f'{reaction} 开盘', '2025-04-07 开盘', '一致'))
    for market, scope in [('SSE', 'SSE_A'), ('SZSE','SZSE_A'), ('BSE','BSE_TOTAL')]:
        breadth = db.execute('SELECT value FROM market_daily WHERE scope_id=? AND trade_date=? AND metric=?',
                             (scope, SAMPLE, 'up_count')).fetchone()
        rows.append((market, '上涨家数', breadth[0] if breadth else '', 14 if market == 'BSE' else '',
                     '有逐日来源' if breadth else '待补'))
    write_csv(directory / 'sample-reconciliation.csv', ['序列', '字段', '计算值', '外部参照', '结果'], rows)


def save_events(db, mainland, end=None):
    from datetime import datetime, time, timezone
    from zoneinfo import ZoneInfo

    from .event_sources import load_events
    from .sources import Snapshot

    shanghai = ZoneInfo('Asia/Shanghai')
    # Final CSI 300 circuit breakers. From these instants stocks never reopened that day.
    early_close = {'2016-01-04': time(13, 33), '2016-01-07': time(9, 58)}
    for event in load_events():
        published = event['date']
        if end is not None and published > end:
            continue
        summary = event['summary']
        instant = None
        local_day = published
        if event['time']:
            instant = datetime.fromisoformat(f'{published}T{event["time"]}').replace(
                tzinfo=ZoneInfo(event['timezone']))
            local_day = instant.astimezone(shanghai).date().isoformat()
        elif event['timezone'] != 'Asia/Shanghai':
            summary += '。首发时刻未核实，跨时区的市场反应日待定'
        if receipt := event.get('receipt'):
            snap = Snapshot(**receipt)
        else:
            _, snap = archive('event-register', event['url'],
                              json.dumps(event, ensure_ascii=False, sort_keys=True).encode())
        source_id = snapshot(db, snap)
        db.execute('INSERT INTO market_event(title,category,issuer,published_local_date,published_timezone,'
                   'published_at_utc,effective_date,summary,snapshot_id) VALUES(?,?,?,?,?,?,?,?,?) '
                   'ON CONFLICT(issuer,title,published_local_date) DO UPDATE SET '
                   'category=excluded.category,published_timezone=excluded.published_timezone,'
                   'summary=excluded.summary, snapshot_id=excluded.snapshot_id,'
                   'published_at_utc=excluded.published_at_utc,effective_date=excluded.effective_date',
                   (event['title'], event['category'], event['issuer'], published, event['timezone'],
                    instant.astimezone(timezone.utc).isoformat() if instant else None,
                    event['effective'] or None, summary, source_id))
        event_id = db.execute('SELECT event_id FROM market_event WHERE issuer=? AND title=? AND published_local_date=?',
                              (event['issuer'], event['title'], published)).fetchone()[0]
        published_clock = instant.astimezone(shanghai).time() if instant else None
        close = early_close.get(local_day, time(15))
        for market in event['markets'].split('|'):
            if not instant and event['timezone'] != 'Asia/Shanghai':
                reaction, phase = None, 'uncertain'
            elif local_day not in mainland or published_clock is not None and published_clock >= close:
                reaction = min((day for day in mainland if day > local_day), default=None)
                phase = 'open' if reaction else 'uncertain'
            elif published_clock is None:
                reaction, phase = local_day, event.get('confirmed_phase', 'uncertain')
            else:
                reaction = local_day
                phase = 'open' if published_clock <= time(9, 30) else 'intraday'
            if reaction and not db.execute('SELECT 1 FROM calendar_day WHERE calendar_code=? AND day=? '
                                           "AND session IN ('full','half')", (market, reaction)).fetchone():
                reaction, phase = None, 'uncertain'
            db.execute('REPLACE INTO event_market VALUES(?,?,?,?)', (event_id, market, reaction, phase))


def run(stage, end, workers, refresh, markets=MARKETS):
    date_sets = calendar_dates(end)
    mainland, _, _ = date_sets
    last = max(mainland)
    earliest = WARMUP
    with ThreadPoolExecutor(4) as executor:
        indexes = dict(zip(INDEXES, executor.map(lambda key: index_series(key, earliest, last, refresh), INDEXES)))
        connects = dict(zip(CHANNELS, executor.map(lambda key: connect_series(key, refresh), CHANNELS)))
    index_validation(indexes, mainland, last)
    out = ROOT / 'output'
    sample_path = ROOT / 'data/sample.sqlite'
    sample_days = sorted(mainland)
    pos = sample_days.index(SAMPLE)
    allowed = set(sample_days[pos-40:pos+21])
    if stage == 'sample':
        with connect_db(sample_path) as db:
            seed(db, indexes, connects, date_sets, last, allowed)
            get_markets(db, allowed.union(day for day in PROBE_DATES if day <= last), workers, refresh)
            save_events(db, mainland)
            sample_values(db, out)
            verify_db(db)
    else:
        if not sample_path.exists():
            raise ValueError('Run the sample validation first')
        with sqlite3.connect(sample_path) as sample:
            sample_values(sample, out)
            verify_db(sample)
        with connect_db(ROOT / 'data/market.sqlite') as db:
            seed(db, indexes, connects, date_sets, last)
            import_sample(db, sample_path)
            get_markets(db, {d for d in mainland if d >= WARMUP}, workers, refresh, markets)
            save_events(db, mainland)
            if markets == MARKETS:
                sample_values(db, out)
            verify_db(db)


def verify_db(db):
    if db.execute('PRAGMA integrity_check').fetchone() != ('ok',):
        raise ValueError('SQLite integrity check failed')
    if db.execute('PRAGMA foreign_key_check').fetchone() is not None:
        raise ValueError('SQLite foreign-key check failed')


def import_sample(db, sample_path):
    db.execute('ATTACH DATABASE ? AS checked_sample', (str(sample_path),))
    try:
        with db:
            db.execute('INSERT OR IGNORE INTO source_snapshot(provider,source_url,fetched_at,raw_path,sha256) '
                       'SELECT provider,source_url,fetched_at,raw_path,sha256 FROM checked_sample.source_snapshot')
            db.execute('INSERT INTO market_daily '
                       'SELECT m.scope_id,m.trade_date,m.metric,m.value,m.status,s.snapshot_id,m.method_note '
                       'FROM checked_sample.market_daily m '
                       'JOIN checked_sample.source_snapshot ss ON ss.snapshot_id=m.snapshot_id '
                       'JOIN main.source_snapshot s ON ss.source_url=s.source_url AND ss.sha256=s.sha256 '
                       'WHERE m.value IS NOT NULL ON CONFLICT(scope_id,trade_date,metric) DO UPDATE SET '
                       'value=excluded.value,status=excluded.status,snapshot_id=excluded.snapshot_id,'
                       'method_note=excluded.method_note WHERE market_daily.value IS NULL')
    finally:
        db.execute('DETACH DATABASE checked_sample')

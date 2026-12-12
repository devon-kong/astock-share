"""Incremental capture: independent roster, per-symbol progress and immutable provenance."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo
import json

from .daily_breadth import API, official_anchors, prices, read_record, report_rows
from .national_breadth_source import full_day_suspensions
from .pipeline import snapshot
from .sources import Snapshot, get, atomic_bytes

BASE = 'https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.'
HISTORY = 'Sina-moneyflow'
SIDES = 'Sina-moneyflow-close'
CN = ZoneInfo('Asia/Shanghai')
PAGE_LIMIT = 500  # upstream maximum, not the normal page size
OVERLAP = 3


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS sina_flow_observation (
        trade_date TEXT, symbol TEXT, kind TEXT CHECK(kind IN ('history','sides')),
        fetched_at TEXT, snapshot_id INTEGER REFERENCES source_snapshot,
        PRIMARY KEY(trade_date,symbol,kind,fetched_at,snapshot_id)) WITHOUT ROWID''')
    db.execute('''CREATE TABLE IF NOT EXISTS sina_flow_check (
        trade_date TEXT, symbol TEXT, checked_for TEXT, PRIMARY KEY(trade_date,symbol)) WITHOUT ROWID''')
    db.execute('''CREATE TABLE IF NOT EXISTS sina_flow_session (
        trade_date TEXT PRIMARY KEY, completed INTEGER NOT NULL DEFAULT 0,
        sides_expected INTEGER, sides_verified INTEGER, last_attempt TEXT, retry_for TEXT) WITHOUT ROWID''')
    columns = {row[1] for row in db.execute('PRAGMA table_info(sina_flow_session)')}
    for column in ('last_attempt','retry_for'):
        if column not in columns:
            db.execute(f'ALTER TABLE sina_flow_session ADD COLUMN {column} TEXT')


def pending_sessions(db, start):
    """Find unfinished attempts plus holes inside the already archived interval."""
    if available(db, 'market_money_flow_daily'):
        skip_history = ("AND NOT EXISTS(SELECT 1 FROM free_flow_coverage WHERE trade_date=day)"
                        if available(db, "free_flow_coverage") else "")
        db.execute(f'''INSERT OR IGNORE INTO sina_flow_session(trade_date)
            SELECT day FROM calendar_day WHERE calendar_code='SSE' AND session IN ('full','half')
            AND day BETWEEN (SELECT min(trade_date) FROM market_money_flow_daily WHERE dimension='market')
                        AND (SELECT max(trade_date) FROM market_money_flow_daily WHERE dimension='market')
            AND day < ? AND (SELECT count(*) FROM market_money_flow_daily
                WHERE trade_date=day AND dimension='market'
                AND scope_id IN ('SSE_A','SZSE_A','BSE_TOTAL'))<>CASE WHEN day<'2021-11-15' THEN 2 ELSE 3 END {skip_history}''',(start,))
    return [d for d, in db.execute('SELECT trade_date FROM sina_flow_session WHERE (completed=0 OR retry_for IS NOT NULL) '
                                   'AND trade_date<? ORDER BY last_attempt,trade_date LIMIT 3',(start,))]


def available(db, table):
    return db.execute('SELECT 1 FROM sqlite_schema WHERE name=?', (table,)).fetchone() is not None


def sessions(db, start, end):
    return [row[0] for row in db.execute("SELECT day FROM calendar_day WHERE calendar_code='SSE' "
        "AND session IN ('full','half') AND day BETWEEN ? AND ? ORDER BY day", (start,end))]


def universe(db, raw, day, *, acquire=False):
    return universe_evidence(db, raw, day, acquire=acquire)[0]


def universe_evidence(db, raw, day, *, acquire=False):
    """Never infer suspension/delisting from an absent Sina row or an empty page."""
    breadth = raw/'daily-breadth'/(day+'.json')
    dated = raw/HISTORY/(day+'-universe.json')
    if breadth.is_file():
        evidence = json.loads(breadth.read_bytes())
        if evidence['trade_date'] != day:
            raise ValueError(f'{day} 日度宽度日期不符')
        refs = evidence['sources']
        roster = prices(refs['valuations'], day)
        suspended = set(evidence['suspended'])
        first = set(evidence.get('first_listings', ()))
    else:
        if dated.is_file():
            refs = json.loads(dated.read_bytes())
        elif acquire:
            refs = {}
            for key, name, provider, filters, size in [
                ('valuations','RPT_VALUEANALYSIS_DET','national-breadth-valuations',f"(TRADE_DATE='{day}')",6000),
                ('ipos','RPTA_APP_IPOAPPLY','national-breadth-ipo',f"(LISTING_DATE='{day}')",500),
                ('suspensions','RPT_CUSTOM_SUSPEND_DATA_INTERFACE','national-breadth-suspensions',
                 f'''(MARKET="全部")(DATETIME='{day}')''',6000),
            ]:
                params = dict(reportName=name, columns='ALL', filter=filters, pageSize=size)
                if key == 'valuations':
                    params.update(pageNumber=1, sortColumns='SECUCODE', sortTypes=1)
                refs[key] = vars(get(provider, API, params)[1])
        else:
            raise FileNotFoundError(dated)
        roster = prices(refs['valuations'], day)
        first = {r['SECUCODE'] for r in report_rows(refs['ipos'], allow_empty=True) if r['LISTING_DATE'][:10]==day}
        susp = refs['suspensions']
        suspended = full_day_suspensions(json.loads(read_record(susp)), day) if report_rows(susp, allow_empty=True) else set()
    official = official_anchors(db, day)
    if not (suspended | first) <= roster.keys() or any(
        sum(code.endswith('.'+venue) for code in roster) != official[scope]['listed_count']['value']
        for venue, scope in [('SH','SSE_A'),('SZ','SZSE_A'),('BJ','BSE_TOTAL')]
    ):
        raise ValueError(f'{day} 独立挂牌/停牌覆盖不符')
    if not breadth.is_file() and not dated.is_file():
        atomic_bytes(dated, json.dumps(refs, separators=(',', ':')).encode(), durable=True)
    expected = {code[-2:].lower()+code[:6]: (code not in suspended,
                None if code in first or code in suspended else row['CHANGE_RATE']) for code,row in roster.items()}
    return expected, roster, refs


class IncompleteHistory(ValueError):
    def __init__(self, message, found):
        super().__init__(message)
        self.found = found


def history(symbol, wanted, depth, request=get):
    """Keep verified pages even when a later page fails."""
    from .money_flow import history_amounts

    found = {}
    try:
        _history_pages(symbol, wanted, depth, request, history_amounts, found)
    except Exception as exc:
        raise IncompleteHistory(str(exc), found) from exc
    return found


def _history_pages(symbol, wanted, depth, request, history_amounts, found):
    size = min(PAGE_LIMIT, max(3, depth))
    earliest = min(wanted)
    previous = None
    # Avoid tying the stopping predicate to row count when the upstream silently
    # caps page size. Repeating or overlapping pages are not evidence of exhaustion.
    for page in range(1, 1 + (20_000 + size - 1)//size):
        params = dict(daima=symbol, num=size, page=page, sort='opendate', asc=0)
        body, record = request(HISTORY, BASE+'ssl_qsfx_lscjfb', params, refresh=True, pointer=False)
        rows = json.loads(body)
        if not isinstance(rows, list) or len(rows) > size:
            raise ValueError(f'{symbol} 历史响应不是有效分页')
        dates = []
        for row in rows:
            day = row['opendate']
            if datetime.strptime(day,'%Y-%m-%d').date().isoformat() != day:
                raise ValueError(f'{symbol} 历史日期无效')
            dates.append(day)
        if any(left <= right for left,right in zip(dates,dates[1:])) or (dates and previous and previous <= dates[0]):
            raise ValueError(f'{symbol} 历史分页重复或失序')
        for day,row in zip(dates,rows):
            if day in wanted:
                history_amounts(row)
                if not any(Decimal(row[f'r{i}']) > 0 for i in range(4)):
                    continue  # independent roster says it traded; zero is not satisfactory
                found[day] = (row,record)
        if not dates or dates[-1] <= earliest or found.keys() == wanted:
            return
        previous = dates[-1]
    raise ValueError(f'{symbol} 历史分页超出安全上限')


def add(db, day, symbol, kind, record):
    db.execute('INSERT OR IGNORE INTO sina_flow_observation VALUES(?,?,?,?,?)',
               (day,symbol,kind,record.fetched,snapshot(db,record)))


def observations(db, day):
    """Keep all versions in the inventory; select newest per symbol and kind for landing."""
    values = defaultdict(dict)
    for symbol,kind,observed,provider,url,path,digest in db.execute('''
        SELECT o.symbol,o.kind,o.fetched_at,s.provider,s.source_url,s.raw_path,s.sha256
        FROM sina_flow_observation o JOIN source_snapshot s USING(snapshot_id)
        WHERE o.trade_date=? ORDER BY o.fetched_at,o.snapshot_id''', (day,)):
        values[symbol][kind] = Snapshot(provider,url,path,digest,observed)
    return values


def same_day_side(stamp, day):
    if not stamp:
        return False
    local = datetime.fromisoformat(stamp).astimezone(CN)
    return local.date().isoformat() == day and local.hour >= 15


def source_rows(db, day):
    if not available(db, 'stock_money_flow_daily'):
        return {}
    return {symbol:(Snapshot(hp,hu,hr,hh,ht), Snapshot(sp,su,sr,sh,st) if st else None)
            for symbol,hp,hu,hr,hh,ht,sp,su,sr,sh,st in db.execute('''
                SELECT symbol,h.provider,h.source_url,h.raw_path,h.sha256,h.fetched_at,
                       s.provider,s.source_url,s.raw_path,s.sha256,s.fetched_at
                FROM stock_money_flow_daily d JOIN source_snapshot h ON d.snapshot_id=h.snapshot_id
                LEFT JOIN source_snapshot s ON d.close_snapshot_id=s.snapshot_id WHERE trade_date=?''',(day,))}


def dated_row(record, day):
    rows = [r for r in json.loads(read_record(vars(record))) if r['opendate'] == day]
    if len(rows) != 1:
        raise ValueError(f'{day} 不存在唯一的资金原表行')
    return rows[0]


def capture(db, raw, start, end, *, force=False, clock=None):
    from .money_flow import close_amounts

    clock = clock or (lambda: datetime.now(CN))
    now = clock()
    today = now.date().isoformat()
    if end > today or (end == today and now.hour < 15):
        raise ValueError('资金明细尚未收盘')
    days = sessions(db,start,end)
    if not days:
        raise ValueError('缺少研究交易日历')
    initialize(db)
    with db:
        db.executemany('INSERT INTO sina_flow_session(trade_date,last_attempt) VALUES(?,?) '
                       'ON CONFLICT(trade_date) DO UPDATE SET last_attempt=excluded.last_attempt',
                       ((d,now.isoformat()) for d in days))
        if force:
            db.execute('DELETE FROM sina_flow_check WHERE trade_date BETWEEN ? AND ?', (start,end))
            db.execute('UPDATE sina_flow_session SET retry_for=? WHERE trade_date BETWEEN ? AND ?', (end,start,end))
    work, current_rows, errors = defaultdict(set), {}, []
    required, gap_days = {}, set()
    side_today = set()
    counts = {}
    for day in days:
        try:
            expected = universe(db, raw, day, acquire=True)
        except Exception as exc:
            errors.append((day, str(exc)))
            gap_days.add(day)
            with db:
                db.execute('UPDATE sina_flow_session SET retry_for=coalesce(retry_for,?) WHERE trade_date=?', (end,day))
            continue
        existing = source_rows(db,day)
        observed = observations(db,day)
        retry, = db.execute('SELECT retry_for FROM sina_flow_session WHERE trade_date=?', (day,)).fetchone()
        required[day] = retry or end
        done = {s for s, in db.execute('SELECT symbol FROM sina_flow_check WHERE trade_date=? AND checked_for>=?', (day,required[day]))}
        active = {s for s, (traded, _) in expected.items() if traded}
        counts[day] = len(active)
        for symbol in active:
            rec = observed.get(symbol, {})
            prior_history, prior_side = existing.get(symbol,(None,None))
            saved = rec.get('history') or prior_history
            if force or not saved or ((retry or day in days[-OVERLAP:]) and symbol not in done):
                work[symbol].add(day)
            if day != today:
                continue
            side = rec.get('sides') or prior_side
            valid_side = bool(side and same_day_side(side.fetched, day))
            if day not in work[symbol] and valid_side and side and saved and (
                datetime.fromisoformat(saved.fetched) > datetime.fromisoformat(side.fetched)
            ):
                try:
                    close_amounts(json.loads(read_record(vars(side))), dated_row(saved,day))
                except (ValueError, OSError, KeyError):
                    valid_side = False
            if day in work[symbol] or not valid_side:
                side_today.add(symbol)
                if saved and day not in work[symbol]:
                    current_rows[symbol] = saved
        with db:
            db.execute('UPDATE sina_flow_session SET sides_expected=? WHERE trade_date=?', (len(active),day))
    with db:
        for day in set().union(*work.values()):
            db.execute('UPDATE sina_flow_session SET retry_for=? WHERE trade_date=?', (required[day],day))

    # Use a single request per stock in normal refreshes, including the overlap.
    # For old gaps use a true calendar-session depth hint, never a fixed 500-row dump.
    oldest = min((day for ds in work.values() for day in ds), default=end)
    depth = {d:i for i,d in enumerate(reversed(sessions(db,oldest,today)),1)}

    def fetch(symbol):
        wanted = work[symbol]
        found, side, errors = {}, None, []
        if wanted:
            try:
                found = history(symbol,wanted,max(depth.get(d,1) for d in wanted)+1)
                if missing := wanted-found.keys():
                    errors.append('缺少成交日 '+','.join(sorted(missing)))
            except IncompleteHistory as exc:
                found = exc.found
                errors.append(str(exc))
            except Exception as exc:
                errors.append(str(exc))
        if symbol in side_today:
            try:
                current = found.get(today)
                if current:
                    row = current[0]
                elif symbol in current_rows:
                    row = dated_row(current_rows[symbol],today)
                else:
                    raise ValueError('当日历史未核齐，不能核验单边金额')
                stamp = clock()
                if stamp.date().isoformat() != today or stamp.hour < 15:
                    raise ValueError('已错过单边原表采集窗口')
                body, rec = get(SIDES,BASE+'ssi_ssfx_flzjtj',{'daima':symbol},refresh=True,pointer=False)
                observed = datetime.fromisoformat(rec.fetched).astimezone(CN)
                if observed.date().isoformat()!=today or observed.hour<15:
                    raise ValueError('单边响应跨日，不能归前一交易日')
                close_amounts(json.loads(body),row)
                side = rec
            except Exception as exc:
                errors.append(str(exc))
        return symbol, found, side, errors

    pending = iter(sorted({s for s, ds in work.items() if ds} | side_today))
    count = ok = failed = 0
    with ThreadPoolExecutor(6) as pool:
        futures = {pool.submit(fetch,s) for s in [next(pending,None) for _ in range(12)] if s is not None}
        while futures:
            ready, futures = wait(futures, return_when=FIRST_COMPLETED)
            with db:
                for future in ready:
                    symbol, found, side, problems = future.result()
                    gap_days.update(work[symbol]-found.keys())
                    for day, (_, record) in found.items():
                        add(db,day,symbol,'history',record)
                        db.execute('INSERT INTO sina_flow_check VALUES(?,?,?) ON CONFLICT(trade_date,symbol) '
                                   'DO UPDATE SET checked_for=max(checked_for,excluded.checked_for)', (day,symbol,required[day]))
                    if side is not None:
                        add(db,today,symbol,'sides',side)
                        db.execute('UPDATE sina_flow_session SET retry_for=coalesce(retry_for,?) WHERE trade_date=?',
                                   (required[today],today))
                    if problems:
                        if len(errors) < 12:
                            errors.append((symbol, '; '.join(problems)))
                        failed += 1
                    else:
                        ok += 1
                    count += 1
                    if replacement := next(pending,None):
                        futures.add(pool.submit(fetch,replacement))
            if count//250 != (count-len(ready))//250:
                print(f'新浪逐股: 已检查 {count}，完成 {ok}，待重试 {failed}', flush=True)
    return days, counts, errors, failed, gap_days

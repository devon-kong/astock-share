"""Replay dated Sina security snapshots into SQLite with point-in-time membership."""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo
import gzip
import json
import re

import duckdb

from .bse_breadth_source import BSE_OUTPUT, jsonp, memberships
from .daily_breadth import read_record
from .daily_structure import INDUSTRY
from .hs_breadth_source import MANIFEST
from .pipeline import connect_db, snapshot
from .sources import ROOT, Snapshot, atomic_bytes, get

RAW = ROOT / 'data/raw'
BUCKETS = ('super', 'large', 'small', 'retail')
VENUES = {'sh': 'SSE_A', 'sz': 'SZSE_A', 'bj': 'BSE_TOTAL'}
CODE_CHANGE = ('sz302132', '2025-02-17')
NET_COLUMNS = ['net_minor', *(bucket + '_net_minor' for bucket in BUCKETS)]
CLOSE_COLUMNS = [bucket + '_' + side + '_minor' for side in ('in', 'out') for bucket in BUCKETS]
TOTAL_COLUMNS = [bucket + '_amount_minor' for bucket in BUCKETS]
METRICS = NET_COLUMNS + TOTAL_COLUMNS + CLOSE_COLUMNS


def cents(v):
    return int((Decimal(v) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def roster(as_of=None):
    # An incremental close may have reconciled listing changes after the
    # archived BaoStock master. Reuse that dated roster when replaying it.
    if as_of is not None:
        path = RAW/'Sina-moneyflow'/(as_of+'-roster.json')
        if path.exists():
            record = json.loads(path.read_bytes())
            evidence = json.loads((RAW/'daily-breadth'/(as_of+'.json')).read_bytes())
            from .daily_breadth import prices
            live = {t[-2:].lower()+t[:6] for t in prices(evidence['sources']['valuations'],as_of)}
            listed = {s for s,(first,last) in record.items() if first<=as_of and (not last or last>as_of)}
            if live != listed:
                raise ValueError(f'{as_of} 归档挂牌名录与已核验逐股行情不符')
            return record
    bundle = json.loads(gzip.decompress(read_record(json.loads(MANIFEST.read_bytes())['baostock'])))
    rows = {s.replace('.', ''): (first, last) for s, _, first, last, kind, _ in bundle['master']['rows']
            if kind == '1' and first and s.startswith(('sh.6', 'sz.00', 'sz.30'))}
    # SZSE code change notice: 300114 became 302132 on 2025-02-17.
    # The vendor repeats pre-change trades under both symbols.
    new_code, effective = CODE_CHANGE
    rows[new_code] = (effective, rows[new_code][1])
    beijing, _, _ = memberships(json.loads(BSE_OUTPUT.read_bytes()), False)
    rows.update({'bj' + code: span for code, span in beijing.items()})
    return rows


def capture(db, start, end, *, force=False, clock=None):
    from .sina_incremental import capture as incremental_capture
    return incremental_capture(db, RAW, start, end, force=force, clock=clock)


def refresh(db, start, end, *, force=False, rolling=False, clock=None):
    """Capture partial successes, then independently land each covered session."""
    from .sina_incremental import CN, OVERLAP, initialize, pending_sessions, sessions
    initialize(db)
    if rolling:
        overlap = db.execute("SELECT day FROM calendar_day WHERE calendar_code='SSE' AND session IN ('full','half') "
                             "AND day<=? ORDER BY day DESC LIMIT ?", (end, OVERLAP)).fetchall()
        if overlap:
            start = min(start, overlap[-1][0])
    # Previously attempted unfinished dates are not hidden by the latest successful
    # aggregate. Work oldest first outside the normal rolling interval, bounded per run.
    with db:
        pending = pending_sessions(db,start) if rolling else []
    if not sessions(db,start,end):
        raise ValueError('指定区间没有已知交易日')
    errors = []
    clock = clock or (lambda: datetime.now(CN))
    today = clock().date().isoformat()
    if end == today:
        try:
            archive_beijing_industry(refresh=True)
        except Exception as exc:
            errors.append(f'北交所行业名录: {exc}')
    labels_by_day = None
    for first,last in [(start,end), *((day,day) for day in pending)]:
        days, _, failures, failed, gaps = capture(db,first,last,force=force,clock=clock)
        for day in days:
            try:
                if day in gaps:
                    raise ValueError('逐股日期待重试；保留此前已核对版本')
                if labels_by_day is None:
                    labels_by_day = industries()
                with db:
                    landed, expected = ingest_incremental_day(db,day,labels_by_day)
                    if day != today or landed == expected:
                        db.execute('UPDATE sina_flow_session SET retry_for=NULL WHERE trade_date=? AND retry_for IS NOT NULL',(day,))
                    else:
                        db.execute('UPDATE sina_flow_session SET retry_for=coalesce(retry_for,?) WHERE trade_date=?',(day,day))
                print(f'{day} 新浪分档已对账；单边 {landed}/{expected}', flush=True)
                if day == today and landed != expected:
                    errors.append(f'{day} 当日单边尚缺 {expected-landed} 只')
            except Exception as exc:
                with db:
                    db.execute('UPDATE sina_flow_session SET retry_for=coalesce(retry_for,?) WHERE trade_date=?',(day,day))
                errors.append(f'{day} 资金未入库：{exc}')
        if failures or failed:
            errors.extend(f'{symbol}: {message}' for symbol,message in failures[:4])
    if errors:
        raise ValueError('；'.join(errors))


def archive_beijing_industry(refresh=False):
    _, day, evidence = memberships(json.loads(BSE_OUTPUT.read_bytes()),refresh)
    records = [r for r in evidence if 'nqxxController' in r['url']]
    if not records:
        raise ValueError('缺少北交所上市公司名录分页')
    directory = RAW/'BSE-industry'
    directory.mkdir(parents=True,exist_ok=True)
    atomic_bytes(directory/(day+'.json'),json.dumps(records).encode())


def industries():
    by_day = defaultdict(dict)
    with duckdb.connect(str(RAW / 'breadth/ashare_pit.duckdb'), read_only=True) as pit:
        for day, security, label in pit.execute("""SELECT cast(snap_date as varchar),security_id,industry
            FROM industry WHERE snap_date>='2024-12-01'""").fetchall():
            _, venue, ticker = security.split(':')
            if venue in ('SSE', 'SZSE'):
                by_day[day][('sh' if venue=='SSE' else 'sz')+ticker] = label or '未分类'
    for path in sorted(INDUSTRY.glob('*.ref')):
        source = json.loads(gzip.decompress(read_record(json.loads(path.read_bytes()))))
        dates = {r[0] for r in source['rows']}
        if len(dates)!=1 or max(dates)>path.stem or source['date']!=path.stem:
            raise ValueError(f'沪深行业分类生效日异常 {path.stem}')
        by_day[dates.pop()] = {code.replace('.', ''):label or '未分类' for _,code,_,label,_ in source['rows']}
    # Keep each exchange roster effective from its own source date.
    bj = {}
    for path in sorted((RAW/'BSE-industry').glob('????-??-??.json')):
        pages = [jsonp(read_record(r))[0] for r in json.loads(path.read_bytes())]
        if sorted(p['number'] for p in pages) != list(range(pages[0]['totalPages'])):
            raise ValueError(f'北交所行业名录分页异常 {path.stem}')
        rows = [row for p in pages for row in p['content']]
        roster = {'bj'+r['xxzqdm']:r['xxhyzl'].strip() for r in rows}
        if len(roster)!=len(rows) or len(rows)!=pages[0]['totalElements'] or any(
                r['xxjsrq']!=path.stem.replace('-','') for r in rows):
            raise ValueError(f'北交所行业名录日期或覆盖异常 {path.stem}')
        bj[path.stem] = roster
    combined, mainland, beijing = {}, {}, {}
    for day in sorted(by_day.keys() | bj.keys()):
        mainland = by_day.get(day,mainland)
        beijing = bj.get(day,beijing)
        labels = {re.sub(r'^[A-Z][0-9]+','',v):v for v in mainland.values()}
        combined[day] = dict(mainland)
        for symbol, name in beijing.items():
            combined[day][symbol] = labels.get(name, '北交所·'+name) if name else '未分类'
    return combined


def board_for(symbol):
    if symbol.startswith('bj'):
        return 'BSE_TOTAL'
    if symbol.startswith('sh'):
        return 'SSE_STAR' if symbol.startswith(('sh688', 'sh689')) else 'SSE_MAIN_A'
    return 'SZSE_GEM' if symbol.startswith('sz30') else 'SZSE_MAIN_A'


def close_amounts(live, row):
    buys = [cents(live[f'r{i}_in']) for i in range(4)]
    sells = [cents(live[f'r{i}_out']) for i in range(4)]
    if (Decimal(live['trade']) != Decimal(row['trade'])
            or any(abs(a-b-cents(row[f'r{i}_net'])) > 1 for i, (a,b) in enumerate(zip(buys,sells)))
            or any(abs(cents(live[f'r{i}'])-cents(row[f'r{i}'])) > 1 for i in range(4))
            or min(*buys, *sells) < 0):
        raise ValueError(f"收盘分档与有日期历史记录不符 {row['opendate']}")
    return buys + sells


def history_amounts(row):
    totals = [cents(row[f'r{i}']) for i in range(4)]
    nets = [cents(row[f'r{i}_net']) for i in range(4)]
    net = cents(row['netamount'])
    if min(totals)<0 or any(abs(n)>t+1 for n,t in zip(nets,totals)) or abs(net-sum(nets))>4:
        raise ValueError(f"分档与净额无法核对 {row['opendate']}")
    return net, nets, totals


def ensure_stock_table(db):
    definitions = ','.join(c + ' INTEGER' for c in METRICS)
    db.execute(f"""CREATE TABLE IF NOT EXISTS stock_money_flow_daily (
        symbol TEXT NOT NULL,trade_date TEXT NOT NULL,scope_id TEXT NOT NULL,board TEXT NOT NULL,
        industry TEXT NOT NULL, snapshot_id INTEGER NOT NULL REFERENCES source_snapshot,
        close_snapshot_id INTEGER REFERENCES source_snapshot, {definitions},
        PRIMARY KEY(symbol,trade_date)) WITHOUT ROWID""")
    if 'return_pct' not in {r[1] for r in db.execute('PRAGMA table_info(stock_money_flow_daily)')}:
        db.execute('ALTER TABLE stock_money_flow_daily ADD COLUMN return_pct REAL')
    ensure_rank_columns(db)
    db.execute('CREATE INDEX IF NOT EXISTS stock_flow_date ON stock_money_flow_daily(trade_date)')


def ingest_incremental_day(db, day, labels_by_day=None):
    from .flow_quality import audit_day
    from .sina_incremental import dated_row, observations, same_day_side, source_rows, universe_evidence

    evidence = universe_evidence(db, RAW, day)
    expected = evidence[0]
    active = {s for s,(traded,_) in expected.items() if traded}
    halted = expected.keys()-active
    if not active:
        raise ValueError('没有可核对的交易股票')
    newest = observations(db,day)
    existing = source_rows(db,day)
    refs = {s: newest.get(s, {}).get('history') or existing.get(s,(None,None))[0] for s in active}
    if missing := {s for s,r in refs.items() if r is None}:
        raise ValueError(f'逐股日期未齐 {len(active)-len(missing)}/{len(active)}，例如 {min(missing)}')
    ensure_stock_table(db)
    old_sides = {symbol:side for symbol,(_,side) in existing.items() if side and same_day_side(side.fetched,day)}
    side_path = RAW/'Sina-moneyflow-close'/(day+'.json')
    if side_path.is_file():
        for symbol,record in json.loads(side_path.read_bytes()).items():
            old_sides.setdefault(symbol,Snapshot(**record))
    labels = industries() if labels_by_day is None else labels_by_day
    label_day = max((d for d in labels if d<=day), default=None)
    if label_day is None:
        raise ValueError(f'{day} 缺少有效行业归属快照')
    labels = labels[label_day]
    output = []
    for symbol,record in sorted(refs.items()):
        row = dated_row(record,day)
        net,nets,totals = history_amounts(row)
        if not any(totals):
            raise ValueError(f'{day} {symbol} 已核为成交但新浪没有成交分档')
        side_record = newest.get(symbol, {}).get('sides') or old_sides.get(symbol)
        side_id, detail = None, [None]*8
        if side_record and same_day_side(side_record.fetched,day):
            live = json.loads(read_record(vars(side_record)))
            try:
                detail = close_amounts(live,row)
            except ValueError:
                if datetime.fromisoformat(record.fetched) <= datetime.fromisoformat(side_record.fetched):
                    raise
                # A later, date-bearing history revision invalidated this earlier
                # side observation. Retain the source but don't republish the sides.
            else:
                side_id = snapshot(db,side_record)
        rate = expected[symbol][1]
        output.append((symbol,day,VENUES[symbol[:2]],board_for(symbol),labels.get(symbol,'未分类'),
                       snapshot(db,record),side_id,net,*nets,*totals,*detail,
                       float(rate) if rate is not None else None))
    # Preserve old genuine zero observations on independently verified halts. No
    # synthetic Sina row, and no delisted/out-of-roster row can survive a replay.
    zero = '+'.join(TOTAL_COLUMNS)+'=0'
    preserve = {s for s, in db.execute('SELECT symbol FROM stock_money_flow_daily WHERE trade_date=? AND '+zero,(day,))} & halted
    old_symbols = {s for s, in db.execute('SELECT symbol FROM stock_money_flow_daily WHERE trade_date=?',(day,))}
    db.executemany('DELETE FROM stock_money_flow_daily WHERE symbol=? AND trade_date=?', ((s,day) for s in old_symbols-preserve))
    fields = ['symbol','trade_date','scope_id','board','industry','snapshot_id','close_snapshot_id',*METRICS,'return_pct']
    db.executemany('INSERT INTO stock_money_flow_daily ('+','.join(fields)+') VALUES ('
                   + ','.join('?' for _ in fields) + ')', output)
    aggregate(db,day,day,observed_only=True)
    expected_counts = Counter(VENUES[s[:2]] for s in active)
    counts = dict(db.execute("SELECT scope_id,traded_count FROM market_money_flow_daily WHERE trade_date=? AND dimension='market'",(day,)))
    if counts != expected_counts:
        raise ValueError(f'{day} 落库后的逐所成交数与独立样本不符')
    # Older official rows have complete breadth, but some dates have only listed
    # count/turnover. The independently reconciled universe covers those dates.
    for scope,total,n in db.execute("SELECT scope_id,sum(value),count(value) FROM market_daily WHERE trade_date=? "
            "AND scope_id IN ('SSE_A','SZSE_A','BSE_TOTAL') AND metric IN "
            "('up_count','down_count','flat_count','unclassified_count') GROUP BY scope_id",(day,)):
        if n==4 and expected_counts[scope]!=total:
            raise ValueError(f'{day} {scope} 与官方成交数不一致')
    quality = audit_day(db, RAW, day, evidence)
    sides = quality['same_day_sides']
    db.execute('UPDATE sina_flow_session SET completed=1,sides_expected=?,sides_verified=? WHERE trade_date=?',
               (len(active),sides,day))
    return sides,len(active)


def ingest(db, start, end, *, archive_end=None):
    from .sina_flow_archive import iter_verified_archives

    archive_end = archive_end or end
    histories = json.loads((RAW/'Sina-moneyflow'/(archive_end+'.json')).read_bytes())
    closes = defaultdict(dict)
    for path in sorted((RAW/'Sina-moneyflow-close').glob('????-??-??.json')):
        if start <= path.stem <= end:
            for symbol, record in json.loads(path.read_bytes()).items():
                stamp = datetime.fromisoformat(record['fetched']).astimezone(ZoneInfo('Asia/Shanghai'))
                if stamp.date().isoformat() != path.stem or stamp.hour < 15:
                    raise ValueError(f'流入流出快照未在当日收盘后采集 {symbol} {path.stem}')
                closes[symbol][path.stem] = record
    for symbol, day, record in iter_verified_archives():
        if start <= day <= end:
            closes[symbol].setdefault(day, record)
    members, labels = roster(archive_end), industries()
    sessions = {r[0] for r in db.execute("SELECT day FROM calendar_day WHERE calendar_code='SSE' "
                                          "AND session IN ('full','half') AND day BETWEEN ? AND ?", (start,end))}
    label_days = sorted(labels)
    daily_labels = {day: labels[label_days[i-1]] if (i:=bisect_right(label_days,day)) else {} for day in sessions}
    target = {s for s,(first,last) in members.items() if first<=end and (not last or last>start)}
    if target - histories.keys() or not sessions:
        raise ValueError('缺少证券快照或研究日历')
    ensure_stock_table(db)
    # Replay exactly this period atomically, including any corrected membership.
    db.execute('DELETE FROM stock_money_flow_daily WHERE trade_date BETWEEN ? AND ?', (start,end))
    from .sina_incremental import available
    if available(db, 'sina_flow_quality'):
        db.execute('DELETE FROM sina_flow_quality WHERE trade_date BETWEEN ? AND ?', (start,end))
    for symbol in sorted(target):
        first, last = members[symbol]
        records = histories[symbol]
        if isinstance(records, dict):
            records = [records]
        close_records = closes.get(symbol, {})
        dated = ((row,sid) for record in records
                 for sid in [snapshot(db, Snapshot(**record))] for row in json.loads(read_record(record)))
        output = []
        for row,source in dated:
            day = row['opendate']
            if day not in sessions or day < first or (last and day >= last):
                continue
            totals = [cents(row[f'r{i}']) for i in range(4)]
            nets = [cents(row[f'r{i}_net']) for i in range(4)]
            net = cents(row['netamount'])
            if min(totals)<0 or any(abs(n)>t+1 for n,t in zip(nets,totals)) or abs(net-sum(nets))>4:
                raise ValueError(f'分档与净额无法核对 {symbol} {day}')
            label = daily_labels[day].get(symbol,'未分类')
            close_record = close_records.get(day)
            close_source = None
            detail = [None]*8
            if close_record:
                close_source = snapshot(db, Snapshot(**close_record))
                detail = close_amounts(json.loads(read_record(close_record)), row)
            # Old manifests do not establish independent prices or returns.
            output.append((symbol, day, VENUES[symbol[:2]], board_for(symbol), label, source,
                           close_source, net, *nets, *totals, *detail, None))
        fields = ['symbol','trade_date','scope_id','board','industry','snapshot_id','close_snapshot_id',*METRICS,'return_pct']
        db.executemany('INSERT INTO stock_money_flow_daily ('+','.join(fields)+') VALUES ('
                       + ','.join('?' for _ in fields) + ')',output)
    db.execute('CREATE INDEX IF NOT EXISTS stock_flow_date ON stock_money_flow_daily(trade_date)')
    backfill_exact_sides(db, start, end)
    apply_rank_archives(db, start, end)
    aggregate(db, start, end)
    verify_coverage(db,start,end,len(sessions))


def verify_coverage(db, start, end, sessions):
    verified = db.execute("""WITH counts AS (
        SELECT scope_id,trade_date,sum(value) traded FROM market_daily
        WHERE trade_date BETWEEN ? AND ? AND scope_id IN ('SSE_A','SZSE_A','BSE_TOTAL')
        AND metric IN ('up_count','down_count','flat_count','unclassified_count')
        GROUP BY scope_id,trade_date HAVING count(value)=4)
        SELECT count(*) FROM counts JOIN market_money_flow_daily m USING(scope_id,trade_date)
        WHERE dimension='market' AND traded=traded_count""",(start,end)).fetchone()[0]
    if verified != sessions*3:
        raise ValueError(f'逐所成交股票数未全部核对，已核对 {verified}/{sessions*3} 个市场日')


def backfill_exact_sides(db, start, end):
    """Recover only uniquely determined sides from the dated Sina history, in cents."""
    # amount = buy + sell + neutral and net = buy - sell. Equality rules out
    # both the opposite side and neutral. This includes a zero-turnover bucket.
    assignments, missing = [], []
    for bucket in BUCKETS:
        net = bucket + '_net_minor'
        exact = f'{bucket}_amount_minor = abs({net})'
        for side, value in [('in', f'max({net},0)'), ('out', f'max(-{net},0)')]:
            field = f'{bucket}_{side}_minor'
            unknown = f'({field} IS NULL AND {exact})'
            assignments.append(f'{field} = CASE WHEN {unknown} THEN {value} ELSE {field} END')
            missing.append(unknown)
    db.execute('UPDATE stock_money_flow_daily SET ' + ','.join(assignments)
               + ' WHERE trade_date BETWEEN ? AND ? AND close_snapshot_id IS NULL AND ('
               + ' OR '.join(missing) + ')', (start, end))


def ensure_rank_columns(db):
    fields = {r[1] for r in db.execute('PRAGMA table_info(stock_money_flow_daily)')}
    for name, kind in [('rank_snapshot_id','INTEGER REFERENCES source_snapshot'),
                       ('rank_in_minor','INTEGER'),('rank_out_minor','INTEGER')]:
        if name not in fields:
            db.execute(f'ALTER TABLE stock_money_flow_daily ADD COLUMN {name} {kind}')


def ranked_sides(amounts, totals, nets, known):
    """Use gross and bucket constraints to keep exactly determined integer-cent values."""
    remainder = amounts['gross_in_minor']
    pairs = []
    for b,t,n,pair in zip(BUCKETS,totals,nets,known):
        buy,sell = amounts.get(b+'_in_minor'),amounts.get(b+'_out_minor')
        if buy is None:
            buy,sell = pair
        if buy is not None and (sell is None or min(buy,sell)<0 or buy-sell!=n or buy+sell>t
                                or pair[0] not in (None,buy) or pair[1] not in (None,sell)):
            raise ValueError('历史排行与已有分档金额不符')
        pairs.append((buy,sell))
        remainder -= max(n,0) if buy is None else buy
    # In each unknown bucket the smaller side can range from zero to this cap.
    caps = [(t-abs(n))//2 if buy is None else 0 for t,n,(buy,_) in zip(totals,nets,pairs)]
    capacity = sum(caps)
    if (remainder < 0 or remainder > capacity or min(caps)<0
            or amounts['gross_in_minor']-amounts['gross_out_minor']!=sum(nets)):
        raise ValueError('历史排行全单与逐档金额无法勾稽')
    for i,(n,cap) in enumerate(zip(nets,caps)):
        lower,upper = max(0,remainder-(capacity-cap)),min(cap,remainder)
        if pairs[i][0] is None and lower==upper:
            pairs[i] = (max(n,0)+lower,max(-n,0)+lower)
    return pairs


def apply_rank_archives(db, start, end):
    from .sina_rank_archive import iter_verified_ranks

    fields = TOTAL_COLUMNS + NET_COLUMNS[1:] + CLOSE_COLUMNS
    for symbol,day,record,amounts in iter_verified_ranks():
        if not start <= day <= end:
            continue
        row = db.execute('SELECT '+','.join(fields)+' FROM stock_money_flow_daily WHERE symbol=? AND trade_date=?',
                         (symbol,day)).fetchone()
        if row is None:
            continue
        pairs = ranked_sides(amounts,row[:4],row[4:8],list(zip(row[8:12],row[12:16])))
        buys,sells = zip(*pairs)
        source = snapshot(db,Snapshot(**record))
        columns = CLOSE_COLUMNS + ['rank_snapshot_id','rank_in_minor','rank_out_minor']
        db.execute('UPDATE stock_money_flow_daily SET '+','.join(c+'=?' for c in columns)
                   +' WHERE symbol=? AND trade_date=?',
                   (*buys,*sells,source,amounts['gross_in_minor'],amounts['gross_out_minor'],symbol,day))


def gross_sql(side, direct=None):
    buckets = '+'.join(f'{b}_{side}_minor' for b in BUCKETS)
    return f'coalesce({direct}_{side}_minor,{buckets})' if direct else buckets


def aggregate(db, start, end, *, observed_only=False):
    is_traded = '(' + '+'.join(TOTAL_COLUMNS) + ')>0'
    def total(metric):
        if observed_only:
            metric = f'CASE WHEN {is_traded} THEN {metric} ELSE 0 END'
        return f'CASE WHEN count({metric})=count(*) THEN sum({metric}) END'

    sums = [f'sum({c})' for c in NET_COLUMNS+TOTAL_COLUMNS]
    sums += [total(c) for c in CLOSE_COLUMNS]
    db.execute('CREATE TABLE IF NOT EXISTS market_money_flow_daily (trade_date TEXT,dimension TEXT,scope_id TEXT,'
               'stock_count INTEGER,traded_count INTEGER,' + ','.join(c+' INTEGER' for c in METRICS)
               + ',PRIMARY KEY(trade_date,dimension,scope_id)) WITHOUT ROWID')
    fields = {r[1] for r in db.execute('PRAGMA table_info(market_money_flow_daily)')}
    for side in ('in','out'):
        if f'gross_{side}_minor' not in fields:
            db.execute(f'ALTER TABLE market_money_flow_daily ADD COLUMN gross_{side}_minor INTEGER')
        gross = gross_sql(side,None if observed_only else 'rank')
        sums.append(total(gross))
    db.execute('DELETE FROM market_money_flow_daily WHERE trade_date BETWEEN ? AND ?',(start,end))
    active = f'sum({is_traded})'
    for dimension, key in [('board','board'), ('market','scope_id'), ('industry','industry'), ('national',"'ALL_A'")]:
        db.execute(f"INSERT INTO market_money_flow_daily SELECT trade_date,?,{key},count(*),{active},"
                   + ','.join(sums) + ' FROM stock_money_flow_daily WHERE trade_date BETWEEN ? AND ? '
                   + 'GROUP BY 1,3', (dimension,start,end))


def financing(db, start, end, refresh=False):
    db.execute("""CREATE TABLE IF NOT EXISTS margin_flow_daily (scope_id TEXT,trade_date TEXT,
        buy_minor INTEGER NOT NULL,repay_minor INTEGER NOT NULL,net_minor INTEGER NOT NULL,
        snapshot_id INTEGER NOT NULL REFERENCES source_snapshot,PRIMARY KEY(scope_id,trade_date),
        CHECK(buy_minor-repay_minor=net_minor)) WITHOUT ROWID""")
    for code, venue in [('007','SSE'),('001','SZSE'),('002','BSE')]:
        params = dict(reportName='RPTA_WEB_RZRQ_LSSH',columns='DIM_DATE,SCDM,RZMRE,RZCHE,RZJME',
                      filter=f"""(SCDM="{code}")(DIM_DATE>='{start}')(DIM_DATE<='{end}')""",
                      pageSize=500,sortColumns='DIM_DATE',sortTypes=-1)
        page = 1
        while True:
            body, record = get('Eastmoney-margin','https://datacenter-web.eastmoney.com/api/data/v1/get',
                               dict(params,pageNumber=page),'https://data.eastmoney.com/rzrq/',refresh)
            data = json.loads(body,parse_float=Decimal)['result']
            sid = snapshot(db,record)
            for row in data['data']:
                day = row['DIM_DATE'][:10]
                if row['SCDM'] != code or not start<=day<=end:
                    raise ValueError('两融市场或日期不符')
                amounts = [cents(row[k]) for k in ('RZMRE','RZCHE','RZJME')]
                db.execute('INSERT OR REPLACE INTO margin_flow_daily VALUES (?,?,?,?,?,?)', (venue,day,*amounts,sid))
            if page >= data['pages']:
                break
            page += 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start')
    parser.add_argument('--end',required=True,help='已归档的收盘日期')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--capture',action='store_true',help='收盘后采集历史及当日单边快照')
    mode.add_argument('--audit-close',action='store_true',help='离线对照已发布资金、独立行情及当日单边原件')
    parser.add_argument('--recheck',action='store_true',help='重新核验重叠交易日')
    args = parser.parse_args()
    if args.audit_close:
        from .flow_quality import audit_published
        if not args.start or args.recheck:
            parser.error('--audit-close 需要明确的 --start，且不接受 --recheck')
        for day, result in audit_published(ROOT/'data/market.sqlite', RAW, args.start, args.end):
            print(day, result, flush=True)
        return
    args.start = args.start or '2025-01-01'
    with closing(connect_db(ROOT/'data/market.sqlite')) as db, db:
        if args.capture:
            refresh(db,args.start,args.end,force=args.recheck)
        else:
            from .sina_incremental import initialize, sessions
            days = sessions(db,args.start,args.end)
            if not days:
                raise ValueError('指定区间没有已知交易日')
            initialize(db)
            increment = {d:(done,retry) for d,done,retry in db.execute('SELECT trade_date,completed,retry_for FROM sina_flow_session')}
            archives = sorted(p.stem for p in (RAW/'Sina-moneyflow').glob('????-??-??.json'))
            labels = industries() if any(day in increment for day in days) else None
            # Legacy manifests were per capture period, not necessarily daily.
            from itertools import groupby
            archive = lambda d: next((x for x in archives if x>=d), None)
            for (inc, version), group in groupby(days, key=lambda d:(d in increment, None if d in increment else archive(d))):
                dates = list(group)
                if inc:
                    for day in dates:
                        if increment[day][1] is not None:
                            raise ValueError(f'{day} 尚有修订待核验，保留上次已入库版本')
                        with db:
                            landed, expected = ingest_incremental_day(db,day,labels)
                        print(f'{day} 资金证据已重放；单边 {landed}/{expected}', flush=True)
                elif version:
                    with db:
                        ingest(db,dates[0],dates[-1],archive_end=version)
                else:
                    raise ValueError(f'{dates[0]} 缺少旧版资金清单')
        if args.capture:
            financing(db,args.start,args.end,True)


if __name__ == '__main__':
    main()

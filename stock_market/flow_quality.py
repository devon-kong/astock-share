"""Compare date-bearing Sina flow with independent closing quotes; never adjust amounts."""
from collections import Counter
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal
from urllib.parse import parse_qs, urlparse
import json
import sqlite3

from .daily_breadth import read_record, tencent_quotes
from .pipeline import snapshot
from .sina_incremental import HISTORY, SIDES, dated_row, same_day_side, universe_evidence
from .sources import Snapshot


def check_identity(rec, provider, symbol):
    if rec.provider != provider or parse_qs(urlparse(rec.url).query).get('daima') != [symbol]:
        raise ValueError(f'{symbol} 来源标识不符')


def audit_day(db, raw, day, evidence=None):
    """Existing published rows only. Caller owns the transaction (also on replay)."""
    from .money_flow import CLOSE_COLUMNS, NET_COLUMNS, TOTAL_COLUMNS, VENUES, cents, close_amounts, history_amounts

    expected, quotes, refs = evidence or universe_evidence(db, raw, day)
    active = {s for s, (traded, _) in expected.items() if traded}
    if not active:
        raise ValueError(f'{day} 没有可对账的成交股票')
    valuation = Snapshot(**refs['valuations'])
    tx_refs = refs.get('tencent', [])
    tx = tencent_quotes(tx_refs, day) if tx_refs else {}
    if tx and (tx.keys() != quotes.keys() or {c for c, q in tx.items() if q[2]} !=
               {s[2:]+'.'+s[:2].upper() for s in active}):
        raise ValueError(f'{day} 腾讯盘后报价与独立成交集合不符')
    # The pack used for a day is admissible only when every source used was
    # available. Consumers with an as-of cutoff must not pull later revisions.
    sources = [refs[key]['fetched'] for key in ('valuations','ipos','suspensions') if key in refs]
    sources.extend(r['fetched'] for r in tx_refs)
    db.execute('''CREATE TABLE IF NOT EXISTS sina_flow_quality (
        trade_date TEXT, scope_id TEXT, traded_count INTEGER NOT NULL,
        price_differences INTEGER NOT NULL, tencent_compared INTEGER NOT NULL,
        tencent_differences INTEGER NOT NULL, same_day_sides INTEGER NOT NULL,
        side_amount_differences INTEGER NOT NULL, valuation_snapshot_id INTEGER NOT NULL REFERENCES source_snapshot,
        source_through TEXT NOT NULL, PRIMARY KEY(trade_date,scope_id)) WITHOUT ROWID''')
    def sid_fields(alias):
        return ','.join(f'{alias}.{field}' for field in ('provider','source_url','raw_path','sha256','fetched_at'))

    history_metrics = NET_COLUMNS+TOTAL_COLUMNS
    metrics = history_metrics+CLOSE_COLUMNS
    history_width = len(history_metrics)
    total_start = len(NET_COLUMNS)
    counters = {scope: Counter() for scope in ['ALL_A', *VENUES.values()]}
    seen = set()
    updates = []
    for symbol, scope, hp, hu, hr, hh, ht, sp, su, sr, sh, st, *data in db.execute(f'''
        SELECT d.symbol,d.scope_id,{sid_fields('h')},{sid_fields('s')},{','.join('d.'+c for c in metrics)}
        FROM stock_money_flow_daily d JOIN source_snapshot h ON d.snapshot_id=h.snapshot_id
        LEFT JOIN source_snapshot s ON d.close_snapshot_id=s.snapshot_id WHERE d.trade_date=?''', (day,)):
        if not any(data[total_start:history_width]):
            if symbol in active or symbol not in expected:
                raise ValueError(f'{day} {symbol} 不属于已核对的停牌范围')
            updates.append((None, day, symbol))
            continue
        if symbol not in active or scope != VENUES[symbol[:2]]:
            raise ValueError(f'{day} {symbol} 资金与独立市场名单不符')
        seen.add(symbol)
        history, sides = Snapshot(hp, hu, hr, hh, ht), Snapshot(sp, su, sr, sh, st) if sp else None
        check_identity(history, HISTORY, symbol)
        row = dated_row(history, day)
        net, nets, totals = history_amounts(row)
        if data[:history_width] != [net, *nets, *totals]:
            raise ValueError(f'{day} {symbol} 已发布资金与新浪原表不符')
        code = symbol[2:]+'.'+symbol[:2].upper()
        close = quotes[code]['CLOSE_PRICE']
        trade = Decimal(row['trade'])
        if not trade.is_finite() or trade <= 0:
            raise ValueError(f'{day} {symbol} 新浪资金原表报价无效')
        rate = expected[symbol][1]
        updates.append((None if rate is None else float(rate), day, symbol))
        detail = mismatch = False
        sources.append(history.fetched)
        if sides and same_day_side(sides.fetched, day):
            check_identity(sides, SIDES, symbol)
            raw_sides = json.loads(read_record(vars(sides)))
            side_amounts = close_amounts(raw_sides, row)
            if data[history_width:] != side_amounts:
                raise ValueError(f'{day} {symbol} 已发布单边与新浪原表不符')
            detail = True
            # Measure, don't assume, that the provider's bucket total is
            # the sum of its classified buy and sell sides (2-cent tolerance).
            mismatch = any(abs(a+b-cents(raw_sides[f'r{i}'])) > 2 for i, (a,b) in
                           enumerate(zip(side_amounts[:4], side_amounts[4:])))
            sources.append(sides.fetched)
        for key in (scope,'ALL_A'):
            counters[key].update(traded_count=1, price_differences=int(trade != close),
                                 tencent_compared=int(code in tx), tencent_differences=int(code in tx and tx[code][0] != close),
                                 same_day_sides=int(detail), side_amount_differences=int(mismatch))
    if seen != active:
        raise ValueError(f'{day} 缺少 {len(active-seen)} 只独立成交股票的资金原表')
    fields = ('traded_count','price_differences','tencent_compared','tencent_differences','same_day_sides','side_amount_differences')
    through = max(datetime.fromisoformat(t) for t in sources).isoformat()
    quote_id = snapshot(db, valuation)
    db.executemany('UPDATE stock_money_flow_daily SET return_pct=? WHERE trade_date=? AND symbol=? AND return_pct IS NOT ?',
                   ((*update,update[0]) for update in updates))
    db.executemany('INSERT OR REPLACE INTO sina_flow_quality VALUES(?,?,?,?,?,?,?,?,?,?)',
                   ((day,key,*(cnt[field] for field in fields),quote_id,through) for key,cnt in counters.items()))
    national = counters['ALL_A']
    return {**national,
            'price_compared': national['traded_count'],
            'tencent_differences': national['tencent_differences'] if national['tencent_compared'] else None,
            'side_amount_differences': national['side_amount_differences'] if national['same_day_sides'] else None}


def audit_published(database, raw, start, end):
    """Offline backfill: require an existing database and commit the range atomically."""
    from .sina_incremental import sessions

    if date.fromisoformat(start).isoformat() != start or date.fromisoformat(end).isoformat() != end or start > end:
        raise ValueError('审计需要明确的 YYYY-MM-DD 起止日期')
    with closing(sqlite3.connect(database.resolve().as_uri()+'?mode=rw', uri=True)) as db, db:
        db.execute('PRAGMA foreign_keys = ON')
        db.execute('BEGIN IMMEDIATE')
        days = sessions(db,start,end)
        if not days:
            raise ValueError('指定区间没有已知交易日')
        return [(day,audit_day(db,raw,day)) for day in days]

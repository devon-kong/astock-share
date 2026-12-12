"""Stock-row replay workloads for the isolated layout benchmark only.

Neither function is a market writer entry point. Run on disposable copies or
in-memory fixtures; the live writer stays in stock_market.money_flow.
"""
from stock_market.money_flow import METRICS, TOTAL_COLUMNS

FLOW = 'stock_money_flow_daily'
STOCK_FIELDS = ['symbol','trade_date','scope_id','board','industry','snapshot_id','close_snapshot_id',*METRICS,'return_pct']
RANK_FIELDS = ['rank_snapshot_id','rank_in_minor','rank_out_minor']
STOCK_INSERT = f'INSERT INTO {FLOW} ('+','.join(STOCK_FIELDS)+') VALUES ('+','.join('?' for _ in STOCK_FIELDS)+')'
DELETE_STOCK = f'DELETE FROM {FLOW} WHERE symbol=? AND trade_date=?'


def replay_baseline(db, day, halted, output):
    """Mirror the stock-row write block in f18a9c8, not the full sync."""
    zero = '+'.join(TOTAL_COLUMNS)+'=0'
    preserve = {s for s, in db.execute(f'SELECT symbol FROM {FLOW} WHERE trade_date=? AND '+zero,(day,))} & halted
    old_symbols = {s for s, in db.execute(f'SELECT symbol FROM {FLOW} WHERE trade_date=?',(day,))}
    db.executemany(DELETE_STOCK, ((s,day) for s in old_symbols-preserve))
    db.executemany(STOCK_INSERT, output)


def replay_skip_unchanged(db, day, halted, output):
    """Rejected production candidate retained to reproduce timings."""
    old_symbols = {s for s, in db.execute(f'SELECT symbol FROM {FLOW} WHERE trade_date=?',(day,))}
    if not old_symbols:
        db.executemany(STOCK_INSERT, output)
        return
    # Preserve old genuine zero observations on independently verified halts.
    zero = '+'.join(TOTAL_COLUMNS)+'=0'
    preserve = ({s for s, in db.execute(f'SELECT symbol FROM {FLOW} WHERE trade_date=? AND '+zero,(day,))}
                & halted) if halted else set()
    old_symbols -= preserve
    # A customized archive can observe DELETE/INSERT via triggers or incoming
    # foreign keys. Conservatively keep the old write behavior in that case.
    observers = ("SELECT 1 FROM {schema} WHERE name != 'stock_money_flow_daily' "
                 "AND type IN ('table','trigger') AND instr(lower(sql),'stock_money_flow_daily') LIMIT 1")
    if any(db.execute(observers.format(schema=schema)).fetchone() for schema in ('sqlite_schema','sqlite_temp_schema')):
        db.executemany(DELETE_STOCK, ((s,day) for s in old_symbols))
        db.executemany(STOCK_INSERT, output)
        return
    # Match declared affinities without rewriting identical rows. Changed and
    # stale rows are still removed before any replacements are inserted.
    tests = [f'{field} IS ?' for field in STOCK_FIELDS[2:]] + [f'{field} IS NULL' for field in RANK_FIELDS]
    changed = []
    equal = f'SELECT 1 FROM {FLOW} WHERE symbol=? AND trade_date=? AND ' + ' AND '.join(tests)
    for row in output:
        symbol = row[0]
        if symbol in old_symbols and db.execute(equal, row).fetchone():
            old_symbols.remove(symbol)
            continue
        changed.append(row)
    db.executemany(DELETE_STOCK, ((s,day) for s in sorted(old_symbols)))
    db.executemany(STOCK_INSERT, changed)

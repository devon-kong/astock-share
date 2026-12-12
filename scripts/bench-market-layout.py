"""Benchmark identical public SQLite snapshots and scratch stock transactions."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from datetime import date, timedelta
from math import ceil
from pathlib import Path
import sqlite3
import statistics
import sys
import tempfile
import time

FLOW = 'stock_money_flow_daily'
QUERIES = {
    'symbol_key_only': (f'SELECT trade_date FROM {FLOW} WHERE symbol=? AND trade_date BETWEEN ? AND ? ORDER BY trade_date',
                        ('sh600519', '2025-01-01', '2026-12-09')),
    'symbol_projection': (f'SELECT trade_date,net_minor,return_pct,industry FROM {FLOW} WHERE symbol=? AND trade_date BETWEEN ? AND ? ORDER BY trade_date',
                          ('sh600519', '2025-01-01', '2026-12-09')),
    'symbol_full': (f'SELECT * FROM {FLOW} WHERE symbol=? AND trade_date BETWEEN ? AND ? ORDER BY trade_date',
                    ('sh600519', '2025-01-01', '2026-12-09')),
    'rank': (f'SELECT symbol,net_minor FROM {FLOW} WHERE trade_date=? ORDER BY net_minor DESC,symbol LIMIT 100', ('2026-12-09',)),
    'industry': (f'SELECT trade_date,industry,count(*),sum(net_minor) FROM {FLOW} WHERE trade_date BETWEEN ? AND ? '
                 'GROUP BY trade_date,industry ORDER BY trade_date,industry', ('2026-10-01', '2026-12-09')),
}


def reader(path):
    return sqlite3.connect(path.resolve(strict=True).as_uri()+'?mode=ro', uri=True)


def stats(times):
    return f'{statistics.median(times):.3f}/{sorted(times)[ceil(len(times)*.95)-1]:.3f}'


def reads(paths, n):
    for name, (query, args) in QUERIES.items():
        print(name, flush=True)
        expected = None
        for cold in (True, False):
            times = [[] for _ in paths]
            for c in range(n):
                for i in range(len(paths)):
                    j = (i + c) % len(paths)
                    with closing(reader(paths[j])) as db:
                        if not cold:
                            db.execute(query,args).fetchall()
                        began = time.perf_counter_ns()
                        rows = db.execute(query,args).fetchall()
                        times[j].append((time.perf_counter_ns()-began)/1e6)
                        if expected is None:
                            expected = rows
                        assert rows == expected
                        if c == 0 and cold:
                            print(paths[j].stem, len(rows), db.execute('EXPLAIN QUERY PLAN '+query,args).fetchall())
            print('fresh connection' if cold else 'warm same connection',
                  ' '.join(f'{p.stem} {stats(t)}' for p,t in zip(paths,times)), flush=True)


def reserve_pages(db, insert, query, count):
    """Seed and remove synthetic dates on the disposable benchmark copy only."""
    dates = sorted(d for d, in db.execute(
        f'SELECT DISTINCT trade_date FROM {FLOW} ORDER BY trade_date DESC LIMIT ?', (count,)))
    assert len(dates) == count
    latest = date.fromisoformat(dates[-1])
    invented = [(latest + timedelta(days=120+i)).isoformat() for i in range(count)]
    for original, future in zip(dates, invented, strict=True):
        rows = db.execute(query, (original,)).fetchall()
        with db:
            db.executemany(insert, ((r[0], future, *r[2:]) for r in rows))
    with db:
        db.executemany(f'DELETE FROM {FLOW} WHERE trade_date=?', ((d,) for d in invented))


def writes(paths, workdir, days, trial_count, journal, keep_candidate_pages, reserve_days, skip_unchanged):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts.market_layout_replay import STOCK_FIELDS, replay_baseline, replay_skip_unchanged

    replay_writers = (replay_baseline, replay_skip_unchanged if skip_unchanged else replay_baseline)
    print('stock replay:', ' / '.join(writer.__name__ for writer in replay_writers), flush=True)
    side = '-journal' if journal == 'delete' else '-wal'
    select_full = f'SELECT * FROM {FLOW} WHERE trade_date=? ORDER BY symbol'
    select_stock = f'SELECT {",".join(STOCK_FIELDS)} FROM {FLOW} WHERE trade_date=? ORDER BY symbol'
    with closing(reader(paths[0])) as history:
        dates = sorted(r[0] for r in history.execute(f'SELECT DISTINCT trade_date FROM {FLOW} ORDER BY trade_date DESC LIMIT ?', (days,)))
        assert len(dates) == days and days > 1
        insert = f'INSERT INTO {FLOW} VALUES ('+','.join('?' for _ in history.execute(f'PRAGMA table_xinfo({FLOW})'))+')'
        query, args = QUERIES['symbol_full']
        args = (*args[:2], dates[0])
        expected = history.execute(query, args).fetchall()
        expected = [r for r in expected if r[1] < dates[0]]
        args = (*args[:2], expected[-1][1])

        def concurrent_read(p):
            with closing(reader(p)) as db:
                began = time.perf_counter_ns()
                for _ in range(10):
                    assert db.execute(query, args).fetchall() == expected
                return (time.perf_counter_ns() - began) / 1e7

        for trial in range(trial_count):
            for overlap in (False, True):
                with tempfile.TemporaryDirectory(prefix='flow-write-', dir=workdir) as tmp, ExitStack() as stack:
                    executor = stack.enter_context(ThreadPoolExecutor(1))
                    variants = []
                    for i, origin in enumerate(paths):
                        p = Path(tmp) / f'{i}.sqlite'
                        db = stack.enter_context(closing(sqlite3.connect(p)))
                        with closing(reader(origin)) as src:
                            src.backup(db)
                        db.execute('PRAGMA foreign_keys=ON')
                        db.execute(f'PRAGMA journal_mode={journal}')
                        if journal == 'wal':
                            db.execute('PRAGMA wal_autocheckpoint=0')
                        with db:
                            db.execute(f'DELETE FROM {FLOW} WHERE trade_date>=?', (dates[0],))
                        if i and not keep_candidate_pages:
                            db.execute('VACUUM')  # equal artificial starting date
                            if reserve_days:
                                reserve_pages(db, insert, select_full, reserve_days)
                        variants.append((p, db, p.stat().st_size, db.execute('PRAGMA freelist_count').fetchone()[0]))
                    results = [{} for _ in paths]

                    def transaction(j, kind, operation):
                        p, db, _, _ = variants[j]
                        times, reads, sizes = results[j].setdefault(kind, ([], [], []))
                        if journal == 'wal':
                            assert db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0] == 0
                        pending = executor.submit(concurrent_read, p) if overlap else None
                        start = time.perf_counter_ns()
                        with db:
                            operation(db)
                            extra = p.with_name(p.name + side)
                            sizes.append(extra.stat().st_size if journal != 'wal' and extra.exists() else 0)
                        times.append((time.perf_counter_ns() - start) / 1e6)
                        if journal == 'wal' and extra.exists():
                            sizes[-1] = extra.stat().st_size
                        if pending:
                            reads.append(pending.result())

                    for d, day in enumerate(dates):
                        rows = history.execute(select_full,(day,)).fetchall()
                        for j in ((trial+d+i) % len(paths) for i in range(len(paths))):
                            transaction(j, 'append', lambda db: db.executemany(insert, rows))
                            assert variants[j][1].execute(select_full,(day,)).fetchall() == rows
                    for origin, (p, db, start, free) in zip(paths, variants):
                        if journal == 'wal':
                            db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                        growth = p.stat().st_size - start
                        used = growth + (free-db.execute('PRAGMA freelist_count').fetchone()[0])*db.execute('PRAGMA page_size').fetchone()[0]
                        print(f'{origin.stem} start={start} end={start+growth} growth/day={growth/days:.0f} '
                              f'allocated excluding free pages/day={used/days:.0f}', flush=True)
                    for d, day in enumerate(dates[-min(days,21):]):
                        original = history.execute(select_stock,(day,)).fetchall()
                        # Synthetic changed values, preserving all original data/evidence in inputs.
                        revised = [(*r[:7], (r[7] or 0)+1 if i % 10 == 0 else r[7], *r[8:]) for i,r in enumerate(original)]
                        all_changed = [(*r[:7], (r[7] or 0)+1, *r[8:]) for r in original]
                        for j in ((trial+d+i) % len(paths) for i in range(len(paths))):
                            for kind,wanted in [('same',original),('mixed',revised),('changed',all_changed)]:
                                transaction(j, kind, lambda db: replay_writers[j](db, day, set(), wanted))
                                assert variants[j][1].execute(select_stock,(day,)).fetchall() == wanted
                    for origin, workload in zip(paths, results):
                        for kind, (times, reads, sizes) in workload.items():
                            print(f'{journal} trial={trial+1} {"overlap" if overlap else "serial"} {origin.stem} '
                                  f'{kind} writer={stats(times)} ms reader={stats(reads) if reads else "-"} ms '
                                  f'{side} mean={statistics.mean(sizes):.0f} B', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('db', type=Path, nargs=2, help='baseline then exact same content in compact candidate')
    parser.add_argument('--reps', type=int, default=21)
    parser.add_argument('--days', type=int, default=60)
    parser.add_argument('--trials', type=int, default=2)
    parser.add_argument('--journal', choices=['delete', 'wal'], default='delete')
    parser.add_argument('--scratch', type=Path)
    parser.add_argument('--writes-only', action='store_true')
    parser.add_argument('--keep-candidate-pages', action='store_true',
                        help='do not VACUUM the second scratch copy after truncation')
    parser.add_argument('--candidate-skip-unchanged', action='store_true',
                        help='test the rejected writer on the second scratch copy only; use identical layouts to isolate it')
    parser.add_argument('--candidate-reserve-days', type=int, default=0,
                        help='seed and delete this many synthetic future sessions in the compact scratch starting point')
    args = parser.parse_args()
    if args.candidate_reserve_days < 0 or (args.candidate_reserve_days and args.keep_candidate_pages):
        parser.error('reserve days must be non-negative and require VACUUM')
    if not args.writes_only:
        reads(args.db,args.reps)
    writes(args.db,args.scratch,args.days,args.trials,args.journal,args.keep_candidate_pages,
           args.candidate_reserve_days,args.candidate_skip_unchanged)

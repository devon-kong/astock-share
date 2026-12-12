from contextlib import closing
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

import pytest

from scripts.market_layout_replay import STOCK_FIELDS, STOCK_INSERT, replay_baseline, replay_skip_unchanged
from stock_market.money_flow import TOTAL_COLUMNS, ensure_stock_table

DAY = '2026-12-09'


def row(symbol, volume, day=DAY):
    values = dict.fromkeys(STOCK_FIELDS)
    values.update(dict.fromkeys(TOTAL_COLUMNS, volume))
    values.update(symbol=symbol,trade_date=day,scope_id='SSE_A',board='SSE_MAIN_A',industry='测试',snapshot_id=3)
    return tuple(values[c] for c in STOCK_FIELDS)


def test_replay_candidate_matches_baseline_and_skips_identical_stock_rows():
    with closing(sqlite3.connect(':memory:')) as baseline, closing(sqlite3.connect(':memory:')) as candidate:
        for db in (baseline, candidate):
            ensure_stock_table(db)
            db.executemany(STOCK_INSERT, [row('stale',1),row('halt',0),row('other',0),row('active',1)])
            db.execute("UPDATE stock_money_flow_daily SET rank_in_minor=5 WHERE symbol IN ('active','halt')")
        select = 'SELECT * FROM stock_money_flow_daily ORDER BY symbol,trade_date'
        halted = {'halt','without_old_row'}
        output = [row('active',1),row('new',2)]
        for rows, candidate_changes, baseline_changes in [
            (output,5,5), (output,0,4), ([row('active',3),row('new',2)],2,4),
            ([row('active',4),row('new',5)],4,4),
        ]:
            before = baseline.total_changes, candidate.total_changes
            replay_baseline(baseline, DAY, halted, rows)
            replay_skip_unchanged(candidate, DAY, halted, rows)
            assert (baseline.total_changes-before[0], candidate.total_changes-before[1]) == (baseline_changes,candidate_changes)
            assert baseline.execute(select).fetchall() == candidate.execute(select).fetchall()
        assert candidate.execute('SELECT symbol,rank_in_minor FROM stock_money_flow_daily ORDER BY symbol').fetchall() == [
            ('active',None),('halt',5),('new',None)]
        new_day = '2026-12-10'
        replay_baseline(baseline, new_day, set(), [row('new',8,new_day)])
        replay_skip_unchanged(candidate, new_day, set(), [row('new',8,new_day)])
        assert baseline.execute(select).fetchall() == candidate.execute(select).fetchall()


@pytest.mark.parametrize('temporary', ['', 'TEMP'])
def test_replay_candidate_preserves_delete_observers(temporary):
    with closing(sqlite3.connect(':memory:')) as db:
        ensure_stock_table(db)
        output = [row('active',3),row('new',2)]
        db.executemany(STOCK_INSERT, [*output,row('halt',0)])
        db.execute('CREATE TABLE deleted(symbol)')
        db.execute(f'CREATE {temporary} TRIGGER observe_delete AFTER DELETE ON stock_money_flow_daily '
                   'BEGIN INSERT INTO deleted VALUES (old.symbol); END')
        replay_skip_unchanged(db,DAY,{'halt'},output)
        assert db.execute('SELECT symbol FROM deleted ORDER BY symbol').fetchall() == [('active',),('new',)]


@pytest.mark.parametrize('opt_in', [False, True])
def test_benchmark_switch_only_changes_second_scratch_writer(tmp_path, opt_in):
    a, b = (tmp_path / f'{name}.sqlite' for name in ('baseline','candidate'))
    with closing(sqlite3.connect(a)) as db, db:
        db.execute('CREATE TABLE source_snapshot(snapshot_id INTEGER PRIMARY KEY)')
        db.execute('INSERT INTO source_snapshot VALUES (3)')
        ensure_stock_table(db)
        db.executemany(STOCK_INSERT, [row('sh600519', 1, day) for day in ('2026-12-07','2026-12-08',DAY)])
    before = a.read_bytes()
    b.write_bytes(before)
    script = Path(__file__).with_name('bench-market-layout.py')
    invocation = [sys.executable, str(script), str(a), str(b), '--days', '2', '--trials', '1',
                  '--writes-only', '--keep-candidate-pages', '--scratch', str(tmp_path)]
    if opt_in:
        invocation.append('--candidate-skip-unchanged')
    stdout = subprocess.run(invocation, capture_output=True, text=True, check=True).stdout
    writer = 'replay_skip_unchanged' if opt_in else 'replay_baseline'
    assert f'stock replay: replay_baseline / {writer}' in stdout
    for mode in ('serial','overlap'):
        baseline, candidate = (int(re.search(fr'{mode} {name} same .* -journal mean=(\d+) B', stdout)[1])
                               for name in ('baseline','candidate'))
        assert baseline > 0
        assert candidate == (0 if opt_in else baseline)
    assert a.read_bytes() == b.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ['baseline.sqlite','candidate.sqlite']

from contextlib import closing
import sqlite3

import pytest

from . import compact


def fixture(path):
    with closing(sqlite3.connect(path)) as db:
        db.executescript('''CREATE TABLE source_snapshot(snapshot_id INTEGER PRIMARY KEY);
            INSERT INTO source_snapshot VALUES(3);
            CREATE TABLE index_daily(id INTEGER PRIMARY KEY);
            CREATE TABLE stock_money_flow_daily(symbol TEXT NOT NULL, trade_date TEXT NOT NULL,
              source INTEGER REFERENCES source_snapshot, value INTEGER, pct REAL, raw BLOB,
              PRIMARY KEY(symbol, trade_date)) WITHOUT ROWID;
            CREATE INDEX stock_flow_date ON stock_money_flow_daily(trade_date);
            CREATE INDEX custom_idx ON stock_money_flow_daily(value) WHERE pct IS NOT NULL;
            CREATE VIEW connect_daily_analysis AS SELECT * FROM stock_money_flow_daily;
            CREATE TABLE market_daily(symbol TEXT, day TEXT, FOREIGN KEY(symbol,day)
              REFERENCES stock_money_flow_daily(symbol,trade_date) ON DELETE CASCADE);
            INSERT INTO stock_money_flow_daily VALUES('sh600519','2026-12-09',3,9007199254740993,0.0123456789012345,x'AB');
            INSERT INTO stock_money_flow_daily VALUES('sh600519','2026-12-08',3,NULL,NULL,NULL);
            INSERT INTO market_daily VALUES('sh600519','2026-12-09');
            CREATE TRIGGER custom_trig BEFORE INSERT ON stock_money_flow_daily
              WHEN NEW.source IS NULL BEGIN SELECT RAISE(ABORT, 'missing source'); END;
        ''')


def test_copy_retry_and_reader(tmp_path, monkeypatch):
    src, dst = (tmp_path / f'{n}.sqlite' for n in ('source','output'))
    fixture(src)
    before = src.read_bytes()
    def fail(db):
        db.execute('VACUUM')
        raise RuntimeError('injected after vacuum')
    with closing(sqlite3.connect(src)) as reader:
        reader.execute('BEGIN')
        query = 'SELECT *,typeof(value),typeof(pct),typeof(raw) FROM connect_daily_analysis ORDER BY trade_date'
        rows = reader.execute(query).fetchall()
        with monkeypatch.context() as m:
            m.setattr(compact, 'compact_snapshot', fail)
            with pytest.raises(RuntimeError, match='injected'):
                compact.build(src, dst)
        assert list(tmp_path.iterdir()) == [src]
        compact.build(src, dst)
        with pytest.raises(FileExistsError):
            compact.build(src, dst)
        with closing(sqlite3.connect(dst)) as output:
            assert compact.schema(output) == compact.schema(reader)
            assert output.execute(query).fetchall() == rows
            assert output.execute('SELECT * FROM market_daily').fetchall() == [('sh600519','2026-12-09')]
            with pytest.raises(sqlite3.IntegrityError, match='missing source'):
                output.execute("INSERT INTO stock_money_flow_daily(symbol,trade_date) VALUES('sz000001','2026-12-12')")
        assert reader.execute(query).fetchall() == rows
    assert before == src.read_bytes()


def test_wal_backup_rejects_later_commit(tmp_path, monkeypatch):
    src, dst = (tmp_path / f'{n}.sqlite' for n in ('source','output'))
    fixture(src)
    actual = compact.compact_snapshot
    with closing(sqlite3.connect(src)) as writer:
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute('INSERT INTO source_snapshot VALUES(7)')
        writer.commit()
        def concurrent_write(staged):
            assert staged.execute('SELECT * FROM source_snapshot').fetchall() == [(3,),(7,)]
            writer.execute('INSERT INTO source_snapshot VALUES(8)')
            writer.commit()
            actual(staged)
        with monkeypatch.context() as m:
            m.setattr(compact, 'compact_snapshot', concurrent_write)
            with pytest.raises(ValueError, match='源库有新写入'):
                compact.build(src, dst)
        assert not dst.exists()
        compact.build(src, dst)
        with closing(sqlite3.connect(dst)) as db:
            assert db.execute('PRAGMA journal_mode').fetchone() == ('wal',)
            assert db.execute('SELECT * FROM source_snapshot').fetchall() == [(3,),(7,),(8,)]


def test_existing_sidecar_and_unknown_table_fail_closed(tmp_path):
    src, dst = (tmp_path / f'{n}.sqlite' for n in ('source','output'))
    fixture(src)
    sidecar = dst.with_suffix('.sqlite-wal')
    sidecar.write_bytes(b'old database sidecar')
    with pytest.raises(FileExistsError):
        compact.build(src, dst)
    assert sidecar.read_bytes() == b'old database sidecar'
    with closing(sqlite3.connect(src)) as db:
        db.execute('CREATE TABLE private_data(x)')
    with pytest.raises(ValueError, match='unexpected archive schema'):
        compact.build(src, tmp_path / 'other.sqlite')


def test_implicit_rowid_change_is_not_published(tmp_path):
    src, dst = (tmp_path / f'{n}.sqlite' for n in ('source','output'))
    fixture(src)
    with closing(sqlite3.connect(src)) as db, db:
        db.execute('INSERT INTO market_daily(rowid,symbol,day) VALUES(50,?,?)', ('sh600519','2026-12-08'))
    with pytest.raises(ValueError, match='rowids'):
        compact.build(src, dst)
    assert not dst.exists()

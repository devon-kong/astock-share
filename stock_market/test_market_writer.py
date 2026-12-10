"""The production market writer must never leave legacy databases in rollback-journal mode."""
from contextlib import closing
import sqlite3

from .pipeline import connect_db


def legacy_database(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript('''CREATE TABLE source_snapshot(snapshot_id INTEGER PRIMARY KEY);
            INSERT INTO source_snapshot VALUES(1);
            CREATE TABLE writer_probe(value INTEGER);
            INSERT INTO writer_probe VALUES(1);''')


def test_writer_switches_legacy_database_to_wal_and_keeps_committed_snapshots(tmp_path):
    path = tmp_path / 'market.sqlite'
    legacy_database(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('PRAGMA journal_mode').fetchone()[0] == 'delete'

    db = connect_db(path)
    try:
        assert db.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'

        # An uncommitted writer must not hide the last committed version, and a
        # rollback must restore it. No reader-side busy retry is involved.
        db.execute('BEGIN IMMEDIATE')
        db.execute('UPDATE writer_probe SET value=2')
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1)) as reader:
            assert reader.execute('SELECT value FROM writer_probe').fetchone()[0] == 1
        db.commit()
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1)) as reader:
            assert reader.execute('SELECT value FROM writer_probe').fetchone()[0] == 2

        db.execute('BEGIN IMMEDIATE')
        db.execute('UPDATE writer_probe SET value=3')
        db.rollback()
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1)) as reader:
            assert reader.execute('SELECT value FROM writer_probe').fetchone()[0] == 2
    finally:
        db.close()
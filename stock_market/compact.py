"""Build a VACUUM-only copy of public market.sqlite at a new path."""
import argparse
from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
import tempfile


PUBLIC_TABLES = frozenset('source_snapshot calendar_day market_scope market_daily index_definition index_daily '
                          'connect_daily market_event event_market benchmark_close_daily stock_money_flow_daily '
                          'market_money_flow_daily margin_flow_daily event_calendar_revision event_calendar_check '
                          'event_calendar_meta event_calendar_entry vra_review_close vra_stock_flow '
                          'sina_flow_observation sina_flow_check sina_flow_session sina_flow_quality '
                          'free_flow_coverage free_pool_summary security_name_span sector_dict sector_daily_stats'.split())


def require_public_archive(db):
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*'")}
    if not {'source_snapshot', 'index_daily'} <= tables <= PUBLIC_TABLES:
        raise ValueError('unexpected archive schema; review before copying')


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def rowid_identity(db):
    # VACUUM can renumber implicit rowids; do not publish an archive that did.
    digests = {}
    for _, name, kind, _, wr, _ in db.execute('PRAGMA main.table_list'):
        if kind != 'table' or wr or name.startswith('sqlite_'):
            continue
        table = quote(name)
        columns = {r[1].casefold() for r in db.execute(f'PRAGMA main.table_xinfo({table})')}
        alias = next((a for a in ('_rowid_', 'rowid', 'oid') if a not in columns), None)
        if alias is None:
            raise ValueError(f'{name}: all rowid aliases are shadowed')
        digest = sha256()
        for record in db.execute(f'SELECT {alias},* FROM {table} ORDER BY {alias}'):
            digest.update(repr(record).encode('utf-8')+b'\n')
        digests[name] = digest.digest()
    return digests


def schema(db):
    return db.execute('SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name').fetchall()


def compact_snapshot(db):
    before, rowids = schema(db), rowid_identity(db)
    db.execute('VACUUM')
    if schema(db) != before or rowid_identity(db) != rowids:
        raise ValueError('VACUUM changed archive schema or rowids; output not published')
    if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
        raise ValueError('市场库完整性校验失败')
    if db.execute('PRAGMA foreign_key_check').fetchone() is not None:
        raise ValueError('市场库外键校验失败')


def require_new(path):
    for suffix in ('', '-wal', '-shm', '-journal'):
        item = path.with_name(path.name + suffix)
        if item.exists() or item.is_symlink():
            raise FileExistsError(item)


def build(source, destination):
    source = source.resolve(strict=True)
    destination = destination.absolute()
    destination = destination.parent.resolve(strict=True) / destination.name
    require_new(destination)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix='.market-compact-') as folder:
        staged = Path(folder) / 'market.sqlite'
        with closing(sqlite3.connect(source.as_uri()+'?mode=ro', uri=True, timeout=5)) as original:
            version = original.execute('PRAGMA data_version').fetchone()
            original.execute('BEGIN')
            require_public_archive(original)
            journal = original.execute('PRAGMA journal_mode').fetchone()[0]
            with closing(sqlite3.connect(staged)) as db:
                original.backup(db)
                original.rollback()
                db.execute('PRAGMA journal_mode=DELETE')
                compact_snapshot(db)
                if journal == 'wal':
                    db.execute('PRAGMA journal_mode=WAL')
            if original.execute('PRAGMA data_version').fetchone() != version:
                raise ValueError('备份期间源库有新写入；停写后重试')
        require_new(destination)
        os.link(staged, destination)  # atomic create-only; source is never replaced
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path, help='must be a new file in an existing directory')
    args = parser.parse_args()
    os.umask(0o077)
    print(build(args.source, args.destination))


if __name__ == '__main__':
    main()

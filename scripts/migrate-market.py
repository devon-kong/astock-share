"""One-time read-only snapshot. SOURCE is the old stock project, never a writable target."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile


FILES = ('calendar-unlocks.json', 'event-source-coverage.json', 'events-official.json', 'events.csv',
         'theme-liquor-members.csv', 'theme-member-candidates.csv', 'theme-member-index-totals.csv',
         'theme-member-verified.csv', 'raw', 'raw-objects.sqlite3', 'sina-flow-wayback', 'sina-rank-wayback', 'theme-channels')


# Fail closed on a different database, including an old project that added a private table.
PUBLIC_TABLES = frozenset('source_snapshot calendar_day market_scope market_daily index_definition index_daily '
                          'connect_daily market_event event_market benchmark_close_daily stock_money_flow_daily '
                          'market_money_flow_daily margin_flow_daily event_calendar_revision event_calendar_check '
                          'event_calendar_meta event_calendar_entry vra_review_close vra_stock_flow '
                          'sina_flow_observation sina_flow_check sina_flow_session sina_flow_quality'.split())


def inventory(src):
    result = {}
    for name in FILES:
        base = src / name
        if not base.exists() and not base.is_symlink():
            continue  # several artifacts are optional by vintage
        for p in [base, *(base.rglob('*') if base.is_dir() else [])]:
            if p.is_symlink():
                raise ValueError('unexpected symlink in market archive')
            st = p.stat()
            if p.is_file():
                result[p.relative_to(src)] = (st.st_size, st.st_mtime_ns, st.st_ino)
    return result


def sha(p):
    with p.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def stats(db):
    result = {}
    for (table,) in db.execute("select name from sqlite_schema where type='table' and name NOT GLOB 'sqlite_*'"):
        q = '"' + table.replace('"', '""') + '"'
        cols = {r[1] for r in db.execute(f'pragma table_info({q})')}
        day = next((c for c in ('trade_date','day','calendar_date','published_local_date') if c in cols), None)
        bounds = f', min({day}), max({day})' if day else ''
        result[table] = db.execute(f'select count(*){bounds} from {q}').fetchone()
    return result


def migrate(src, target):
    if src == target or src in target.parents or target in src.parents or target.exists() or target.is_symlink():
        raise ValueError('destination must be new and separate from source')
    target.parent.mkdir(exist_ok=True, parents=True)
    if (src / 'market.sqlite').is_symlink():
        raise ValueError('unexpected database symlink')
    def catalog_state():
        return tuple((p.stat().st_size, p.stat().st_mtime_ns) if p.exists() else None
                     for p in (src/'raw-objects.sqlite3', src/'raw-objects.sqlite3-wal'))
    catalog_before = catalog_state()
    before = inventory(src)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix='.market-stage-') as tmp:
        stage = Path(tmp) / 'market'
        data = stage / 'data'
        data.mkdir(parents=True)
        hashes = {}
        with closing(sqlite3.connect((src/'market.sqlite').as_uri()+'?mode=ro', uri=True)) as old, closing(sqlite3.connect(data/'market.sqlite')) as new:
            version = old.execute('pragma data_version').fetchone()
            old.execute('begin')
            tables = {r[0] for r in old.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*'")}
            if not {'source_snapshot', 'index_daily'} <= tables <= PUBLIC_TABLES:
                raise ValueError('unexpected archive schema; review before copying')
            original = stats(old)
            old.backup(new)
            if stats(new) != original or new.execute('pragma integrity_check').fetchall() != [('ok',)]:
                raise ValueError('SQLite verification failed')
            for rel in before:
                out = data / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                if rel.as_posix() == 'raw-objects.sqlite3':
                    # Never byte-copy an SQLite main file without its committed WAL.
                    with closing(sqlite3.connect((src/rel).as_uri()+'?mode=ro', uri=True)) as catalog, closing(sqlite3.connect(out)) as copy:
                        catalog.backup(copy)
                else:
                    shutil.copy2(src / rel, out)
                hashes[rel.as_posix()] = sha(out)
                if rel.as_posix() != 'raw-objects.sqlite3' and hashes[rel.as_posix()] != sha(src / rel):
                    raise ValueError('archive verification failed')
            old.rollback()
            if inventory(src) != before or catalog_state() != catalog_before or old.execute('pragma data_version').fetchone() != version:
                raise ValueError('source changed; retry when its writer is idle')
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from stock_market.objects import warm, verify_or_restore
        for out in warm(stage):
            hashes[out.relative_to(data).as_posix()] = sha(out)
        verify_or_restore(stage)
        # The destination connection is closed (including its WAL) before the
        # backup manifest fingerprints the replay database itself.
        hashes['market.sqlite'] = sha(data/'market.sqlite')
        (stage/'snapshot.json').write_text(json.dumps({'tables': original, 'sha256': hashes}), encoding='utf-8')
        if target.exists():
            raise FileExistsError(target)
        stage.rename(target)
    print(json.dumps({'files':len(before),'bytes':sum(v[0] for v in before.values()),'tables':len(original),'index_daily':original.get('index_daily')}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    migrate((args.source/'data').resolve(), Path(__file__).resolve().parents[1]/'.local/market')

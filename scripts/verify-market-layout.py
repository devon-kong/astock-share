"""Compare two public-market SQLite files without modifying either."""
import argparse
from contextlib import closing
from hashlib import sha256
from itertools import zip_longest
from pathlib import Path
import sqlite3
import struct

def quote(s):
    return '"' + s.replace('"', '""') + '"'


def encode(row):
    # Python compares 1 == 1.0 (and +/-0.0). Check storage classes and IEEE bits.
    return tuple((float, struct.pack('>d', c)) if type(c) is float else (type(c), c) for c in row)


def metadata(db, table):
    return db.execute(f'PRAGMA table_xinfo({quote(table)})').fetchall()


def row_query(db, name, kind, wr, info):
    n = quote(name)
    if kind == 'table' and not wr:
        columns = {r[1].casefold() for r in info}
        alias = next((name for name in ('_rowid_', 'rowid', 'oid') if name not in columns), None)
        if alias is None:
            raise ValueError(f'{name}: all rowid aliases are shadowed')
        return f'SELECT {alias},* FROM {n} ORDER BY {alias}'
    if kind == 'table':
        keys = sorted(quote(r[1]) for r in info if r[5])
    else:
        keys = [f'{i+1} COLLATE BINARY' for i in range(len(info))]
    return f'SELECT * FROM {n} ORDER BY ' + ','.join(keys)


def compare(a, b):
    def inventory(db):
        return {r[1]:(r[2],r[4],r[5]) for r in db.execute('PRAGMA main.table_list')
                if r[0]=='main' and r[1]!='sqlite_schema'}
    def definitions(db):
        return set(db.execute('SELECT type,name,tbl_name,sql FROM sqlite_schema'))
    assert inventory(a) == inventory(b), 'inventory differs'
    assert definitions(a) == definitions(b), 'DDL differs'
    for name, (kind, wr, _) in sorted(inventory(a).items()):
        x, y = metadata(a,name), metadata(b,name)
        assert x == y, name
        pragma = f'PRAGMA foreign_key_list({quote(name)})'
        assert a.execute(pragma).fetchall() == b.execute(pragma).fetchall(), name
        sql = row_query(a, name, kind, wr, x)
        digest = sha256()
        count = 0
        for count, (left, right) in enumerate(zip_longest(a.execute(sql), b.execute(sql)), 1):
            assert left is not None and right is not None and encode(left) == encode(right), (name, count)
            digest.update(repr(left).encode('utf-8')+b'\n')
        print(f'{name:32} {count:9} {digest.hexdigest()}', flush=True)
    for db in (a,b):
        assert db.execute('PRAGMA foreign_key_check').fetchone() is None
        assert db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
        if 'sina_flow_quality' in inventory(db):
            print(db.execute('SELECT trade_date,price_differences,same_day_sides FROM sina_flow_quality '
                             "WHERE scope_id='ALL_A' ORDER BY trade_date DESC LIMIT 3").fetchall(), flush=True)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('old', type=Path)
    p.add_argument('new', type=Path)
    args = p.parse_args()
    def reader(path):
        return closing(sqlite3.connect(path.resolve(strict=True).as_uri()+'?mode=ro', uri=True))
    with reader(args.old) as old, reader(args.new) as new:
        old.execute('BEGIN')
        new.execute('BEGIN')
        compare(old, new)

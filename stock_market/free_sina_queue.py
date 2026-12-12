"""Prepare the public Sina request queue from a point-in-time trading roster."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from .free_sina_capture import STANDARD_SYMBOL
from .free_sina_stage import BSE_MAPPING_URL, END, MAINLAND_CHANGES, START, parse_bse_mapping
from .objects import atomic_bytes, lookup

def bse_mapping(market):
    with closing(sqlite3.connect((market/'data/market.sqlite').resolve().as_uri()+'?mode=ro', uri=True)) as db:
        manifest = db.execute("""SELECT raw_path,sha256 FROM source_snapshot
            WHERE provider='BSE-breadth-reconciliation' ORDER BY fetched_at DESC,snapshot_id DESC LIMIT 1""").fetchone()
    path, digest = manifest
    body = lookup(market.resolve(), path)
    if sha256(body).hexdigest() != digest:
        raise ValueError('BSE reconciliation manifest failed SHA-256 check')
    ref, = (row for row in json.loads(body)['rosters'] if row['url'] == BSE_MAPPING_URL)
    body = lookup(market.resolve(), ref['path'])
    if sha256(body).hexdigest() != ref['digest']:
        raise ValueError('BSE code map failed SHA-256 check')
    return ref, body


def candidates(roster, bse):
    with closing(sqlite3.connect(roster.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        rows = db.execute('''SELECT symbol,min(trade_date),max(trade_date) FROM roster
            WHERE traded=1 AND trade_date BETWEEN ? AND ? GROUP BY symbol''', (START,END)).fetchall()
    if not rows:
        raise ValueError('trading roster is empty')
    equivalents = {}
    for old, new in [(old,new) for old,new,_ in MAINLAND_CHANGES] + [('bj'+old,'bj'+new) for new,old in bse.items()]:
        equivalents[old], equivalents[new] = new, old
    windows = {}
    for symbol, first, last in rows:
        if not STANDARD_SYMBOL.fullmatch(symbol):
            raise ValueError(f'invalid roster symbol {symbol}')
        for code in {symbol, equivalents.get(symbol, symbol)}:
            prior_first, prior_last = windows.get(code, (first,last))
            windows[code] = min(first,prior_first), max(last,prior_last)
    return [(symbol, first) for symbol,(first,last) in sorted(windows.items(),
            key=lambda item:(item[1][1],item[0]), reverse=True)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True, help='Sina staging directory')
    parser.add_argument('--market', type=Path, required=True, help='read-only market root')
    parser.add_argument('--roster', type=Path, required=True, help='read-only point-in-time trading roster')
    args = parser.parse_args()
    ref, original = bse_mapping(args.market)
    mapping = parse_bse_mapping(original)
    jobs = candidates(args.roster, mapping)
    atomic_bytes(args.root/'bse-aliases.html', original)
    atomic_bytes(args.root/'jobs.json', json.dumps(jobs,separators=(',',':')).encode())
    atomic_bytes(args.root/'bse-aliases.json', json.dumps({'source':ref,'current_to_old':mapping},
                                                        separators=(',',':')).encode())
    print(f'{len(jobs)} Sina request codes')


if __name__ == '__main__':
    main()

"""Stage and recheck immutable Sina historical money-flow originals by trade date."""
import argparse
from contextlib import closing
from decimal import Decimal
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import sqlite3
import time

from bs4 import BeautifulSoup

from .free_sina_capture import STANDARD_SYMBOL, read_page, page_url, receipt_path, rows_from
from .money_flow import NET_COLUMNS, TOTAL_COLUMNS, cents, history_amounts

START = '2015-01-01'
END = '2024-12-31'
MAINLAND_CHANGES = (
    ('sh601313', 'sh601360', '2018-02-28'),  # SSE 601313 announcement 2018-02-23
    ('sz000022', 'sz001872', '2018-12-26'),  # SZSE 001872 listing announcement 2018-12-24
    ('sz000043', 'sz001914', '2019-12-16'),  # SZSE securities code change notice 2019-12-12
    ('sz300114', 'sz302132', '2025-02-17'),  # SZSE securities code change notice 2025-02-14
)
BSE_CUTOVER = '2025-10-09'
BSE_MAPPING_URL = 'https://www.bse.cn/service/code_mapping.html'
DAILY_FIELDS = ('trade_date', 'symbol', 'raw_symbol', 'raw_sha256', 'return_pct', 'trade_minor',
                *NET_COLUMNS, *TOTAL_COLUMNS)
DAILY_DEFINITION = '''
    trade_date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    raw_symbol TEXT NOT NULL,
    raw_sha256 TEXT NOT NULL,
    return_pct REAL,
    trade_minor INTEGER NOT NULL,
    ''' + ',\n    '.join(name + ' INTEGER NOT NULL' for name in (*NET_COLUMNS, *TOTAL_COLUMNS))
SCHEMA = f'''
CREATE TABLE IF NOT EXISTS sina_raw (
    sha256 TEXT NOT NULL,
    raw_symbol TEXT NOT NULL,
    provider TEXT NOT NULL,
    url TEXT NOT NULL,
    path TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY(sha256,raw_symbol)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS sina_page (
    raw_symbol TEXT NOT NULL,
    page INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    url TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    newest TEXT,
    oldest TEXT,
    source_rows INTEGER NOT NULL,
    staged_rows INTEGER NOT NULL,
    rejected_rows INTEGER NOT NULL,
    PRIMARY KEY(raw_symbol,page),
    FOREIGN KEY(sha256,raw_symbol) REFERENCES sina_raw
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS sina_rejected (
    trade_date TEXT NOT NULL,
    raw_symbol TEXT NOT NULL,
    raw_sha256 TEXT NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY(trade_date,raw_symbol),
    FOREIGN KEY(raw_sha256,raw_symbol) REFERENCES sina_raw
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS sina_daily (
    {DAILY_DEFINITION},
    PRIMARY KEY(trade_date,symbol),
    FOREIGN KEY(raw_sha256,raw_symbol) REFERENCES sina_raw
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS sina_alternate (
    {DAILY_DEFINITION},
    PRIMARY KEY(trade_date,symbol,raw_symbol),
    FOREIGN KEY(raw_sha256,raw_symbol) REFERENCES sina_raw
) WITHOUT ROWID;
'''
DAILY_INSERT = f'INSERT INTO sina_daily VALUES ({",".join("?" for name in DAILY_FIELDS)})'
ALTERNATE_INSERT = f'INSERT INTO sina_alternate VALUES ({",".join("?" for name in DAILY_FIELDS)})'
DAILY_UPSERT = DAILY_INSERT + ''' ON CONFLICT(trade_date,symbol) DO UPDATE SET ''' + ','.join(
    f'{col}=excluded.{col}' for col in DAILY_FIELDS[2:]
) + ''' WHERE excluded.raw_symbol=excluded.symbol AND sina_daily.raw_symbol<>sina_daily.symbol'''


def aliases(mapping):
    changes = [*MAINLAND_CHANGES, *(('bj'+old, 'bj'+new, BSE_CUTOVER) for new, old in mapping.items())]
    return {symbol: (old, new, day) for old, new, day in changes for symbol in (old, new)}


def parse_bse_mapping(body):
    mapping = {}
    for row in BeautifulSoup(body, 'html.parser').select('tr'):
        cells = [cell.get_text(strip=True) for cell in row.select('td')]
        if len(cells) != 5 or len(cells[-1]) != 6 or not cells[-1].isdigit():
            continue
        old, new = cells[-2:]
        if not STANDARD_SYMBOL.fullmatch('bj'+old) or new in mapping:
            raise ValueError(f'invalid or duplicate BSE code: {old} → {new}')
        mapping[new] = old
    if not mapping or len(set(mapping.values())) != len(mapping):
        raise ValueError('BSE mapping is empty or reuses an old code')
    return mapping


def read_aliases(root):
    archive = json.loads((root/'bse-aliases.json').read_bytes())
    body = (root/'bse-aliases.html').read_bytes()
    if archive['source']['url'] != BSE_MAPPING_URL or sha256(body).hexdigest() != archive['source']['digest']:
        raise ValueError('BSE code map original failed provenance verification')
    observed = parse_bse_mapping(body)
    if observed != archive['current_to_old']:
        raise ValueError('BSE code map manifest differs from exchange original')
    return aliases(observed)


def canonical_symbol(symbol, day, rules):
    change = rules.get(symbol)
    if change is None:
        return symbol
    old, new, effective = change
    return old if day < effective else new


def stage_row(row, raw_symbol, digest, rules, calendar):
    day = row['opendate']
    if day not in calendar:
        raise ValueError('Sina row falls outside the independently known trade calendar')
    symbol = canonical_symbol(raw_symbol, day, rules)
    net, nets, totals = history_amounts(row)
    trade = cents(row['trade'])
    if trade < 0 or (trade == 0 and any(totals)):
        raise ValueError('invalid Sina trade close')
    if any(not -(2**63) <= value < 2**63 for value in (trade, net, *nets, *totals)):
        raise ValueError('Sina amounts exceed the SQLite integer range')
    pct = None
    if row.get('changeratio') not in (None, '', '-', '--'):
        ratio = Decimal(row['changeratio'])
        if not ratio.is_finite():
            raise ValueError('non-finite Sina return')
        pct = float(ratio * 100)
        if not isfinite(pct):
            raise ValueError('Sina return exceeds the SQLite floating-point range')
    return day, symbol, raw_symbol, digest, pct, trade, net, *nets, *totals


def unpack_page(root, symbol, page, rules, calendar, previous):
    record = json.loads(receipt_path(root, symbol, page).read_bytes())
    url = page_url(symbol, page)
    body = read_page(root, record, url)
    rows = rows_from(body, previous)
    digest = record['sha256']
    accepted, rejected = [], []
    for row in rows:
        day = row['opendate']
        if not START <= day <= END:
            continue
        try:
            accepted.append(stage_row(row, symbol, digest, rules, calendar))
        except (ValueError, KeyError, TypeError, ArithmeticError) as error:
            rejected.append((day, symbol, digest, str(error)))
    newest, oldest = (rows[0]['opendate'], rows[-1]['opendate']) if rows else (None, None)
    source = (digest, symbol, record['provider'], url, record['path'], record['fetched_at'])
    summary = symbol, page, digest, url, record['fetched_at'], newest, oldest, len(rows), len(accepted), len(rejected)
    return source, summary, accepted, rejected


def store_page(db, result, rules):
    source, summary, accepted, rejected = result
    db.execute('INSERT OR IGNORE INTO sina_raw VALUES (?,?,?,?,?,?)', source)
    db.execute('INSERT INTO sina_page VALUES (?,?,?,?,?,?,?,?,?,?)', summary)
    db.executemany('INSERT INTO sina_rejected VALUES (?,?,?,?)', rejected)
    db.executemany(DAILY_UPSERT, accepted)
    if summary[0] in rules:
        db.executemany(ALTERNATE_INSERT, accepted)


def setup(root):
    db = sqlite3.connect(root/'stage.sqlite', timeout=30)
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('PRAGMA synchronous=NORMAL')
    db.execute('PRAGMA foreign_keys=ON')
    db.executescript(SCHEMA)
    return db


def pending(root, db):
    cached = {(symbol,page): oldest for symbol,page,oldest in db.execute('SELECT raw_symbol,page,oldest FROM sina_page')}
    for directory in sorted((root/'receipts').glob('*')):
        symbol = directory.name
        previous = None
        pages = sorted(directory.glob('*.json'), key=lambda path: int(path.stem))
        for expected, path in enumerate(pages, 1):
            page = int(path.stem)
            if page != expected or (page > 1 and previous is None):
                raise ValueError(f'{symbol} page {page} has no valid preceding staged page')
            if (symbol, page) in cached:
                previous = cached[symbol, page]
                continue
            yield symbol, page, previous
            previous, = db.execute('SELECT oldest FROM sina_page WHERE raw_symbol=? AND page=?', (symbol,page)).fetchone()


def stage(root, db, rules, calendar):
    pages = 0
    try:
        for symbol, page, previous in pending(root, db):
            result = unpack_page(root, symbol, page, rules, calendar, previous)
            store_page(db, result, rules)
            pages += 1
            if pages % 16 == 0:
                db.commit()
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return pages


def stored_rows(db, table, keys, rows):
    """Follow the table's date-first primary key without scanning the full stage."""
    positions = {
        'sina_daily': (0, 1), 'sina_alternate': (0, 1, 2), 'sina_rejected': (0, 1),
    }[table]
    width = len(keys)
    fields = ','.join(keys)
    where = ' AND '.join(f'actual.{key}=wanted.{key}' for key in keys)
    placeholders = '(' + ','.join('?' for key in keys) + ')'
    for start in range(0, len(rows), 250):
        chunk = rows[start:start+250]
        values = ','.join(placeholders for row in chunk)
        args = tuple(row[position] for row in chunk for position in positions)
        assert len(args) == width * len(chunk)
        yield from db.execute(f'WITH wanted({fields}) AS (VALUES {values}) '
                              f'SELECT actual.* FROM wanted CROSS JOIN {table} actual WHERE {where}', args)


def verify(root, db, rules, calendar):
    """Independently read each claimed original and compare all staged columns."""
    counts = dict.fromkeys(('pages','source_rows','staged_rows','rejected_rows'), 0)
    unaliased = 0
    previous_symbol = previous = None
    next_page = 1
    db.execute('BEGIN')
    with db:
        for summary in db.execute('SELECT * FROM sina_page ORDER BY raw_symbol,page'):
            symbol, page = summary[:2]
            if symbol != previous_symbol:
                previous_symbol, previous, next_page = symbol, None, 1
            if page != next_page or (page > 1 and previous is None):
                raise ValueError(f'{symbol} page {page} has no valid preceding verified page')
            source, actual, accepted, rejected = unpack_page(root, symbol, page, rules, calendar, previous)
            previous = actual[6]
            next_page += 1
            if actual != summary or db.execute('SELECT * FROM sina_raw WHERE sha256=? AND raw_symbol=?',
                                              source[:2]).fetchone() != source:
                raise ValueError(f'{symbol} page {page}: receipt mismatch')
            if symbol in rules:
                table, keys = 'sina_alternate', ('trade_date','symbol','raw_symbol')
            else:
                table, keys = 'sina_daily', ('trade_date','symbol')
                unaliased += len(accepted)
            saved = stored_rows(db, table, keys, accepted)
            if sorted(accepted) != sorted(saved):
                raise ValueError(f'{symbol} page {page}: staged values differ from original')
            saved_rejected = stored_rows(db, 'sina_rejected', ('trade_date','raw_symbol'), rejected)
            if sorted(rejected) != sorted(saved_rejected):
                raise ValueError(f'{symbol} page {page}: rejected rows differ from original')
            counts['pages'] += 1
            for name,value in zip(('source_rows','staged_rows','rejected_rows'), summary[-3:]):
                counts[name] += value
        checks = {
            'alternate_rows': ('SELECT count(*) FROM sina_alternate', counts['staged_rows'] - unaliased),
            'rejected_rows': ('SELECT count(*) FROM sina_rejected', counts['rejected_rows']),
            'preferred_rows': ('''SELECT count(*) FROM sina_daily''', unaliased + db.execute('''
                SELECT count(*) FROM (SELECT trade_date,symbol FROM sina_alternate GROUP BY trade_date,symbol)'''
            ).fetchone()[0]),
        }
        for name, (query, expected) in checks.items():
            counts[name], = db.execute(query).fetchone()
            if counts[name] != expected:
                raise ValueError(f'{name}: staged cardinality differs from original')
        same_columns = ' AND '.join(f'd.{name} IS a.{name}' for name in DAILY_FIELDS)
        mismatch = db.execute(f'''SELECT a.trade_date,a.symbol FROM sina_alternate a
            LEFT JOIN sina_alternate preferred ON preferred.trade_date=a.trade_date
                AND preferred.symbol=a.symbol AND preferred.raw_symbol=a.symbol
            LEFT JOIN sina_daily d ON d.trade_date=a.trade_date AND d.symbol=a.symbol
                AND ({same_columns})
            WHERE (a.raw_symbol=a.symbol OR preferred.raw_symbol IS NULL) AND d.symbol IS NULL LIMIT 1''').fetchone()
        if mismatch:
            raise ValueError(f'{mismatch}: preferred alias differs from origin')
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--calendar-db', type=Path, required=True)
    parser.add_argument('--watch', action='store_true')
    parser.add_argument('--verify', action='store_true')
    options = parser.parse_args()
    if options.watch and options.verify:
        parser.error('choose staging or verification')
    with closing(sqlite3.connect(options.calendar_db.resolve().as_uri()+'?mode=ro', uri=True)) as source:
        days = {day for day, in source.execute("SELECT day FROM calendar_day WHERE calendar_code='SSE' "
              "AND session IN ('full','half') AND day BETWEEN ? AND ?", (START,END))}
    if not days:
        raise ValueError('trading calendar contains no target dates')
    rules = read_aliases(options.root)
    if options.verify:
        uri = (options.root/'stage.sqlite').resolve().as_uri()+'?mode=ro'
        with closing(sqlite3.connect(uri, uri=True, timeout=30)) as db:
            print(json.dumps(verify(options.root, db, rules, days)), flush=True)
        return
    with closing(setup(options.root)) as db:
        while True:
            if pages := stage(options.root, db, rules, days):
                count, = db.execute('SELECT count(*) FROM sina_page').fetchone()
                print(f'{pages} Sina originals staged, {count} total', flush=True)
            if not options.watch:
                return
            time.sleep(3)


if __name__ == '__main__':
    main()

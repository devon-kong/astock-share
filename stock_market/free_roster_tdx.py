"""Read and reconcile the public Tongdaxin unadjusted .day package."""

import argparse
from collections import defaultdict
from contextlib import closing
from hashlib import file_digest
from math import isfinite
from pathlib import Path
from typing import NamedTuple
import json
import re
import shutil
import sqlite3
import struct
import tempfile
from zipfile import ZipFile

from .free_roster import INSERT_EVIDENCE

PUBLISHED_ZIP_URL = "https://data.tdx.com.cn/vipdoc/hsjday.zip"
RECORD = struct.Struct("<IIIIIfII")
SYMBOLS = {
    "SSE_A": re.compile(r"sh6[0-9]{5}"),
    "SZSE_A": re.compile(r"sz(?:00|30)[0-9]{4}"),
    "BSE_TOTAL": re.compile(r"bj(?:4[0-9]{5}|8[0-8][0-9]{4}|920[0-9]{3})"),
}


class DailyQuote(NamedTuple):
    day: int
    raw_symbol: str
    opening: int
    high: int
    low: int
    close_minor: int
    amount_minor: int
    volume: int


def iter_quotes(archive, scope, start, end):
    """Use integer YYYYMMDD bounds. Prices and turnover are fen, volume is shares."""
    if start > end:
        raise ValueError("TDX date bounds reversed")
    pattern = SYMBOLS[scope]
    symbols = set()
    with ZipFile(archive) as package:
        for item in package.infolist():
            name = item.filename.replace("\\", "/").rsplit("/", 1)[-1]
            if not name.endswith(".day") or not pattern.fullmatch(name[:-4]):
                continue
            raw_code = name[:-4]
            if raw_code in symbols or item.file_size % RECORD.size:
                raise ValueError(f"Malformed or duplicate TDX instrument member: {item.filename}")
            symbols.add(raw_code)
            previous = 0
            for day, opening, high, low, close, amount, volume, _ in RECORD.iter_unpack(package.read(item)):
                if day <= previous:
                    raise ValueError(f"Unordered TDX market dates: {raw_code} {day}")
                previous = day
                if not start <= day <= end or not volume and not amount:
                    continue
                if min(opening, high, low, close) <= 0 or high < max(opening, close) or low > min(opening, close):
                    raise ValueError(f"Invalid TDX price bounds: {raw_code} {day}")
                if not volume or amount <= 0 or not isfinite(amount):
                    raise ValueError(f"Invalid TDX traded bar: {raw_code} {day}")
                yield DailyQuote(day, raw_code, opening, high, low, close, round(amount*100), volume)


def canonical(old_or_new, day, changes):
    old_new_effective = changes.get(old_or_new)
    if old_new_effective is None:
        return old_or_new
    old, new, effective = old_new_effective
    return old if day < effective else new


def prepare(stage, archive, start, end):
    changes = {}
    for old, new, effective in stage.execute("SELECT old_symbol,new_symbol,effective_day FROM code_change"):
        if old.startswith("sh"):
            change = (old, new, int(effective.replace("-", "")))
            changes[old] = changes[new] = change
    stage.execute("CREATE TEMP TABLE tdx_quotes (day INTEGER, symbol TEXT, close_minor INTEGER, amount_minor INTEGER,"
                  " PRIMARY KEY(day, symbol)) WITHOUT ROWID")
    stage.executemany("INSERT INTO tdx_quotes VALUES(?,?,?,?)",
                      ((q.day, canonical(q.raw_symbol, q.day, changes), q.close_minor, q.amount_minor)
                       for q in iter_quotes(archive, "SSE_A", start, end)))


def audit(stage, path, digest):
    stage.execute("""
        CREATE TABLE IF NOT EXISTS tdx_reconciliation (
            trade_date TEXT PRIMARY KEY, matched_count INTEGER NOT NULL, tdx_traded_count INTEGER NOT NULL,
            tdx_turnover_minor INTEGER NOT NULL, tdx_only TEXT NOT NULL, roster_only TEXT NOT NULL,
            close_conflicts TEXT NOT NULL
        ) WITHOUT ROWID
    """)
    sessions = stage.execute("""
        SELECT trade_date, listed_count, official_listed_count, turnover_minor, official_turnover_minor, unknown_count
        FROM coverage WHERE scope_id='SSE_A' ORDER BY trade_date
    """).fetchall()
    verified = 0
    for day, listed, official_listed, pit_amount, official_amount, unknown in sessions:
        tdx = {code: (close, amount) for code, close, amount in stage.execute(
            "SELECT symbol,close_minor,amount_minor FROM tdx_quotes WHERE day=?", (int(day.replace("-", "")),))}
        if not tdx:
            continue
        roster = dict(stage.execute("""
            SELECT symbol,close_minor FROM roster WHERE trade_date=? AND scope_id='SSE_A' AND traded=1
        """, (day,)))
        tdx_only = sorted(tdx.keys()-roster.keys())
        pit_only = sorted(roster.keys()-tdx.keys())
        common = roster.keys() & tdx.keys()
        conflicts = sorted(code for code in common if roster[code] != tdx[code][0])
        amount = sum(x[1] for x in tdx.values())
        stage.execute("INSERT INTO tdx_reconciliation VALUES(?,?,?,?,?,?,?)",
                      (day, len(common), len(tdx), amount, json.dumps(tdx_only), json.dumps(pit_only),
                       json.dumps(conflicts)))
        stage.execute(INSERT_EVIDENCE, (day, "SSE_A", "tdx_independent_market_bars", PUBLISHED_ZIP_URL, path, digest))
        reasons = []
        if tdx_only or pit_only:
            reasons.append("tdx_traded_symbol_set_differs")
        if conflicts:
            reasons.append("tdx_closing_prices_differ")
        if not roster or unknown:
            reasons.append("unknown_trade_state")
        if official_listed is None or listed != official_listed:
            reasons.append("listed_count_mismatch")
        if official_amount is None or abs(amount-official_amount)*200 > official_amount:
            reasons.append("tdx_official_turnover_diff_over_half_percent")
        if official_amount is None or abs(pit_amount-official_amount)*200 > official_amount:
            reasons.append("pit_official_turnover_diff_over_half_percent")
        exact = not reasons
        stage.execute("""
            UPDATE coverage SET verified=?,verification=?,reason=?
            WHERE trade_date=? AND scope_id='SSE_A'
        """, (int(exact), "tdx_independent_security_file" if exact else "tdx_unreconciled",
              "; ".join(reasons) or None, day))
        verified += exact
    return len(sessions), verified


def compare(baseline, archive, destination, root):
    with archive.open("rb") as source:
        digest = file_digest(source, "sha256").hexdigest()
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        stage = Path(directory)/"roster.sqlite"
        shutil.copyfile(baseline, stage)
        with closing(sqlite3.connect(stage)) as db, db:
            db.execute("PRAGMA journal_mode=OFF")
            db.execute("PRAGMA synchronous=OFF")
            low, high = db.execute("""
                SELECT min(trade_date),max(trade_date) FROM coverage WHERE scope_id='SSE_A'
            """).fetchone()
            prepare(db, archive, int(low.replace("-", "")), int(high.replace("-", "")))
            print("上海通达信逐股独立日线已读入", flush=True)
            checked, verified = audit(db, str(archive.relative_to(root)), digest)
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("TDX-enriched roster failed SQLite integrity check")
        stage.replace(destination)
    return checked, verified


def show(archive, scope, dates):
    requested = set(dates)
    grouped = defaultdict(dict)
    for bar in iter_quotes(archive, scope, min(dates), max(dates)):
        if bar.day in requested:
            grouped[bar.day][bar.raw_symbol] = bar._asdict()
    print(json.dumps(grouped, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    diff = commands.add_parser("compare")
    diff.add_argument("--baseline", type=Path, required=True)
    diff.add_argument("--archive", type=Path, required=True)
    diff.add_argument("--out", type=Path, required=True)
    quote = commands.add_parser("quotes")
    quote.add_argument("--archive", type=Path, required=True)
    quote.add_argument("--scope", choices=tuple(SYMBOLS), required=True)
    quote.add_argument("--days", nargs="+", type=int, required=True)
    args = parser.parse_args()
    if args.command == "quotes":
        show(args.archive, args.scope, args.days)
        return
    baseline, archive, destination = (path.resolve() for path in (args.baseline, args.archive, args.out))
    if baseline == destination:
        raise ValueError("TDX comparison requires a new roster version")
    checked, verified = compare(baseline, archive, destination, Path.cwd().resolve())
    print(f"{verified}/{checked} SSE daily traded rosters verified against TDX", flush=True)


if __name__ == "__main__":
    main()

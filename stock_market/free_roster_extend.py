"""Apply separately captured official originals to a new historical roster version."""

import argparse
from contextlib import closing
from datetime import date
from functools import partial
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile

from . import free_roster_bse as bse
from . import free_roster_checks as checks
from .free_roster import CODE_CHANGES, aggregate_roster, checked_capture


def jobs_for_files(db, archive, relative_root):
    book_dates = {}
    regex = re.compile(r"(\d{4}-\d{2}-\d{2})-([0-9a-f]{64})\.xlsx")
    for path in sorted((archive/"raw").glob("*.xlsx")):
        match = regex.fullmatch(path.name)
        if not match:
            raise ValueError(f"Unrecognized archive filename: {path.name}")
        day, digest = match.groups()
        date.fromisoformat(day)
        if day in book_dates:
            raise ValueError(f"More than one official original captured for {day}")
        book_dates[day] = ("SZSE-security-daily", checks.szse_request_url(day),
                           str(path.relative_to(relative_root)), digest)
    return [
        (day, book_dates[day], listed, turnover)
        for day, listed, turnover in db.execute("""
            SELECT trade_date, official_listed_count, official_turnover_minor FROM coverage
            WHERE scope_id='SZSE_A' AND verified=0 ORDER BY trade_date
        """)
        if day in book_dates
    ]


def enrich(db, archive, relative_root):
    jobs = jobs_for_files(db, archive, relative_root)
    errors = checks.apply_shenzhen_workbooks(db, jobs, partial(checked_capture, relative_root))
    aggregates = aggregate_roster(db)
    for day, error in errors.items():
        if error is not None:
            db.execute("""
                UPDATE coverage SET reason=? WHERE trade_date=? AND scope_id='SZSE_A'
            """, (error, day))
            continue
        listed, traded, suspended, unknown, industry, comparable, turnover, up, down, flat = aggregates[(day, "SZSE_A")]
        db.execute("""
            UPDATE coverage SET verified=1, verification='exchange_security_file', reason=NULL,
                listed_count=?, traded_count=?, suspended_count=?, unknown_count=?, industry_count=?,
                comparable_count=?, turnover_minor=?, official_traded_count=?,
                up_count=?, down_count=?, flat_count=?, unclassified_count=?,
                official_up_count=?, official_down_count=?, official_flat_count=?
            WHERE trade_date=? AND scope_id='SZSE_A'
        """, (listed, traded, suspended, unknown, industry, comparable, turnover, traded,
              up, down, flat, traded-comparable, up, down, flat, day))
    db.executemany("UPDATE code_change SET source_url=? WHERE old_symbol=? AND new_symbol=? AND effective_day=?",
                   ((url, old, new, effective) for old, new, effective, url in CODE_CHANGES))
    db.executemany("""
        UPDATE code_change SET effective_day=?, source_url=? WHERE old_symbol=? AND new_symbol=?
    """, [(effective, url, old, new) for old, new, effective, url in
          (bse.code_change(symbol[2:], new_symbol[2:]) for symbol, new_symbol in db.execute(
              "SELECT old_symbol,new_symbol FROM code_change WHERE old_symbol LIKE 'bj%'")
           if symbol[2:] in bse.PILOT_CODES)])
    return len(jobs), sum(error is None for error in errors.values())


def build(baseline, archive, destination, root):
    baseline, archive, destination = (path.resolve() for path in (baseline, archive, destination))
    if baseline == destination:
        raise ValueError("Choose a new output file for the extended roster")
    if not baseline.is_file():
        raise ValueError("Baseline roster does not exist")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        stage = Path(directory)/"roster.sqlite"
        shutil.copyfile(baseline, stage)
        with closing(sqlite3.connect(stage)) as db, db:
            db.execute("PRAGMA journal_mode=OFF")
            db.execute("PRAGMA synchronous=OFF")
            result = enrich(db, archive, root)
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("Extended roster failed SQLite integrity check")
        stage.replace(destination)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--baseline", type=Path, required=True)
    p.add_argument("--archive", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--root", type=Path, default=Path.cwd())
    args = p.parse_args()
    count, verified = build(args.baseline, args.archive, args.out, args.root.resolve())
    print(f"{verified}/{count} additional SZSE daily rosters verified", flush=True)


if __name__ == "__main__":
    main()

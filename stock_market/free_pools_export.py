"""Build a standalone SQLite with separate public shortline evidence scopes."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import date, datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Any

import duckdb

from .free_pools_dabanke import parse_close
from .payload_codec import decode_payload_json
from .sources import read_archive


PIT_TABLES = {
    "provenance": "label",
    "daily_roster_audit": "day, exchange",
    "code_transitions": "exchange, old_code, new_code, start_date",
    "excluded_price_evidence": "day, security_id",
    "pool_members": "day, security_id",
    "yesterday_members": "day, security_id",
    "promotion": "",
    "boards": "day, board",
    "daily_pools": "day",
}
SQLITE_TYPES = {"VARCHAR": "TEXT", "DATE": "TEXT", "BIGINT": "INTEGER", "INTEGER": "INTEGER",
                "DOUBLE": "REAL", "BOOLEAN": "INTEGER", "HUGEINT": "INTEGER"}
RECENT_FIELDS = (
    ("day", "TEXT"), ("limit_up_non_st", "INTEGER"), ("touched_non_st", "INTEGER"),
    ("broken_non_st", "INTEGER"), ("broken_rate_non_st", "REAL"), ("limit_down_all_with_st", "INTEGER"),
    ("highest_board", "INTEGER"), ("promotion_base", "INTEGER"), ("promotion_promoted", "INTEGER"),
    ("promotion_rate", "REAL"), ("promotion_first_base", "INTEGER"), ("promotion_first_promoted", "INTEGER"),
    ("promotion_first_rate", "REAL"), ("yesterday_members", "INTEGER"), ("yesterday_returns", "INTEGER"),
    ("shortline_scope", "TEXT"), ("down_scope", "TEXT"),
)
FORMAL_FIELDS = ("limit_up", "limit_down", "broken", "highest_board", "promotion_base", "promotion_promoted",
                 "money_effect_sample")


def copy_archive(source: duckdb.DuckDBPyConnection, db: sqlite3.Connection) -> None:
    for table, key in PIT_TABLES.items():
        columns = source.execute(f"DESCRIBE {table}").fetchall()
        declarations = [f'"{name}" {SQLITE_TYPES[typ]}' for name, typ, *_ in columns]
        if key:
            declarations.append(f"PRIMARY KEY ({key})")
        db.execute(f"CREATE TABLE baostock_{table} ({', '.join(declarations)})")
        placeholders = ", ".join("?" for _ in columns)
        cursor = source.execute(f"SELECT * FROM {table}")
        while records := cursor.fetchmany(10000):
            db.executemany(f"INSERT INTO baostock_{table} VALUES ({placeholders})", [
                tuple(item.isoformat() if isinstance(item, date) else item for item in row)
                for row in records
            ])
    db.execute("""
        CREATE UNIQUE INDEX baostock_promotion_unique
        ON baostock_promotion(day, coalesce(previous_board, 0))
    """)


def recent_sources(reference: Path, directory: Path) -> dict[str, tuple[bytes, str, str, str]]:
    source_map: dict[str, tuple[bytes, str, str, str]] = {}
    archived = json.loads(reference.read_bytes())
    for day, evidence in archived["days"].items():
        ref_key = evidence["dabanke_source"]
        record = archived["sources"][ref_key]
        body = read_archive(record["raw_path"])
        if sha256(body).hexdigest() != ref_key:
            raise ValueError(f"{day}: archived public close SHA-256 mismatch")
        source_map[day] = (body, record["url"], record["raw_path"], record["fetched_at"])
    for file in sorted(directory.glob("????-??-??.html")):
        day = date.fromisoformat(file.stem).isoformat()
        if day in source_map:
            raise ValueError(f"{day}: more than one public close original")
        stamp = datetime.fromtimestamp(file.stat().st_mtime, timezone.utc).isoformat()
        source_map[day] = (
            file.read_bytes(), f"https://www.dabanke.com/index-{day.replace('-', '')}.html",
            str(file.resolve()), stamp,
        )
    return source_map


def copy_recent(db: sqlite3.Connection, source_map: dict[str, tuple[bytes, str, str, str]]) -> None:
    declarations = [f"{field} {typ}" for field, typ in RECENT_FIELDS]
    db.execute(f"CREATE TABLE dabanke_daily ({', '.join(declarations)}, PRIMARY KEY (day))")
    db.executescript("""
        CREATE TABLE dabanke_members (
            day TEXT, code TEXT, board INTEGER, status TEXT, return_pct TEXT, opened_upper INTEGER,
            PRIMARY KEY (day, code), FOREIGN KEY (day) REFERENCES dabanke_daily(day)
        ) WITHOUT ROWID;
        CREATE TABLE dabanke_sources (day TEXT PRIMARY KEY, url TEXT, raw_path TEXT,
                                      archive_timestamp TEXT, sha256 TEXT NOT NULL);
        CREATE TABLE dabanke_issues (day TEXT PRIMARY KEY, reason TEXT NOT NULL);
    """)
    official_days = {
        day for (day,) in db.execute("SELECT day FROM baostock_daily_pools")
    }
    for day, (body, url, path, stamp) in sorted(source_map.items()):
        if day not in official_days:
            raise ValueError(f"{day}: public close reference falls outside verified trading sessions")
        db.execute("INSERT INTO dabanke_sources VALUES (?, ?, ?, ?, ?)",
                   (day, url, path, stamp, sha256(body).hexdigest()))
        try:
            payload = parse_close(body, day)
        except ValueError as exc:
            db.execute("INSERT INTO dabanke_issues VALUES (?, ?)", (day, str(exc)))
            continue
        fields = tuple(payload[name] for name, _ in RECENT_FIELDS)
        placeholders = ", ".join("?" for _ in fields)
        db.execute(f"INSERT INTO dabanke_daily VALUES ({placeholders})", fields)
        db.executemany("INSERT INTO dabanke_members VALUES (?, ?, ?, ?, ?, ?)", [
            (day, row["code"], row["board"], row["status"], row["return_pct"],
             row["status"] != "success" if row["board"] == 1 else row["status"] == "opened")
            for row in payload["members"]
        ])


def copy_formal_baseline(source_path: Path, db: sqlite3.Connection) -> None:
    cols = ", ".join(f"{field} INTEGER" for field in FORMAL_FIELDS)
    db.execute(f"CREATE TABLE eastmoney_baseline (day TEXT PRIMARY KEY, {cols})")
    with closing(sqlite3.connect(f"{source_path.resolve().as_uri()}?mode=ro", uri=True)) as source:
        for day, payload in source.execute(
            "SELECT trade_date, payload FROM vra_review_close WHERE kind = 'shortline_facts'"
        ):
            fact = decode_payload_json(payload)
            if not isinstance(fact, dict) or fact.get("limit_up") is None:
                continue
            row = (day, *(fact.get(k) for k in FORMAL_FIELDS))
            params = ", ".join("?" for _ in row)
            db.execute(f"INSERT INTO eastmoney_baseline VALUES ({params})", row)
    db.execute("""
        CREATE VIEW formal_comparison AS
        SELECT e.day, e.limit_up AS eastmoney_up, d.limit_up_non_st AS dabanke_up,
               e.limit_down AS eastmoney_down, d.limit_down_all_with_st AS dabanke_down_including_st,
               e.broken AS eastmoney_broken, d.broken_non_st AS dabanke_broken,
               e.highest_board AS eastmoney_highest, d.highest_board AS dabanke_highest,
               e.promotion_base AS eastmoney_first_promotion_base,
               d.promotion_first_base AS dabanke_first_promotion_base,
               e.promotion_promoted AS eastmoney_first_promoted,
               d.promotion_first_promoted AS dabanke_first_promoted,
               e.money_effect_sample AS eastmoney_yesterday_return_sample,
               d.yesterday_returns AS dabanke_yesterday_return_sample
        FROM eastmoney_baseline e LEFT JOIN dabanke_daily d USING (day)
    """)


def export(replay: Path, baseline: Path, reference: Path, html_dir: Path, output: Path) -> None:
    if output.exists():
        raise FileExistsError(output)
    source_map = recent_sources(reference, html_dir)
    with tempfile.TemporaryDirectory(prefix="pools-", dir=output.parent) as temporary:
        staged = Path(temporary) / "pools.sqlite3"
        with (duckdb.connect(str(replay), read_only=True) as archive,
              closing(sqlite3.connect(staged)) as db, db):
            db.execute("PRAGMA foreign_keys=ON")
            copy_archive(archive, db)
            copy_recent(db, source_map)
            copy_formal_baseline(baseline, db)
        os.link(staged, output)


def main() -> None:
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument("replay", type=Path)
    command.add_argument("baseline", type=Path)
    command.add_argument("reference", type=Path)
    command.add_argument("html_directory", type=Path)
    command.add_argument("output", type=Path)
    args = command.parse_args()
    export(args.replay, args.baseline, args.reference, args.html_directory, args.output)


if __name__ == "__main__":
    main()

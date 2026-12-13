"""Compact storage tables, builders, and cold stock-flow pruning for market.sqlite."""
from __future__ import annotations

import argparse
from collections.abc import Iterable
from contextlib import closing
from datetime import date, datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any

from .payload_codec import (
    MARKET_SCOPE_TO_ID,
    decode_payload_text,
    encode_payload,
    encode_top_flows,
)


SECURITY_NAME_SPAN_DDL = """
CREATE TABLE IF NOT EXISTS security_name_span (
    symbol TEXT NOT NULL,
    security_name TEXT NOT NULL,
    valid_from TEXT NOT NULL,
    valid_to TEXT,
    source_provider TEXT NOT NULL,
    source_sha256 TEXT,
    PRIMARY KEY (symbol, valid_from)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_security_name_span_range
    ON security_name_span(valid_from, valid_to);
"""

SECTOR_DICT_DDL = """
CREATE TABLE IF NOT EXISTS sector_dict (
    sector_id INTEGER PRIMARY KEY AUTOINCREMENT,
    dimension TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    UNIQUE (dimension, scope_id)
);
"""

SECTOR_DAILY_STATS_DDL = """
CREATE TABLE IF NOT EXISTS sector_daily_stats (
    trade_date TEXT NOT NULL,
    market_scope_id INTEGER NOT NULL,
    sector_id INTEGER NOT NULL,
    stock_count INTEGER NOT NULL,
    traded_count INTEGER NOT NULL,
    net_minor INTEGER,
    super_net_minor INTEGER,
    large_net_minor INTEGER,
    amount_minor INTEGER,
    covered INTEGER,
    positive INTEGER,
    top3_minor INTEGER,
    comparable INTEGER,
    up_count INTEGER,
    ew_return_pct REAL,
    top_flows_blob BLOB,
    PRIMARY KEY (trade_date, market_scope_id, sector_id)
) WITHOUT ROWID;
"""

MARKET_SCOPES = (
    ("ALL_A", None),
    ("SSE_A", "SSE_A"),
    ("SZSE_A", "SZSE_A"),
    ("BSE_TOTAL", "BSE_TOTAL"),
)


def _sector_stats_version(db: sqlite3.Connection) -> int:
    """Return 0 if sector_daily_stats absent, 1 for v1 (dimension text), 2 for v2 (sector_id)."""
    if not _has_table(db, "sector_daily_stats"):
        return 0
    cols = {str(r[1]) for r in db.execute("PRAGMA table_info(sector_daily_stats)").fetchall()}
    if "sector_id" in cols:
        return 2
    if "dimension" in cols:
        return 1
    return 0


def _load_sector_dict(db: sqlite3.Connection) -> dict[tuple[str, str], int]:
    rows = db.execute("SELECT dimension, scope_id, sector_id FROM sector_dict").fetchall()
    return {(str(dim), str(sid)): int(sec_id) for dim, sid, sec_id in rows}


def _get_or_create_sector_id(
    db: sqlite3.Connection,
    cache: dict[tuple[str, str], int],
    dimension: str,
    scope_id: str,
) -> int:
    key = (dimension, scope_id)
    found = cache.get(key)
    if found is not None:
        return found
    db.execute(
        "INSERT OR IGNORE INTO sector_dict(dimension, scope_id) VALUES (?, ?)",
        (dimension, scope_id),
    )
    row = db.execute(
        "SELECT sector_id FROM sector_dict WHERE dimension=? AND scope_id=?",
        (dimension, scope_id),
    ).fetchone()
    assert row is not None
    sec_id = int(row[0])
    cache[key] = sec_id
    return sec_id


def migrate_sector_daily_stats_v2(db: sqlite3.Connection) -> dict[str, Any]:
    """Migrate sector_daily_stats from v1 (text keys + JSON strings) to v2 (dictionary + top_flows_blob)."""
    db.executescript(SECTOR_DICT_DDL)
    ver = _sector_stats_version(db)
    if ver == 2:
        dict_cnt = int(db.execute("SELECT COUNT(*) FROM sector_dict").fetchone()[0])
        return {"migrated": False, "rows": 0, "dict_entries": dict_cnt}
    if ver == 0:
        db.executescript(SECTOR_DAILY_STATS_DDL)
        return {"migrated": False, "rows": 0, "dict_entries": 0}

    old_count = int(db.execute("SELECT COUNT(*) FROM sector_daily_stats").fetchone()[0])
    with db:
        db.execute("DROP TABLE IF EXISTS sector_daily_stats_v2")
        db.execute(
            """CREATE TABLE sector_daily_stats_v2 (
                trade_date TEXT NOT NULL,
                market_scope_id INTEGER NOT NULL,
                sector_id INTEGER NOT NULL,
                stock_count INTEGER NOT NULL,
                traded_count INTEGER NOT NULL,
                net_minor INTEGER,
                super_net_minor INTEGER,
                large_net_minor INTEGER,
                amount_minor INTEGER,
                covered INTEGER,
                positive INTEGER,
                top3_minor INTEGER,
                comparable INTEGER,
                up_count INTEGER,
                ew_return_pct REAL,
                top_flows_blob BLOB,
                PRIMARY KEY (trade_date, market_scope_id, sector_id)
            ) WITHOUT ROWID"""
        )
        dict_cache = _load_sector_dict(db)
        for dim, sid in db.execute(
            "SELECT DISTINCT dimension, scope_id FROM sector_daily_stats ORDER BY dimension, scope_id"
        ).fetchall():
            _get_or_create_sector_id(db, dict_cache, str(dim), str(sid))

        batch: list[tuple[Any, ...]] = []
        cursor = db.execute(
            """SELECT trade_date, market_scope, dimension, scope_id,
                      stock_count, traded_count, net_minor, super_net_minor, large_net_minor,
                      amount_minor, covered, positive, top3_minor, comparable, up_count,
                      ew_return_pct, top_buy_json, top_sell_json
               FROM sector_daily_stats"""
        )
        for row in cursor:
            (
                trade_date, market_scope, dimension, scope_id,
                stock_count, traded_count, net_minor, super_net_minor, large_net_minor,
                amount_minor, covered, positive, top3_minor, comparable, up_count,
                ew_return_pct, top_buy_json, top_sell_json,
            ) = row
            ms_id = MARKET_SCOPE_TO_ID[str(market_scope)]
            sec_id = _get_or_create_sector_id(db, dict_cache, str(dimension), str(scope_id))
            top_buy = json.loads(top_buy_json) if top_buy_json else None
            top_sell = json.loads(top_sell_json) if top_sell_json else None
            blob = encode_top_flows(top_buy, top_sell)
            batch.append((
                trade_date, ms_id, sec_id,
                stock_count, traded_count, net_minor, super_net_minor, large_net_minor,
                amount_minor, covered, positive, top3_minor, comparable, up_count,
                ew_return_pct, blob,
            ))
            if len(batch) >= 2000:
                db.executemany(
                    """INSERT INTO sector_daily_stats_v2(
                        trade_date, market_scope_id, sector_id,
                        stock_count, traded_count, net_minor, super_net_minor, large_net_minor,
                        amount_minor, covered, positive, top3_minor, comparable, up_count,
                        ew_return_pct, top_flows_blob
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    batch,
                )
                batch.clear()
        if batch:
            db.executemany(
                """INSERT INTO sector_daily_stats_v2(
                    trade_date, market_scope_id, sector_id,
                    stock_count, traded_count, net_minor, super_net_minor, large_net_minor,
                    amount_minor, covered, positive, top3_minor, comparable, up_count,
                    ew_return_pct, top_flows_blob
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                batch,
            )

        new_count = int(db.execute("SELECT COUNT(*) FROM sector_daily_stats_v2").fetchone()[0])
        if new_count != old_count:
            raise RuntimeError(
                f"sector_daily_stats v1->v2 迁移行数不一致: v1={old_count}, v2={new_count}"
            )
        db.execute("DROP TABLE sector_daily_stats")
        db.execute("ALTER TABLE sector_daily_stats_v2 RENAME TO sector_daily_stats")

    return {"migrated": True, "rows": new_count, "dict_entries": len(dict_cache)}


def ensure_compact_tables(db: sqlite3.Connection) -> None:
    """Create security_name_span, sector_dict, and v2 sector_daily_stats (auto-migrating v1 if present)."""
    db.executescript(SECURITY_NAME_SPAN_DDL)
    db.executescript(SECTOR_DICT_DDL)
    ver = _sector_stats_version(db)
    if ver == 1:
        migrate_sector_daily_stats_v2(db)
    elif ver == 0:
        db.executescript(SECTOR_DAILY_STATS_DDL)


def _normalize_symbol(code: str, provider: str) -> str:
    c = code.strip()
    if len(c) == 8 and c[:2] in ("sh", "sz", "bj") and c[2:].isdigit():
        return c
    if len(c) == 6 and c.isdigit():
        p = provider.upper()
        if p.startswith("SZSE"):
            return f"sz{c}"
        if p.startswith("SSE"):
            return f"sh{c}"
        if p.startswith("BSE"):
            return f"bj{c}"
        if c.startswith(("6", "9")):
            return f"sh{c}"
        if c.startswith(("0", "2", "3")):
            return f"sz{c}"
        return f"bj{c}"
    return c


def migrate_dated_names_to_spans(
    db: sqlite3.Connection,
    dated_names_dir: Path,
    *,
    provider_default: str = "SZSE-security-daily",
) -> dict[str, int]:
    """Compress dated-names/*.json into consecutive date spans in security_name_span.

    Preserves 100% exact lookup parity for every (day, symbol) present in dated-names/*.json:
    a symbol's span runs continuously while its name is unchanged across consecutive observed
    files; if the name changes or the symbol disappears on a day, the prior span closes at
    the previous observed day.
    """
    ensure_compact_tables(db)
    files = sorted(dated_names_dir.glob("????-??-??.json"))
    if not files:
        return {"days": 0, "spans": 0}

    # active[symbol] = [security_name, valid_from, valid_to, provider, sha256]
    active: dict[str, list[str | None]] = {}
    finished: list[tuple[str, str, str, str | None, str, str | None]] = []
    days_processed = 0

    for file in files:
        raw = json.loads(file.read_text(encoding="utf-8"))
        day = str(raw.get("day") or file.stem)
        source = raw.get("source") if isinstance(raw.get("source"), dict) else {}
        provider = str(source.get("provider") or provider_default)
        digest = str(source.get("digest") or "") or None
        names_obj = raw.get("names")
        if not isinstance(names_obj, dict):
            continue
        days_processed += 1
        seen_today: set[str] = set()
        for code, val in names_obj.items():
            name = str(val).strip() if val is not None else ""
            if not name:
                continue
            sym = _normalize_symbol(str(code), provider)
            seen_today.add(sym)
            cur = active.get(sym)
            if cur is None:
                active[sym] = [name, day, day, provider, digest]
            elif cur[0] == name and cur[3] == provider:
                cur[2] = day
            else:
                finished.append((sym, str(cur[0]), str(cur[1]), str(cur[2]), str(cur[3]), cur[4]))
                active[sym] = [name, day, day, provider, digest]
        # Close spans for symbols absent today so lookup on `day` matches dated JSON exactly.
        absent = [sym for sym in active if sym not in seen_today]
        for sym in absent:
            cur = active.pop(sym)
            finished.append((sym, str(cur[0]), str(cur[1]), str(cur[2]), str(cur[3]), cur[4]))

    for sym, cur in active.items():
        finished.append((sym, str(cur[0]), str(cur[1]), str(cur[2]), str(cur[3]), cur[4]))

    with db:
        db.executemany(
            """INSERT INTO security_name_span(symbol, security_name, valid_from, valid_to, source_provider, source_sha256)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(symbol, valid_from) DO UPDATE SET
                   security_name=excluded.security_name,
                   valid_to=excluded.valid_to,
                   source_provider=excluded.source_provider,
                   source_sha256=excluded.source_sha256""",
            finished,
        )
    return {"days": days_processed, "spans": len(finished)}


def lookup_names_on_day(db: sqlite3.Connection, day: str) -> dict[str, str]:
    """Return {symbol: security_name} active on `day` from security_name_span."""
    rows = db.execute(
        """SELECT symbol, security_name FROM security_name_span
           WHERE valid_from <= ? AND (valid_to IS NULL OR valid_to >= ?)
           ORDER BY valid_from ASC""",
        (day, day),
    ).fetchall()
    return {str(sym): str(name) for sym, name in rows}


def _has_table(db: sqlite3.Connection, name: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def build_sector_daily_stats(
    db: sqlite3.Connection,
    dates: Iterable[str] | None = None,
) -> dict[str, int]:
    """Build sector_daily_stats from stock_money_flow_daily (and vra_stock_flow if present).

    Numeric semantics match orchestrator/src/finance/legacy/money_flow.ts `sectors()` 1-to-1.
    """
    ensure_compact_tables(db)
    if not _has_table(db, "stock_money_flow_daily"):
        return {"days": 0, "rows": 0}

    has_quality = _has_table(db, "sina_flow_quality")
    has_supp = _has_table(db, "vra_stock_flow")

    if dates is None:
        day_rows = db.execute(
            "SELECT DISTINCT trade_date FROM stock_money_flow_daily ORDER BY trade_date"
        ).fetchall()
        target_days = [str(r[0]) for r in day_rows]
    else:
        target_days = sorted({str(d) for d in dates})

    if not target_days:
        return {"days": 0, "rows": 0}

    total_written = 0
    rate_expr = (
        "CASE WHEN EXISTS (SELECT 1 FROM sina_flow_quality q "
        "WHERE q.trade_date=a.trade_date AND q.scope_id=a.scope_id) THEN a.return_pct END"
        if has_quality else "NULL"
    )
    fields = (
        "trade_date,symbol,scope_id,board,industry,net_minor,super_net_minor,large_net_minor,"
        "super_amount_minor,large_amount_minor,small_amount_minor,retail_amount_minor"
    )

    with db:
        sector_cache = _load_sector_dict(db)
        for day in target_days:
            if has_supp:
                sql = (
                    f"SELECT {fields},{rate_expr} AS return_pct FROM stock_money_flow_daily a WHERE trade_date=? "
                    f"UNION ALL "
                    f"SELECT {fields},return_pct FROM vra_stock_flow s WHERE trade_date=? "
                    f"AND NOT EXISTS (SELECT 1 FROM stock_money_flow_daily a WHERE a.trade_date=s.trade_date)"
                )
                raw_rows = db.execute(sql, (day, day)).fetchall()
            else:
                sql = f"SELECT {fields},{rate_expr} AS return_pct FROM stock_money_flow_daily a WHERE trade_date=?"
                raw_rows = db.execute(sql, (day,)).fetchall()

            if not raw_rows:
                continue

            out_rows: list[tuple[Any, ...]] = []
            for market_scope, filter_scope in MARKET_SCOPES:
                scoped = raw_rows if filter_scope is None else [r for r in raw_rows if r[2] == filter_scope]
                if not scoped:
                    continue

                # Group by (dimension, scope_id)
                groups: dict[tuple[str, str], list[tuple[Any, ...]]] = {}
                for r in scoped:
                    board = r[3]
                    ind = r[4]
                    if board is not None:
                        groups.setdefault(("board", str(board)), []).append(r)
                    if ind is not None and str(ind) != "":
                        groups.setdefault(("industry", str(ind)), []).append(r)

                for (dimension, scope_id), members in groups.items():
                    stock_count = len(members)
                    traded_count = 0
                    net_vals: list[int] = []
                    super_net_vals: list[int] = []
                    large_net_vals: list[int] = []
                    amt_vals: list[int] = []
                    active_items: list[tuple[str, int | None, float | None, int]] = []

                    for r in members:
                        _, sym, _, _, _, net_m, s_net, l_net, s_amt, l_amt, sm_amt, rt_amt, ret_pct = r
                        if net_m is not None:
                            net_vals.append(int(net_m))
                        if s_net is not None:
                            super_net_vals.append(int(s_net))
                        if l_net is not None:
                            large_net_vals.append(int(l_net))
                        if s_amt is not None and l_amt is not None and sm_amt is not None and rt_amt is not None:
                            amt = int(s_amt) + int(l_amt) + int(sm_amt) + int(rt_amt)
                            amt_vals.append(amt)
                        else:
                            amt = None
                        if amt is not None and amt > 0:
                            traded_count += 1
                            big = (int(s_net) + int(l_net)) if (s_net is not None and l_net is not None) else None
                            active_items.append((str(sym), big, float(ret_pct) if ret_pct is not None else None, amt))

                    net_minor = sum(net_vals) if net_vals else None
                    super_net_minor = sum(super_net_vals) if super_net_vals else None
                    large_net_minor = sum(large_net_vals) if large_net_vals else None
                    amount_minor = sum(amt_vals) if amt_vals else None

                    # Active derived stats matching money_flow.ts SQL exactly
                    covered = sum(1 for _, big, _, _ in active_items if big is not None)
                    positive = sum(1 for _, big, _, _ in active_items if big is not None and big > 0)
                    ranked = sorted(
                        active_items,
                        key=lambda x: (-(x[1] if x[1] is not None else -10**30), x[0]),
                    )
                    pos_top3 = [x[1] for x in ranked[:3] if x[1] is not None and x[1] > 0]
                    top3_minor = sum(pos_top3) if pos_top3 else None
                    rets = [x[2] for x in active_items if x[2] is not None]
                    comparable = len(rets)
                    up_count = sum(1 for v in rets if v > 0)
                    ew_return_pct = (sum(rets) / comparable) if comparable > 0 else None

                    top_flows_blob: bytes | None = None
                    if dimension == "industry":
                        # ORDER BY big DESC, symbol ASC
                        ordered = sorted(
                            active_items,
                            key=lambda x: (-(x[1] if x[1] is not None else -10**30), x[0]),
                        )
                        top_buy = [
                            {
                                "symbol": sym,
                                "large_net": big / 100.0 if big is not None else None,
                                "return_pct": ret,
                                "amount": amt / 100.0,
                            }
                            for sym, big, ret, amt in ordered
                            if (big or 0) > 0
                        ][:3]
                        neg = [x for x in ordered if (x[1] or 0) < 0]
                        neg.reverse()
                        top_sell = [
                            {
                                "symbol": sym,
                                "large_net": big / 100.0 if big is not None else None,
                                "return_pct": ret,
                                "amount": amt / 100.0,
                            }
                            for sym, big, ret, amt in neg[:3]
                        ]
                        top_flows_blob = encode_top_flows(top_buy, top_sell)

                    sec_id = _get_or_create_sector_id(db, sector_cache, dimension, scope_id)
                    ms_id = MARKET_SCOPE_TO_ID[market_scope]
                    out_rows.append((
                        day, ms_id, sec_id,
                        stock_count, traded_count, net_minor, super_net_minor, large_net_minor,
                        amount_minor, covered, positive, top3_minor, comparable, up_count,
                        ew_return_pct, top_flows_blob,
                    ))

            db.execute("DELETE FROM sector_daily_stats WHERE trade_date=?", (day,))
            db.executemany(
                """INSERT INTO sector_daily_stats(
                    trade_date, market_scope_id, sector_id,
                    stock_count, traded_count, net_minor, super_net_minor, large_net_minor,
                    amount_minor, covered, positive, top3_minor, comparable, up_count,
                    ew_return_pct, top_flows_blob
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                out_rows,
            )
            total_written += len(out_rows)

    return {"days": len(target_days), "rows": total_written}


def check_day_compact_ready(db: sqlite3.Connection, day: str) -> tuple[bool, list[str]]:
    """Verify all aggregated summaries/caches exist for `day` before allowing stock_money_flow_daily pruning."""
    missing: list[str] = []
    if not _has_table(db, "market_money_flow_daily") or not db.execute(
        "SELECT 1 FROM market_money_flow_daily WHERE trade_date=? AND scope_id='ALL_A' LIMIT 1", (day,)
    ).fetchone():
        missing.append("market_money_flow_daily(ALL_A)")
    if not _has_table(db, "sector_daily_stats") or not db.execute(
        "SELECT 1 FROM sector_daily_stats WHERE trade_date=? LIMIT 1", (day,)
    ).fetchone():
        missing.append("sector_daily_stats")
    if not _has_table(db, "sina_flow_quality") or not db.execute(
        "SELECT 1 FROM sina_flow_quality WHERE trade_date=? LIMIT 1", (day,)
    ).fetchone():
        missing.append("sina_flow_quality")
    if not _has_table(db, "vra_review_close"):
        missing.append("vra_review_close(flow_day)")
        missing.append("vra_review_close(history_flow_day)")
    else:
        for kind in ("flow_day", "history_flow_day"):
            if not db.execute(
                "SELECT 1 FROM vra_review_close WHERE trade_date=? AND kind=? LIMIT 1", (day, kind)
            ).fetchone():
                missing.append(f"vra_review_close({kind})")
    return len(missing) == 0, missing


def prune_cold_stock_flow(
    db: sqlite3.Connection,
    keep_days: int = 5,
    *,
    vacuum: bool = False,
) -> dict[str, Any]:
    """Prune stock_money_flow_daily rows older than the latest `keep_days` trading days.

    Safety guard: refuses to prune any day whose market_money_flow_daily, sector_daily_stats,
    sina_flow_quality, or vra_review_close(flow_day / history_flow_day) is incomplete.
    """
    keep_days = max(0, int(keep_days))
    if not _has_table(db, "stock_money_flow_daily"):
        return {"kept_days": [], "pruned_days": [], "skipped_days": {}, "deleted_rows": 0, "vacuumed": False}

    all_days = [
        str(r[0]) for r in db.execute(
            "SELECT DISTINCT trade_date FROM stock_money_flow_daily ORDER BY trade_date DESC"
        ).fetchall()
    ]
    kept_days = all_days[:keep_days]
    cold_days = all_days[keep_days:]
    pruned_days: list[str] = []
    skipped_days: dict[str, list[str]] = {}
    deleted_rows = 0

    has_rev_table = _has_table(db, "review_fact_revision")
    with db:
        for day in cold_days:
            ready, missing = check_day_compact_ready(db, day)
            if not ready:
                skipped_days[day] = missing
                continue
            saved_ver = None
            if has_rev_table:
                rev_row = db.execute(
                    "SELECT version FROM review_fact_revision WHERE trade_date=?", (day,)
                ).fetchone()
                if rev_row is not None:
                    saved_ver = rev_row[0]
            cur = db.execute("DELETE FROM stock_money_flow_daily WHERE trade_date=?", (day,))
            if saved_ver is not None:
                db.execute(
                    "UPDATE review_fact_revision SET version=? WHERE trade_date=?",
                    (saved_ver, day),
                )
            deleted_rows += cur.rowcount
            pruned_days.append(day)

    vacuumed = False
    if vacuum and deleted_rows > 0:
        db.execute("VACUUM")
        vacuumed = True

    return {
        "kept_days": kept_days,
        "pruned_days": pruned_days,
        "skipped_days": skipped_days,
        "deleted_rows": deleted_rows,
        "vacuumed": vacuumed,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def compress_storage_tier3(
    db: sqlite3.Connection,
    *,
    prune_cold: bool = False,
    keep_days: int = 5,
    vacuum: bool = False,
) -> dict[str, Any]:
    """Run Storage Tier 3 compression idempotently on an open market.sqlite connection.

    1. Compress plain-text `vra_review_close.payload` rows (>= 256 UTF-8 bytes) with ZLIB\\x01.
    2. Migrate `sector_daily_stats` from v1 to v2 (dictionary + compressed `top_flows_blob`).
    3. Optionally prune cold `stock_money_flow_daily` rows (`prune_cold=True`).
    4. Optionally run `VACUUM` + `PRAGMA quick_check` + `PRAGMA foreign_key_check`.
    """
    review_rows_scanned = 0
    review_rows_compressed = 0
    review_bytes_before = 0
    review_bytes_after = 0

    if _has_table(db, "vra_review_close"):
        candidates = db.execute(
            """SELECT trade_date, kind, payload
               FROM vra_review_close
               WHERE typeof(payload) = 'text' AND length(CAST(payload AS BLOB)) >= 256"""
        ).fetchall()
        review_rows_scanned = len(candidates)
        updates: list[tuple[bytes, str, str]] = []
        for trade_date, kind, original in candidates:
            orig_bytes = len(original.encode("utf-8"))
            review_bytes_before += orig_bytes
            encoded = encode_payload(original)
            if isinstance(encoded, bytes):
                if decode_payload_text(encoded) != original:
                    raise RuntimeError(f"vra_review_close 压缩往返校验失败: {trade_date}/{kind}")
                updates.append((encoded, str(trade_date), str(kind)))
                review_bytes_after += len(encoded)
                review_rows_compressed += 1
            else:
                review_bytes_after += orig_bytes
        if updates:
            with db:
                db.executemany(
                    "UPDATE vra_review_close SET payload=? WHERE trade_date=? AND kind=?",
                    updates,
                )

    sector_migrated = False
    sector_rows_migrated = 0
    sector_dict_entries = 0
    if _sector_stats_version(db) == 1:
        sec_res = migrate_sector_daily_stats_v2(db)
        sector_migrated = bool(sec_res["migrated"])
        sector_rows_migrated = int(sec_res["rows"])
        sector_dict_entries = int(sec_res["dict_entries"])
    elif _has_table(db, "sector_dict"):
        sector_dict_entries = int(db.execute("SELECT COUNT(*) FROM sector_dict").fetchone()[0])

    prune_result: dict[str, Any] | None = None
    if prune_cold:
        prune_result = prune_cold_stock_flow(db, keep_days=keep_days, vacuum=False)

    vacuumed = False
    if vacuum:
        db.execute("VACUUM")
        vacuumed = True
        qc = db.execute("PRAGMA quick_check").fetchall()
        if qc != [("ok",)]:
            raise RuntimeError(f"PRAGMA quick_check 失败: {qc!r}")
        fkc = db.execute("PRAGMA foreign_key_check").fetchall()
        if fkc:
            raise RuntimeError(f"PRAGMA foreign_key_check 发现外键异常: {fkc[:5]!r}")

    return {
        "review_rows_scanned": review_rows_scanned,
        "review_rows_compressed": review_rows_compressed,
        "review_bytes_before": review_bytes_before,
        "review_bytes_after": review_bytes_after,
        "sector_migrated": sector_migrated,
        "sector_rows_migrated": sector_rows_migrated,
        "sector_dict_entries": sector_dict_entries,
        "prune_result": prune_result,
        "vacuumed": vacuumed,
    }


VALID_KEEP_YEARS = tuple(range(1, 10))
MIN_RETENTION_START = "2015-01-05"
MA_BUFFER_TRADING_DAYS = 260
DATED_NAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\.json$")


def _compute_cutoff_day(latest_day: str, keep_years: int) -> str:
    """Compute cutoff = max('2015-01-05', latest_day - keep_years), matching range_sync.compute_range_start."""
    end_d = date.fromisoformat(latest_day)
    try:
        candidate = end_d.replace(year=end_d.year - keep_years).isoformat()
    except ValueError:
        candidate = end_d.replace(year=end_d.year - keep_years, month=2, day=28).isoformat()
    return max(MIN_RETENTION_START, candidate)

RETENTION_BUSINESS_TABLES: tuple[str, ...] = (
    "stock_money_flow_daily",
    "market_money_flow_daily",
    "sector_daily_stats",
    "sina_flow_quality",
    "sina_flow_session",
    "sina_flow_observation",
    "sina_flow_check",
    "vra_stock_flow",
    "vra_review_close",
    "free_flow_coverage",
    "free_pool_summary",
    "market_daily",
    "market_breadth_daily",
    "connect_daily",
    "margin_flow_daily",
    "margin_flow_partial",
    "review_fact_revision",
)

RETENTION_MA_BUFFERED_TABLES: tuple[str, ...] = (
    "index_daily",
    "benchmark_close_daily",
)

SNAPSHOT_REF_COLUMNS: frozenset[str] = frozenset({
    "snapshot_id",
    "close_snapshot_id",
    "rank_snapshot_id",
    "valuation_snapshot_id",
})


def _validate_prune_args(
    keep_years: int | None,
    cold_stock_only: bool,
    keep_hot_days: int,
) -> str:
    if not isinstance(cold_stock_only, bool):
        raise ValueError(f"cold_stock_only 必须为布尔值，收到: {cold_stock_only!r}")
    if isinstance(keep_hot_days, bool) or not isinstance(keep_hot_days, int) or keep_hot_days < 0:
        raise ValueError(f"keep_hot_days 必须为非负整数，收到: {keep_hot_days!r}")
    has_years = keep_years is not None
    if cold_stock_only == has_years:
        raise ValueError("必须且只能指定 cold_stock_only=True 或 keep_years (1..9) 之一")
    if has_years:
        if isinstance(keep_years, bool) or not isinstance(keep_years, int) or keep_years not in VALID_KEEP_YEARS:
            raise ValueError(f"keep_years 必须为 1..9 的整数，收到: {keep_years!r}")
        return "keep_years"
    return "cold_stock_only"


def _detect_latest_day(db: sqlite3.Connection) -> str | None:
    candidates: list[str] = []
    for table, col, where in (
        ("index_daily", "trade_date", ""),
        ("market_daily", "trade_date", ""),
        ("calendar_day", "day", "WHERE calendar_code='SSE' AND session IN ('full','half')"),
    ):
        if not _has_table(db, table):
            continue
        row = db.execute(f"SELECT MAX({col}) FROM {table} {where}").fetchone()
        if row and row[0]:
            candidates.append(str(row[0]))
    if not candidates:
        return None
    # Prefer index_daily / market_daily latest archived trade_date when available
    return candidates[0]


def _compute_ma_buffer_day(db: sqlite3.Connection, cutoff_day: str) -> str:
    if not _has_table(db, "calendar_day"):
        return cutoff_day
    rows = db.execute(
        "SELECT day FROM calendar_day "
        "WHERE calendar_code='SSE' AND session IN ('full','half') AND day < ? "
        "ORDER BY day DESC LIMIT ?",
        (cutoff_day, MA_BUFFER_TRADING_DAYS),
    ).fetchall()
    if len(rows) < MA_BUFFER_TRADING_DAYS:
        return str(rows[-1][0]) if rows else cutoff_day
    return str(rows[-1][0])


def _scan_dated_names_before(db_path: Path, cutoff_day: str) -> tuple[list[Path], int]:
    dated_dir = db_path.parent / "raw" / "dated-names"
    if not dated_dir.is_dir():
        return [], 0
    matched: list[Path] = []
    total_bytes = 0
    for entry in sorted(dated_dir.iterdir()):
        if not entry.is_file():
            continue
        if not DATED_NAME_RE.match(entry.name):
            continue
        if entry.stem < cutoff_day:
            matched.append(entry)
            try:
                total_bytes += entry.stat().st_size
            except OSError:
                pass
    return matched, total_bytes


def _estimate_reclaim_bytes(
    db: sqlite3.Connection,
    table_counts: dict[str, int],
    current_db_bytes: int,
) -> int:
    total_del = sum(table_counts.values())
    if total_del <= 0 or current_db_bytes <= 0:
        return 0

    # Prefer SQLite dbstat virtual table when compiled in
    try:
        db.execute("SELECT 1 FROM dbstat LIMIT 1").fetchone()
        has_dbstat = True
    except sqlite3.Error:
        has_dbstat = False

    if has_dbstat:
        estimated = 0
        for tbl, del_rows in table_counts.items():
            if del_rows <= 0 or not _has_table(db, tbl):
                continue
            total_rows_row = db.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()
            total_rows = int(total_rows_row[0]) if total_rows_row else 0
            if total_rows <= 0:
                continue
            # Include table + all its indexes
            idx_names = [
                str(r[0]) for r in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name=?",
                    (tbl,),
                ).fetchall()
            ]
            names = [tbl, *idx_names]
            placeholders = ",".join("?" for _ in names)
            sz_row = db.execute(
                f"SELECT COALESCE(SUM(pgsize), 0) FROM dbstat WHERE name IN ({placeholders})",
                names,
            ).fetchone()
            tbl_bytes = int(sz_row[0]) if sz_row else 0
            estimated += int(tbl_bytes * min(1.0, del_rows / total_rows))
        return min(current_db_bytes, estimated)

    # Fallback: proportional row ratio across all user tables
    all_tables = [
        str(r[0]) for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    ]
    total_db_rows = 0
    for tbl in all_tables:
        row = db.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()
        total_db_rows += int(row[0]) if row else 0
    if total_db_rows <= 0:
        return 0
    return min(current_db_bytes, int(current_db_bytes * min(1.0, total_del / total_db_rows)))


def _delete_orphan_snapshots(db: sqlite3.Connection) -> int:
    if not _has_table(db, "source_snapshot"):
        return 0
    tables = [
        str(r[0]) for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' AND name != 'source_snapshot'"
        ).fetchall()
    ]
    db.execute("CREATE TEMP TABLE IF NOT EXISTS _live_snapshot_ids (id INTEGER PRIMARY KEY)")
    db.execute("DELETE FROM _live_snapshot_ids")

    for tbl in tables:
        ref_cols: set[str] = set()
        for fk in db.execute(f'PRAGMA foreign_key_list("{tbl}")').fetchall():
            # fk = (id, seq, table, from, to, on_update, on_delete, match)
            if str(fk[2]) == "source_snapshot":
                ref_cols.add(str(fk[3]))
        for col_info in db.execute(f'PRAGMA table_info("{tbl}")').fetchall():
            col_name = str(col_info[1])
            if col_name in SNAPSHOT_REF_COLUMNS:
                ref_cols.add(col_name)
        for col in sorted(ref_cols):
            db.execute(
                f'INSERT OR IGNORE INTO _live_snapshot_ids(id) '
                f'SELECT DISTINCT "{col}" FROM "{tbl}" WHERE "{col}" IS NOT NULL'
            )

    cur = db.execute(
        "DELETE FROM source_snapshot WHERE snapshot_id NOT IN (SELECT id FROM _live_snapshot_ids)"
    )
    db.execute("DROP TABLE IF EXISTS _live_snapshot_ids")
    return cur.rowcount


def preview_retention_prune(
    db_path: Path,
    *,
    keep_years: int | None = None,
    cold_stock_only: bool = False,
    keep_hot_days: int = 5,
) -> dict[str, Any]:
    """Read-only preview of retention or cold-stock-flow pruning."""
    mode = _validate_prune_args(keep_years, cold_stock_only, keep_hot_days)
    db_file = Path(db_path).resolve()
    if not db_file.is_file():
        raise FileNotFoundError(f"数据库不存在: {db_file}")

    current_db_bytes = db_file.stat().st_size
    uri = f"{db_file.as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        latest_day = _detect_latest_day(db)

        if mode == "cold_stock_only":
            if not _has_table(db, "stock_money_flow_daily"):
                return {
                    "mode": mode,
                    "keep_years": None,
                    "cutoff_day": None,
                    "ma_buffer_day": None,
                    "latest_day": latest_day,
                    "days_to_delete": 0,
                    "total_rows_to_delete": 0,
                    "table_counts": {},
                    "dated_names_files_to_delete": 0,
                    "dated_names_bytes": 0,
                    "current_db_bytes": current_db_bytes,
                    "estimated_reclaim_bytes": 0,
                    "skipped_days": {},
                    "has_deletable_data": False,
                }
            all_days = [
                str(r[0]) for r in db.execute(
                    "SELECT DISTINCT trade_date FROM stock_money_flow_daily ORDER BY trade_date DESC"
                ).fetchall()
            ]
            kept_days = all_days[:keep_hot_days]
            cold_days = all_days[keep_hot_days:]
            prunable_days: list[str] = []
            skipped_days: dict[str, list[str]] = {}
            for day in cold_days:
                ready, missing = check_day_compact_ready(db, day)
                if ready:
                    prunable_days.append(day)
                else:
                    skipped_days[day] = missing

            prunable_rows = 0
            if prunable_days:
                placeholders = ",".join("?" for _ in prunable_days)
                row = db.execute(
                    f"SELECT COUNT(*) FROM stock_money_flow_daily WHERE trade_date IN ({placeholders})",
                    prunable_days,
                ).fetchone()
                prunable_rows = int(row[0]) if row else 0

            table_counts = {"stock_money_flow_daily": prunable_rows} if prunable_rows > 0 else {}
            est_bytes = _estimate_reclaim_bytes(db, table_counts, current_db_bytes)
            cutoff_day = kept_days[-1] if kept_days else None
            return {
                "mode": mode,
                "keep_years": None,
                "cutoff_day": cutoff_day,
                "ma_buffer_day": None,
                "latest_day": latest_day,
                "days_to_delete": len(prunable_days),
                "total_rows_to_delete": prunable_rows,
                "table_counts": table_counts,
                "dated_names_files_to_delete": 0,
                "dated_names_bytes": 0,
                "current_db_bytes": current_db_bytes,
                "estimated_reclaim_bytes": est_bytes,
                "skipped_days": skipped_days,
                "has_deletable_data": prunable_rows > 0,
            }

        # mode == "keep_years"
        assert keep_years is not None
        if not latest_day:
            return {
                "mode": mode,
                "keep_years": keep_years,
                "cutoff_day": None,
                "ma_buffer_day": None,
                "latest_day": None,
                "days_to_delete": 0,
                "total_rows_to_delete": 0,
                "table_counts": {},
                "dated_names_files_to_delete": 0,
                "dated_names_bytes": 0,
                "current_db_bytes": current_db_bytes,
                "estimated_reclaim_bytes": 0,
                "skipped_days": {},
                "has_deletable_data": False,
            }

        cutoff_day = _compute_cutoff_day(latest_day, keep_years)
        ma_buffer_day = _compute_ma_buffer_day(db, cutoff_day)

        table_counts: dict[str, int] = {}
        deleted_day_set: set[str] = set()

        for tbl in RETENTION_BUSINESS_TABLES:
            if not _has_table(db, tbl):
                continue
            cnt = int(db.execute(
                f'SELECT COUNT(*) FROM "{tbl}" WHERE trade_date < ?', (cutoff_day,)
            ).fetchone()[0])
            if cnt > 0:
                table_counts[tbl] = cnt
                for r in db.execute(
                    f'SELECT DISTINCT trade_date FROM "{tbl}" WHERE trade_date < ?', (cutoff_day,)
                ).fetchall():
                    deleted_day_set.add(str(r[0]))

        for tbl in RETENTION_MA_BUFFERED_TABLES:
            if not _has_table(db, tbl):
                continue
            cnt = int(db.execute(
                f'SELECT COUNT(*) FROM "{tbl}" WHERE trade_date < ?', (ma_buffer_day,)
            ).fetchone()[0])
            if cnt > 0:
                table_counts[tbl] = cnt
                for r in db.execute(
                    f'SELECT DISTINCT trade_date FROM "{tbl}" WHERE trade_date < ?', (ma_buffer_day,)
                ).fetchall():
                    deleted_day_set.add(str(r[0]))

        dated_files, dated_bytes = _scan_dated_names_before(db_file, cutoff_day)
        total_rows = sum(table_counts.values())
        est_db_bytes = _estimate_reclaim_bytes(db, table_counts, current_db_bytes)
        est_total_bytes = est_db_bytes + dated_bytes

        return {
            "mode": mode,
            "keep_years": keep_years,
            "cutoff_day": cutoff_day,
            "ma_buffer_day": ma_buffer_day,
            "latest_day": latest_day,
            "days_to_delete": len(deleted_day_set),
            "total_rows_to_delete": total_rows,
            "table_counts": table_counts,
            "dated_names_files_to_delete": len(dated_files),
            "dated_names_bytes": dated_bytes,
            "current_db_bytes": current_db_bytes,
            "estimated_reclaim_bytes": est_total_bytes,
            "skipped_days": {},
            "has_deletable_data": total_rows > 0 or len(dated_files) > 0,
        }


def apply_retention_prune(
    db_path: Path,
    *,
    keep_years: int | None = None,
    cold_stock_only: bool = False,
    keep_hot_days: int = 5,
    vacuum: bool = True,
) -> dict[str, Any]:
    """Execute retention or cold-stock-flow pruning, orphan snapshot cleanup, and VACUUM."""
    mode = _validate_prune_args(keep_years, cold_stock_only, keep_hot_days)
    db_file = Path(db_path).resolve()
    if not db_file.is_file():
        raise FileNotFoundError(f"数据库不存在: {db_file}")

    before_bytes = db_file.stat().st_size

    with closing(sqlite3.connect(str(db_file))) as db:
        db.execute("PRAGMA busy_timeout = 5000")
        db.execute("PRAGMA foreign_keys = ON")

        if mode == "cold_stock_only":
            res = prune_cold_stock_flow(db, keep_days=keep_hot_days, vacuum=False)
            deleted_rows_by_table: dict[str, int] = {}
            if res["deleted_rows"] > 0:
                deleted_rows_by_table["stock_money_flow_daily"] = int(res["deleted_rows"])
                with db:
                    orphan_snaps = _delete_orphan_snapshots(db)
                if orphan_snaps > 0:
                    deleted_rows_by_table["source_snapshot"] = orphan_snaps

            vacuumed = False
            if vacuum and res["deleted_rows"] > 0:
                db.execute("VACUUM")
                vacuumed = True

            qc = db.execute("PRAGMA quick_check").fetchall()
            if qc != [("ok",)]:
                raise RuntimeError(f"PRAGMA quick_check 失败: {qc!r}")
            fkc = db.execute("PRAGMA foreign_key_check").fetchall()
            if fkc:
                raise RuntimeError(f"PRAGMA foreign_key_check 发现外键异常: {fkc[:5]!r}")

            after_bytes = db_file.stat().st_size
            reclaimed_bytes = max(0, before_bytes - after_bytes)
            kept_days = res["kept_days"]
            return {
                "mode": mode,
                "keep_years": None,
                "before_bytes": before_bytes,
                "after_bytes": after_bytes,
                "reclaimed_bytes": reclaimed_bytes,
                "cutoff_day": kept_days[-1] if kept_days else None,
                "ma_buffer_day": None,
                "deleted_days": len(res["pruned_days"]),
                "deleted_rows_by_table": deleted_rows_by_table,
                "deleted_dated_names": 0,
                "skipped_days": res["skipped_days"],
                "vacuumed": vacuumed,
            }

        # mode == "keep_years"
        assert keep_years is not None
        latest_day = _detect_latest_day(db)
        if not latest_day:
            return {
                "mode": mode,
                "keep_years": keep_years,
                "before_bytes": before_bytes,
                "after_bytes": before_bytes,
                "reclaimed_bytes": 0,
                "cutoff_day": None,
                "ma_buffer_day": None,
                "deleted_days": 0,
                "deleted_rows_by_table": {},
                "deleted_dated_names": 0,
                "vacuumed": False,
            }

        cutoff_day = _compute_cutoff_day(latest_day, keep_years)
        ma_buffer_day = _compute_ma_buffer_day(db, cutoff_day)

        deleted_rows_by_table = {}
        deleted_day_set: set[str] = set()

        with db:
            for tbl in RETENTION_BUSINESS_TABLES:
                if not _has_table(db, tbl):
                    continue
                for r in db.execute(
                    f'SELECT DISTINCT trade_date FROM "{tbl}" WHERE trade_date < ?', (cutoff_day,)
                ).fetchall():
                    deleted_day_set.add(str(r[0]))
                cur = db.execute(f'DELETE FROM "{tbl}" WHERE trade_date < ?', (cutoff_day,))
                if cur.rowcount > 0:
                    deleted_rows_by_table[tbl] = cur.rowcount

            for tbl in RETENTION_MA_BUFFERED_TABLES:
                if not _has_table(db, tbl):
                    continue
                for r in db.execute(
                    f'SELECT DISTINCT trade_date FROM "{tbl}" WHERE trade_date < ?', (ma_buffer_day,)
                ).fetchall():
                    deleted_day_set.add(str(r[0]))
                cur = db.execute(f'DELETE FROM "{tbl}" WHERE trade_date < ?', (ma_buffer_day,))
                if cur.rowcount > 0:
                    deleted_rows_by_table[tbl] = cur.rowcount

            orphan_snaps = _delete_orphan_snapshots(db)
            if orphan_snaps > 0:
                deleted_rows_by_table["source_snapshot"] = orphan_snaps

        # Remove expired raw/dated-names/YYYY-MM-DD.json
        dated_files, _ = _scan_dated_names_before(db_file, cutoff_day)
        deleted_dated_names = 0
        deleted_dated_names_bytes = 0
        for f in dated_files:
            try:
                sz = f.stat().st_size
                f.unlink()
                deleted_dated_names += 1
                deleted_dated_names_bytes += sz
            except OSError:
                pass

        # Clean expired gaps in .vra-sync/review-gaps.sqlite if present
        gaps_db_path = db_file.parent / ".vra-sync" / "review-gaps.sqlite"
        if gaps_db_path.is_file():
            with closing(sqlite3.connect(str(gaps_db_path))) as gdb:
                gdb.execute("PRAGMA busy_timeout = 5000")
                with gdb:
                    for gtbl in ("gap", "attempt"):
                        if _has_table(gdb, gtbl):
                            gdb.execute(f'DELETE FROM "{gtbl}" WHERE day < ?', (cutoff_day,))

        total_deleted_rows = sum(deleted_rows_by_table.values())
        vacuumed = False
        if vacuum and total_deleted_rows > 0:
            db.execute("VACUUM")
            vacuumed = True

        qc = db.execute("PRAGMA quick_check").fetchall()
        if qc != [("ok",)]:
            raise RuntimeError(f"PRAGMA quick_check 失败: {qc!r}")
        fkc = db.execute("PRAGMA foreign_key_check").fetchall()
        if fkc:
            raise RuntimeError(f"PRAGMA foreign_key_check 发现外键异常: {fkc[:5]!r}")

    after_bytes = db_file.stat().st_size
    reclaimed_bytes = max(0, before_bytes - after_bytes) + deleted_dated_names_bytes

    return {
        "mode": mode,
        "keep_years": keep_years,
        "before_bytes": before_bytes,
        "after_bytes": after_bytes,
        "reclaimed_bytes": reclaimed_bytes,
        "cutoff_day": cutoff_day,
        "ma_buffer_day": ma_buffer_day,
        "deleted_days": len(deleted_day_set),
        "deleted_rows_by_table": deleted_rows_by_table,
        "deleted_dated_names": deleted_dated_names,
        "vacuumed": vacuumed,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m stock_market.storage_compact",
        description="Compact storage and retention prune utilities for market.sqlite",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_prune = sub.add_parser("prune", help="Preview or apply historical retention / cold stock-flow pruning")
    mode_group = p_prune.add_mutually_exclusive_group(required=True)
    mode_group.add_argument("--keep-years", type=int, default=None, help="Keep latest N years (1..9)")
    mode_group.add_argument("--cold-stock-only", action="store_true", help="Prune cold stock_money_flow_daily only")

    action_group = p_prune.add_mutually_exclusive_group()
    action_group.add_argument("--preview", action="store_true", help="Read-only preview (default)")
    action_group.add_argument("--apply", action="store_true", help="Execute deletion and VACUUM")

    p_prune.add_argument("--keep-hot-days", type=int, default=5, help="Hot trading days to keep for cold-stock prune")
    p_prune.add_argument("--no-vacuum", action="store_true", help="Skip VACUUM on apply")
    p_prune.add_argument("--db", type=Path, default=None, help="Path to market.sqlite")

    p_t3 = sub.add_parser("tier3-migrate", help="Compress vra_review_close payloads and migrate sector_daily_stats to v2")
    p_t3.add_argument("--db", type=Path, default=None, help="Path to market.sqlite")
    p_t3.add_argument("--prune-cold", action="store_true", help="Also prune cold stock_money_flow_daily rows")
    p_t3.add_argument("--keep-days", type=int, default=5, help="Hot trading days to keep when --prune-cold is set")
    p_t3.add_argument("--vacuum", action="store_true", help="Run VACUUM and integrity checks after migration")

    args = parser.parse_args(argv)
    if args.command == "prune":
        db_path = args.db
        if db_path is None:
            from .sources import ROOT
            db_path = ROOT / "data" / "market.sqlite"
        if args.apply:
            res = apply_retention_prune(
                db_path,
                keep_years=args.keep_years,
                cold_stock_only=bool(args.cold_stock_only),
                keep_hot_days=args.keep_hot_days,
                vacuum=not args.no_vacuum,
            )
        else:
            res = preview_retention_prune(
                db_path,
                keep_years=args.keep_years,
                cold_stock_only=bool(args.cold_stock_only),
                keep_hot_days=args.keep_hot_days,
            )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.command == "tier3-migrate":
        db_path = args.db
        if db_path is None:
            from .sources import ROOT
            db_path = ROOT / "data" / "market.sqlite"
        db_file = Path(db_path).resolve()
        if not db_file.is_file():
            raise FileNotFoundError(f"数据库不存在: {db_file}")
        before_bytes = db_file.stat().st_size
        with closing(sqlite3.connect(str(db_file))) as db:
            db.execute("PRAGMA busy_timeout = 5000")
            db.execute("PRAGMA foreign_keys = ON")
            res = compress_storage_tier3(
                db,
                prune_cold=bool(args.prune_cold),
                keep_days=args.keep_days,
                vacuum=bool(args.vacuum),
            )
        after_bytes = db_file.stat().st_size
        res["before_bytes"] = before_bytes
        res["after_bytes"] = after_bytes
        res["saved_bytes"] = max(0, before_bytes - after_bytes)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())

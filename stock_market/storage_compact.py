"""Compact storage tables, builders, and cold stock-flow pruning for market.sqlite."""
from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any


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

SECTOR_DAILY_STATS_DDL = """
CREATE TABLE IF NOT EXISTS sector_daily_stats (
    trade_date TEXT NOT NULL,
    market_scope TEXT NOT NULL,
    dimension TEXT NOT NULL,
    scope_id TEXT NOT NULL,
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
    top_buy_json TEXT,
    top_sell_json TEXT,
    PRIMARY KEY (trade_date, market_scope, dimension, scope_id)
) WITHOUT ROWID;
"""

MARKET_SCOPES = (
    ("ALL_A", None),
    ("SSE_A", "SSE_A"),
    ("SZSE_A", "SZSE_A"),
    ("BSE_TOTAL", "BSE_TOTAL"),
)


def ensure_compact_tables(db: sqlite3.Connection) -> None:
    """Create security_name_span and sector_daily_stats if missing."""
    db.executescript(SECURITY_NAME_SPAN_DDL)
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

                    top_buy_json: str | None = None
                    top_sell_json: str | None = None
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
                        top_buy_json = json.dumps(top_buy, ensure_ascii=False, separators=(",", ":"))
                        top_sell_json = json.dumps(top_sell, ensure_ascii=False, separators=(",", ":"))

                    out_rows.append((
                        day, market_scope, dimension, scope_id,
                        stock_count, traded_count, net_minor, super_net_minor, large_net_minor,
                        amount_minor, covered, positive, top3_minor, comparable, up_count,
                        ew_return_pct, top_buy_json, top_sell_json,
                    ))

            db.execute("DELETE FROM sector_daily_stats WHERE trade_date=?", (day,))
            db.executemany(
                """INSERT INTO sector_daily_stats(
                    trade_date, market_scope, dimension, scope_id,
                    stock_count, traded_count, net_minor, super_net_minor, large_net_minor,
                    amount_minor, covered, positive, top3_minor, comparable, up_count,
                    ew_return_pct, top_buy_json, top_sell_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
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

"""Open-source 1–10Y selectable and strictly incremental market sync engine.

Supports years 1..10, storage modes ('compact' | 'full'), and channels ('fast' | 'slow' | 'all').
Guarantees strict per-day incremental deduplication:
  - 0 network requests for any data family with 0 missing trading days in [start, end]
  - Expanding from N years to M years (M > N) fetches ONLY the earlier missing dates
  - Small recent money-flow increments (<= 20 missing days) use Sina page size num=30
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any, Callable

from . import bootstrap, margin_valuation
from .free_public import backfill_pool_summary_fields, ensure_free_pool_summary_schema
from .objects import atomic_bytes
from .payload_codec import decode_payload_json
from .pipeline import calendar_dates, connect_db, preceding_session, save_market_results, seed, snapshot
from .sources import (
    BSE_BACKFILL_PROVIDER, BSE_INDEX_PUBLISHED, BSE_INDEX_START, BSE_START, CHANNELS,
    INDEXES, ROOT, connect_series, index_series, market_day,
)
from .storage_compact import build_sector_daily_stats, ensure_compact_tables, prune_cold_stock_flow


MIN_START = "2015-01-05"
VALID_YEARS = tuple(range(1, 11))
VALID_STORAGE = ("compact", "full")
VALID_CHANNELS = ("fast", "slow", "all")
FAST_FAMILIES = (
    "calendar",
    "index_daily",
    "market_daily",
    "breadth",
    "connect",
    "margin_flow",
    "margin_balance",
    "index_valuation",
    "public_pools",
)
SLOW_FAMILIES = ("money_flow",)
ALL_FAMILIES = (*FAST_FAMILIES, *SLOW_FAMILIES)
BSE_MARGIN_START = "2023-02-13"


def validate_years(years: int) -> int:
    if isinstance(years, bool) or not isinstance(years, int) or years not in VALID_YEARS:
        raise ValueError(f"years 必须为 1..10 的整数，收到: {years!r}")
    return years


def validate_storage(storage: str) -> str:
    if storage not in VALID_STORAGE:
        raise ValueError(f"storage 必须为 compact 或 full，收到: {storage!r}")
    return storage


def validate_channel(channel: str) -> str:
    if channel not in VALID_CHANNELS:
        raise ValueError(f"channel 必须为 fast / slow / all，收到: {channel!r}")
    return channel


def compute_range_start(end_day: str, years: int) -> str:
    """Compute start = max('2015-01-05', end_day - years)."""
    y = validate_years(years)
    end_d = date.fromisoformat(end_day)
    try:
        candidate = end_d.replace(year=end_d.year - y).isoformat()
    except ValueError:
        # Handle Feb 29 -> Feb 28
        candidate = end_d.replace(year=end_d.year - y, month=2, day=28).isoformat()
    return max(MIN_START, candidate)


def _table_exists(db: sqlite3.Connection, name: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name=?", (name,)
    ).fetchone() is not None


def _sse_sessions(db: sqlite3.Connection, start: str, end: str) -> list[str]:
    if not _table_exists(db, "calendar_day"):
        return []
    rows = db.execute(
        "SELECT day FROM calendar_day WHERE calendar_code='SSE' AND session IN ('full','half') "
        "AND day BETWEEN ? AND ? ORDER BY day",
        (start, end),
    ).fetchall()
    return [str(r[0]) for r in rows]


def compute_missing_sessions(
    db: sqlite3.Connection,
    start: str,
    end: str,
) -> dict[str, list[str]]:
    """Inspect each of the 9 data families and return ONLY missing SSE trading days in [start, end]."""
    sessions = _sse_sessions(db, start, end)
    if not sessions:
        return {k: [] for k in (
            "market_daily", "index_daily", "breadth", "connect",
            "margin_flow", "margin_balance", "index_valuation",
            "public_pools", "money_flow",
        )}

    session_set = set(sessions)

    # 1. market_daily: SSE_A & SZSE_A (and BSE_TOTAL >= BSE_START) have all 4 metrics
    market_complete: set[str] = set()
    if _table_exists(db, "market_daily"):
        counts: dict[tuple[str, str], int] = {}
        for day, scope, cnt in db.execute(
            "SELECT trade_date, scope_id, count(DISTINCT metric) FROM market_daily "
            "WHERE trade_date BETWEEN ? AND ? AND scope_id IN ('SSE_A','SZSE_A','BSE_TOTAL') "
            "AND metric IN ('turnover','total_cap','float_cap','listed_count') "
            "GROUP BY trade_date, scope_id",
            (start, end),
        ):
            counts[(str(day), str(scope))] = int(cnt)
        for d in sessions:
            req = ("SSE_A", "SZSE_A", "BSE_TOTAL") if d >= BSE_START else ("SSE_A", "SZSE_A")
            if all(counts.get((d, sc), 0) >= 4 for sc in req):
                market_complete.add(d)
    missing_market = [d for d in sessions if d not in market_complete]

    # 2. index_daily: 000001.SH, 399001.SZ, 399106.SZ (+ 899050.BJ >= BSE_INDEX_START)
    index_complete: set[str] = set()
    if _table_exists(db, "index_daily"):
        idx_map: dict[str, set[str]] = {}
        for day, idx_id in db.execute(
            "SELECT trade_date, index_id FROM index_daily "
            "WHERE trade_date BETWEEN ? AND ? AND index_id IN ('000001.SH','399001.SZ','399106.SZ','899050.BJ')",
            (start, end),
        ):
            idx_map.setdefault(str(day), set()).add(str(idx_id))
        for d in sessions:
            req = {"000001.SH", "399001.SZ", "399106.SZ"}
            if d >= BSE_INDEX_START:
                req.add("899050.BJ")
            if req <= idx_map.get(d, set()):
                index_complete.add(d)
    missing_index = [d for d in sessions if d not in index_complete]

    # 3. breadth: SSE_A and SZSE_A have up_count in market_breadth_daily
    breadth_complete: set[str] = set()
    if _table_exists(db, "market_breadth_daily"):
        b_map: dict[str, set[str]] = {}
        for day, scope in db.execute(
            "SELECT trade_date, scope_id FROM market_breadth_daily "
            "WHERE trade_date BETWEEN ? AND ? AND scope_id IN ('SSE_A','SZSE_A') AND up_count IS NOT NULL",
            (start, end),
        ):
            b_map.setdefault(str(day), set()).add(str(scope))
        for d in sessions:
            if {"SSE_A", "SZSE_A"} <= b_map.get(d, set()):
                breadth_complete.add(d)
    missing_breadth = [d for d in sessions if d not in breadth_complete]

    # 4. connect: open connect channels have rows in connect_daily
    missing_connect: list[str] = []
    if _table_exists(db, "connect_daily"):
        open_channels: dict[str, set[str]] = {}
        for day, code in db.execute(
            "SELECT day, calendar_code FROM calendar_day "
            "WHERE calendar_code IN ('SH_NORTH','SZ_NORTH','SH_SOUTH','SZ_SOUTH') "
            "AND session IN ('full','half') AND day BETWEEN ? AND ?",
            (start, end),
        ):
            open_channels.setdefault(str(day), set()).add(str(code))
        have_connect: dict[str, set[str]] = {}
        for day, ch in db.execute(
            "SELECT trade_date, channel FROM connect_daily WHERE trade_date BETWEEN ? AND ?",
            (start, end),
        ):
            have_connect.setdefault(str(day), set()).add(str(ch))
        for d in sessions:
            req = open_channels.get(d)
            if req and not (req <= have_connect.get(d, set())):
                missing_connect.append(d)
    else:
        missing_connect = list(sessions)

    # 5. margin_flow: SSE & SZSE (+ BSE >= BSE_MARGIN_START) in margin_flow_daily
    mf_complete: set[str] = set()
    if _table_exists(db, "margin_flow_daily"):
        mf_map: dict[str, set[str]] = {}
        for day, sc in db.execute(
            "SELECT trade_date, scope_id FROM margin_flow_daily WHERE trade_date BETWEEN ? AND ?",
            (start, end),
        ):
            mf_map.setdefault(str(day), set()).add(str(sc))
        for d in sessions:
            req = {"SSE", "SZSE", "BSE"} if d >= BSE_MARGIN_START else {"SSE", "SZSE"}
            if req <= mf_map.get(d, set()):
                mf_complete.add(d)
    missing_margin_flow = [d for d in sessions if d not in mf_complete]

    # 6. margin_balance: vra_review_close(kind='margin_balance') with non-null balance
    mb_complete: set[str] = set()
    if _table_exists(db, "vra_review_close"):
        for day, raw in db.execute(
            "SELECT trade_date, payload FROM vra_review_close "
            "WHERE kind='margin_balance' AND trade_date BETWEEN ? AND ?",
            (start, end),
        ):
            try:
                p = decode_payload_json(raw) or {}
                if p.get("balance") is not None:
                    mb_complete.add(str(day))
            except Exception:
                pass
    missing_margin_balance = [d for d in sessions if d not in mb_complete]

    # 7. index_valuation: vra_review_close(kind='index_valuation') with (pe_total or pe_perf_ttm) AND treasury_10y_percent
    val_complete: set[str] = set()
    if _table_exists(db, "vra_review_close"):
        for day, raw in db.execute(
            "SELECT trade_date, payload FROM vra_review_close "
            "WHERE kind='index_valuation' AND trade_date BETWEEN ? AND ?",
            (start, end),
        ):
            try:
                p = decode_payload_json(raw) or {}
                has_pe = p.get("pe_total") is not None or p.get("pe_perf_ttm") is not None
                has_y10 = p.get("treasury_10y_percent") is not None
                if has_pe and has_y10:
                    val_complete.add(str(day))
            except Exception:
                pass
    missing_valuation = [d for d in sessions if d not in val_complete]

    # 8. public_pools: free_pool_summary has at least 1 row for day
    pool_complete: set[str] = set()
    if _table_exists(db, "free_pool_summary"):
        for (day,) in db.execute(
            "SELECT DISTINCT trade_date FROM free_pool_summary WHERE trade_date BETWEEN ? AND ?",
            (start, end),
        ):
            pool_complete.add(str(day))
    missing_pools = [d for d in sessions if d not in pool_complete]

    # 9. money_flow: published (market_money_flow_daily(ALL_A) + sina_flow_quality) OR already-verified unpublishable (free_flow_coverage.ready=0)
    flow_checked: set[str] = set()
    if _table_exists(db, "market_money_flow_daily"):
        mkt_days = {
            str(r[0]) for r in db.execute(
                "SELECT DISTINCT trade_date FROM market_money_flow_daily "
                "WHERE scope_id='ALL_A' AND trade_date BETWEEN ? AND ?",
                (start, end),
            )
        }
        if _table_exists(db, "sina_flow_quality"):
            qual_days = {
                str(r[0]) for r in db.execute(
                    "SELECT DISTINCT trade_date FROM sina_flow_quality WHERE trade_date BETWEEN ? AND ?",
                    (start, end),
                )
            }
            flow_checked.update(mkt_days & qual_days)
        else:
            flow_checked.update(mkt_days)
    if _table_exists(db, "free_flow_coverage"):
        cols = {r[1] for r in db.execute("PRAGMA table_info(free_flow_coverage)").fetchall()}
        if "ready" in cols:
            for (day,) in db.execute(
                "SELECT DISTINCT trade_date FROM free_flow_coverage "
                "WHERE trade_date BETWEEN ? AND ? AND ready=0",
                (start, end),
            ):
                flow_checked.add(str(day))
        else:
            for (day,) in db.execute(
                "SELECT DISTINCT trade_date FROM free_flow_coverage WHERE trade_date BETWEEN ? AND ?",
                (start, end),
            ):
                flow_checked.add(str(day))
    missing_flow = [d for d in sessions if d in session_set and d not in flow_checked]

    return {
        "market_daily": missing_market,
        "index_daily": missing_index,
        "breadth": missing_breadth,
        "connect": missing_connect,
        "margin_flow": missing_margin_flow,
        "margin_balance": missing_margin_balance,
        "index_valuation": missing_valuation,
        "public_pools": missing_pools,
        "money_flow": missing_flow,
    }


def _sina_page_size(missing_days: list[str], end_day: str) -> int:
    """Use small page size num=30 for recent small increments (<= 20 missing days)."""
    if not missing_days:
        return 0
    if len(missing_days) <= 20:
        span_days = (date.fromisoformat(end_day) - date.fromisoformat(missing_days[0])).days
        if span_days <= 45:
            return 30
    return 3000


def _checkpoint_path(db_path: Path) -> Path:
    return db_path.parent / ".vra-sync" / "range-checkpoint.json"


def _save_checkpoint(db_path: Path, state: dict[str, Any]) -> None:
    cp = _checkpoint_path(db_path)
    cp.parent.mkdir(parents=True, exist_ok=True)
    atomic_bytes(cp, json.dumps(state, ensure_ascii=False, indent=2).encode("utf-8"), durable=True)


def _load_checkpoint(db_path: Path) -> dict[str, Any] | None:
    cp = _checkpoint_path(db_path)
    if not cp.is_file():
        return None
    try:
        return json.loads(cp.read_text(encoding="utf-8"))
    except Exception:
        return None


def _ensure_calendar_range(db: sqlite3.Connection, start: str, end: str) -> dict[str, Any]:
    """Ensure calendar_day covers [start, end] using exchange_calendars (local, zero network)."""
    existing_row = db.execute(
        "SELECT min(day), max(day), count(*) FROM calendar_day "
        "WHERE calendar_code='SSE' AND session IN ('full','half') AND day BETWEEN ? AND ?",
        (start, end),
    ).fetchone()
    mainland, hk, half = calendar_dates(end)
    expected = [d for d in sorted(mainland) if start <= d <= end]
    if existing_row and existing_row[2] == len(expected) and len(expected) > 0:
        return {"status": "skipped", "missing": 0, "written": 0, "fetches": 0, "note": "skipped (0 missing)"}
    seed(db, {}, {k: [] for k in CHANNELS}, (mainland, hk, half), end, set(expected))
    return {"status": "ok", "missing": len(expected) - int(existing_row[2] or 0), "written": len(expected), "fetches": 0}


def _sync_index_daily(db: sqlite3.Connection, missing: list[str], start: str, end: str, storage: str) -> dict[str, Any]:
    if not missing:
        return {"status": "skipped", "missing": 0, "written": 0, "fetches": 0, "note": "skipped (0 missing)"}
    missing_set = set(missing)
    fetch_start = (date.fromisoformat(missing[0]) - timedelta(days=15)).isoformat()
    mainland = set(_sse_sessions(db, "2014-12-01", end))
    written = 0
    fetches = 0
    for index_id in ("000001.SH", "399001.SZ", "399106.SZ", "899050.BJ"):
        idx_start = max(fetch_start, BSE_INDEX_START) if index_id == "899050.BJ" else fetch_start
        if idx_start > missing[-1]:
            continue
        rows, record = index_series(index_id, idx_start, missing[-1])
        fetches += 1
        source_id = snapshot(db, record)
        with db:
            for day, (opening, high, low, close) in sorted(rows.items()):
                if day not in missing_set:
                    continue
                prev = preceding_session(day, dates=mainland)
                previous_close = rows[prev][3] if prev in rows else None
                backfill = index_id == "899050.BJ" and day < BSE_INDEX_PUBLISHED
                if backfill:
                    opening = high = low = None
                db.execute(
                    "INSERT INTO index_daily VALUES(?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(index_id,trade_date) DO UPDATE SET open_points=excluded.open_points, "
                    "high_points=excluded.high_points,low_points=excluded.low_points, "
                    "close_points=excluded.close_points,previous_close_points=excluded.previous_close_points, "
                    "history_type=excluded.history_type,snapshot_id=excluded.snapshot_id "
                    "WHERE excluded.history_type<>'official_backfill' OR NOT EXISTS ("
                    "SELECT 1 FROM source_snapshot WHERE snapshot_id=index_daily.snapshot_id AND provider=?)",
                    (
                        index_id, day, opening, high, low, close, previous_close,
                        "official_backfill" if backfill else "published", source_id, BSE_BACKFILL_PROVIDER,
                    ),
                )
                written += 1
    return {"status": "ok", "missing": len(missing), "written": written, "fetches": fetches}


def _sync_market_daily(db: sqlite3.Connection, missing: list[str], start: str, end: str, storage: str) -> dict[str, Any]:
    if not missing:
        return {"status": "skipped", "missing": 0, "written": 0, "fetches": 0, "note": "skipped (0 missing)"}
    jobs = [
        (exchange, day)
        for day in missing
        for exchange in (("SSE", "SZSE", "BSE") if day >= BSE_START else ("SSE", "SZSE"))
    ]
    results = []
    errors: list[str] = []
    fetches = 0
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = {pool.submit(market_day, item): item for item in jobs}
        for fut in as_completed(futs):
            ex, day = futs[fut]
            fetches += 1
            try:
                item, rows, record, err = fut.result()
                results.append((item, rows, record, err))
                if err:
                    errors.append(f"{ex} {day}: {err}")
            except Exception as exc:
                err = str(exc) or type(exc).__name__
                errors.append(f"{ex} {day}: {err}")
                results.append(((ex, day), {}, None, err))
    with db:
        save_market_results(db, results)
    written = sum(len(rows) for _, rows, _, _ in results)
    status = "ok" if not errors else ("partial" if written > 0 else "failed")
    return {"status": status, "missing": len(missing), "written": written, "fetches": fetches, "errors": errors[:5]}


def _sync_connect(db: sqlite3.Connection, missing: list[str], start: str, end: str, storage: str) -> dict[str, Any]:
    if not missing:
        return {"status": "skipped", "missing": 0, "written": 0, "fetches": 0, "note": "skipped (0 missing)"}
    missing_set = set(missing)
    written = 0
    fetches = 0
    for channel in CHANNELS:
        values = connect_series(channel)
        fetches += 1
        with db:
            for row, record in values:
                if len(row) >= 2 and row[1] in missing_set:
                    db.execute(
                        "INSERT INTO connect_daily VALUES(?,?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(channel,trade_date,product_scope,currency) DO UPDATE SET "
                        "buy_minor=excluded.buy_minor,sell_minor=excluded.sell_minor, "
                        "turnover_minor=excluded.turnover_minor,buy_sell_status=excluded.buy_sell_status, "
                        "snapshot_id=excluded.snapshot_id WHERE excluded.buy_sell_status<>'missing' "
                        "OR connect_daily.buy_sell_status<>'available'",
                        (*row, snapshot(db, record)),
                    )
                    written += 1
    return {"status": "ok", "missing": len(missing), "written": written, "fetches": fetches}


def _sync_margin_flow(db: sqlite3.Connection, missing: list[str], start: str, end: str, storage: str) -> dict[str, Any]:
    if not missing:
        return {"status": "skipped", "missing": 0, "written": 0, "fetches": 0, "note": "skipped (0 missing)"}
    from .money_flow import financing
    financing(db, missing[0], missing[-1], True)
    db.commit()
    return {"status": "ok", "missing": len(missing), "fetches": 1}


def _days_missing_treasury(db_path: Path, candidate_days: list[str]) -> list[str]:
    if not candidate_days:
        return []
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as ro:
        if not _table_exists(ro, "vra_review_close"):
            return list(candidate_days)
        have_bond: set[str] = set()
        for day, raw in ro.execute(
            "SELECT trade_date, payload FROM vra_review_close "
            "WHERE kind='index_valuation' AND trade_date BETWEEN ? AND ?",
            (candidate_days[0], candidate_days[-1]),
        ):
            try:
                p = decode_payload_json(raw) or {}
                if p.get("treasury_10y_percent") is not None:
                    have_bond.add(str(day))
            except Exception:
                pass
    return [d for d in candidate_days if d not in have_bond]


def _sync_margin_and_valuation(
    db_path: Path,
    missing_margin: list[str],
    missing_val: list[str],
    start: str,
    end: str,
    storage: str,
) -> dict[str, Any]:
    evidence_mode = "hash_only" if storage == "compact" else "full_archive"
    if not missing_margin and not missing_val:
        return {
            "margin_balance": {"status": "skipped", "missing": 0, "fetches": 0, "note": "skipped (0 missing)"},
            "index_valuation": {"status": "skipped", "missing": 0, "fetches": 0, "note": "skipped (0 missing)"},
        }

    missing_bond = _days_missing_treasury(db_path, missing_val)
    need_backfill_days = sorted(set(missing_margin) | set(missing_bond))

    bf: dict[str, Any] = {}
    bf_ran = False
    if need_backfill_days:
        bf = margin_valuation.backfill(db_path, need_backfill_days[0], need_backfill_days[-1])
        bf_ran = True

    perf: dict[str, Any] = {"written": 0, "fetches": 0}
    if missing_val:
        perf = margin_valuation.backfill_csindex_perf(
            db_path, missing_val[0], missing_val[-1], evidence_mode=evidence_mode
        )

    out: dict[str, Any] = {}
    out["margin_balance"] = {
        "status": "skipped" if not missing_margin else "ok",
        "missing": len(missing_margin),
        "written": bf.get("margin", {}).get("written", 0) if bf_ran else 0,
        "fetches": 1 if (bf_ran and missing_margin) else 0,
    }
    out["index_valuation"] = {
        "status": "skipped" if not missing_val else "ok",
        "missing": len(missing_val),
        "written": (bf.get("valuation", {}).get("written", 0) if bf_ran else 0) + int(perf.get("written", 0)),
        "perf_written": int(perf.get("written", 0)),
        "fetches": (1 if (bf_ran and missing_bond) else 0) + int(perf.get("fetches", 0)),
    }
    return out


def _sync_public_pools(db: sqlite3.Connection, db_path: Path, missing: list[str], storage: str) -> dict[str, Any]:
    ensure_free_pool_summary_schema(db)
    if not missing:
        return {"status": "skipped", "missing": 0, "fetches": 0, "note": "skipped (0 missing)"}
    pools_file = db_path.parent / "free-pools.sqlite"
    if pools_file.is_file():
        res = backfill_pool_summary_fields(db, pools_file)
        return {"status": "ok", "missing": len(missing), "updated": res["updated"], "fetches": 0}
    return {"status": "skipped", "missing": len(missing), "fetches": 0, "note": "no local free-pools.sqlite"}


def _sync_money_flow(
    db: sqlite3.Connection,
    db_path: Path,
    missing: list[str],
    end_day: str,
    storage: str,
    *,
    refresh_fn=None,
) -> dict[str, Any]:
    if not missing:
        return {"status": "skipped", "missing": 0, "fetches": 0, "sina_num": 0, "note": "skipped (0 missing)"}
    sina_num = _sina_page_size(missing, end_day)
    if refresh_fn is None:
        from .money_flow import refresh as refresh_fn
    refresh_fn(db, missing[0], missing[-1], rolling=(sina_num == 30))
    synced_days = [
        str(r[0]) for r in db.execute(
            "SELECT DISTINCT trade_date FROM stock_money_flow_daily "
            "WHERE trade_date BETWEEN ? AND ? ORDER BY trade_date",
            (missing[0], missing[-1]),
        ).fetchall()
    ]
    sec_res = build_sector_daily_stats(db, synced_days)
    db.commit()
    published_caches = 0
    if synced_days:
        from .review_facts import ensure_revision_triggers, publish_flow_day, publish_history_flow_day
        ensure_revision_triggers(db_path)
        for day in synced_days:
            publish_flow_day(db_path, day)
            publish_history_flow_day(db_path, day)
            published_caches += 1
    prune_res = prune_cold_stock_flow(db, keep_days=5) if storage == "compact" else None
    return {
        "status": "ok",
        "missing": len(missing),
        "fetches": 1,
        "sina_num": sina_num,
        "sector_rows": sec_res["rows"],
        "published_caches": published_caches,
        "pruned_days": prune_res["pruned_days"] if prune_res else [],
    }


def run_range_sync(
    *,
    years: int,
    storage: str = "compact",
    channel: str = "all",
    db_path: Path | None = None,
    end_day: str | None = None,
    handlers: dict[str, Callable[..., dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Execute 1..10Y incremental range sync with strict zero-duplicate-fetch deduplication."""
    years = validate_years(years)
    storage = validate_storage(storage)
    channel = validate_channel(channel)

    target_db = (db_path or (ROOT / "data/market.sqlite")).resolve()
    if not target_db.exists():
        target_db.parent.mkdir(parents=True, exist_ok=True)
        with closing(connect_db(target_db)) as init_db:
            init_db.executescript(Path(__file__).with_name("supplemental.sql").read_text())

    if end_day is None:
        end_day, _ = bootstrap.last_closed()
    start_day = compute_range_start(end_day, years)

    started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    custom = handlers or {}
    results: dict[str, Any] = {}
    errors: dict[str, str] = {}
    completed_families: list[str] = []

    def checkpoint() -> None:
        _save_checkpoint(target_db, {
            "years": years,
            "storage": storage,
            "channel": channel,
            "start": start_day,
            "end": end_day,
            "started_at": started_at,
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "completed_families": completed_families,
            "results": results,
            "errors": errors,
        })

    with closing(connect_db(target_db)) as db:
        ensure_compact_tables(db)
        ensure_free_pool_summary_schema(db)

        # Step 1: Ensure calendar covers [start_day, end_day]
        if channel in ("fast", "all"):
            if "calendar" in custom:
                results["calendar"] = custom["calendar"](db, start_day, end_day)
            else:
                results["calendar"] = _ensure_calendar_range(db, start_day, end_day)
            completed_families.append("calendar")
            checkpoint()

        # Step 2: Compute exact per-family missing sessions
        missing = compute_missing_sessions(db, start_day, end_day)

        def run_family(name: str, fn: Callable[[], dict[str, Any]]) -> None:
            fam_missing = missing.get(name, [])
            if not fam_missing:
                results[name] = {"status": "skipped", "missing": 0, "fetches": 0, "note": "skipped (0 missing)"}
                completed_families.append(name)
                checkpoint()
                return
            try:
                results[name] = fn()
                completed_families.append(name)
            except Exception as exc:
                err = str(exc) or type(exc).__name__
                errors[name] = err
                results[name] = {"status": "failed", "missing": len(fam_missing), "fetches": 0, "error": err}
            checkpoint()

        if channel in ("fast", "all"):
            run_family("index_daily", lambda: (
                custom["index_daily"](db, missing["index_daily"], start_day, end_day, storage)
                if "index_daily" in custom
                else _sync_index_daily(db, missing["index_daily"], start_day, end_day, storage)
            ))
            run_family("market_daily", lambda: (
                custom["market_daily"](db, missing["market_daily"], start_day, end_day, storage)
                if "market_daily" in custom
                else _sync_market_daily(db, missing["market_daily"], start_day, end_day, storage)
            ))
            run_family("breadth", lambda: (
                custom["breadth"](db, missing["breadth"], start_day, end_day, storage)
                if "breadth" in custom
                else {"status": "skipped", "missing": len(missing["breadth"]), "fetches": 0, "note": "deferred to daily_breadth"}
            ))
            run_family("connect", lambda: (
                custom["connect"](db, missing["connect"], start_day, end_day, storage)
                if "connect" in custom
                else _sync_connect(db, missing["connect"], start_day, end_day, storage)
            ))
            run_family("margin_flow", lambda: (
                custom["margin_flow"](db, missing["margin_flow"], start_day, end_day, storage)
                if "margin_flow" in custom
                else _sync_margin_flow(db, missing["margin_flow"], start_day, end_day, storage)
            ))

            # margin_balance + index_valuation
            if "margin_balance" in custom:
                run_family("margin_balance", lambda: custom["margin_balance"](db, missing["margin_balance"], start_day, end_day, storage))
                run_family("index_valuation", lambda: (
                    custom["index_valuation"](db, missing["index_valuation"], start_day, end_day, storage)
                    if "index_valuation" in custom
                    else margin_valuation.backfill_csindex_perf(
                        target_db, start_day, end_day,
                        evidence_mode="hash_only" if storage == "compact" else "full_archive",
                    )
                ))
            else:
                if not missing["margin_balance"] and not missing["index_valuation"]:
                    results["margin_balance"] = {"status": "skipped", "missing": 0, "fetches": 0, "note": "skipped (0 missing)"}
                    results["index_valuation"] = {"status": "skipped", "missing": 0, "fetches": 0, "note": "skipped (0 missing)"}
                    completed_families.extend(["margin_balance", "index_valuation"])
                    checkpoint()
                else:
                    try:
                        db.commit()
                        mv_res = _sync_margin_and_valuation(
                            target_db, missing["margin_balance"], missing["index_valuation"], start_day, end_day, storage
                        )
                        results.update(mv_res)
                        completed_families.extend(["margin_balance", "index_valuation"])
                    except Exception as exc:
                        err = str(exc) or type(exc).__name__
                        errors["margin_valuation"] = err
                        results["margin_balance"] = {"status": "failed", "missing": len(missing["margin_balance"]), "fetches": 0, "error": err}
                        results["index_valuation"] = {"status": "failed", "missing": len(missing["index_valuation"]), "fetches": 0, "error": err}
                    checkpoint()

            run_family("public_pools", lambda: (
                custom["public_pools"](db, missing["public_pools"], start_day, end_day, storage)
                if "public_pools" in custom
                else _sync_public_pools(db, target_db, missing["public_pools"], storage)
            ))

        if channel in ("slow", "all"):
            def _run_slow() -> dict[str, Any]:
                if "money_flow" in custom:
                    sina_num = _sina_page_size(missing["money_flow"], end_day)
                    res = custom["money_flow"](db, missing["money_flow"], start_day, end_day, storage, sina_num)
                    res.setdefault("sina_num", sina_num)
                    return res
                return _sync_money_flow(db, target_db, missing["money_flow"], end_day, storage)

            run_family("money_flow", _run_slow)

    total_fetches = sum(int(r.get("fetches", 0)) for r in results.values() if isinstance(r, dict))
    total_missing = sum(int(r.get("missing", 0)) for r in results.values() if isinstance(r, dict))
    return {
        "ok": len(errors) == 0,
        "db": str(target_db),
        "years": years,
        "storage": storage,
        "channel": channel,
        "start": start_day,
        "end": end_day,
        "total_missing": total_missing,
        "total_fetches": total_fetches,
        "families": results,
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--years", type=int, required=True, choices=VALID_YEARS, help="回溯年数 1..10")
    parser.add_argument("--storage", choices=VALID_STORAGE, default="compact", help="存储模式 compact|full")
    parser.add_argument("--channel", choices=VALID_CHANNELS, default="all", help="同步通道 fast|slow|all")
    parser.add_argument("--db", type=Path, default=None, help="market.sqlite 路径（默认 VRA_MARKET_ROOT/data/market.sqlite）")
    parser.add_argument("--end", type=str, default=None, help="可选结束交易日 YYYY-MM-DD（默认最近已收盘日）")
    args = parser.parse_args(argv)
    try:
        summary = run_range_sync(
            years=args.years,
            storage=args.storage,
            channel=args.channel,
            db_path=args.db,
            end_day=args.end,
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if summary["ok"] else 2
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

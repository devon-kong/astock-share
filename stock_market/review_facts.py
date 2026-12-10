"""Compress locally captured daily shortline snapshots into one small per-day fact row.

The full page/package is deliberately not copied: only counts, ladder summary and
source references are kept in `vra_review_close(kind='shortline_facts')`. Re-running
is idempotent (same payload is skipped) and a missing/incomplete source never
deletes an earlier complete row.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from hashlib import sha256
import json
import sqlite3
import sys
from datetime import date
from pathlib import Path
from typing import Any

KIND = "shortline_facts"
ENDPOINTS = {
    "daily": "cn_shortline_daily",
    "sentiment": "em_limit_up_sentiment",
    "zt": "em_zt_pool",
    "yzt": "em_yzt_pool",
    "dragon": "em_daily_dragon_tiger",
}


def _envelope(path: Path) -> dict[str, Any] | None:
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    payload = raw.get("payload")
    env = payload.get("envelope") if isinstance(payload, dict) else None
    return env if isinstance(env, dict) else None


def _day(env: dict[str, Any]) -> str | None:
    extra = env.get("extra") or {}
    if isinstance(extra, dict) and isinstance(extra.get("date"), str) and len(extra["date"]) == 10:
        return extra["date"]
    result = env.get("result") or {}
    if isinstance(result, dict) and isinstance(result.get("date"), str) and len(result["date"]) == 10:
        return result["date"]
    for ev in env.get("evidence") or []:
        period = ev.get("period") if isinstance(ev, dict) else None
        if isinstance(period, str) and len(period) == 10:
            return period
    return None


def _fields(env: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for ev in env.get("evidence") or []:
        if not isinstance(ev, dict):
            continue
        field, value = ev.get("field"), ev.get("value")
        if isinstance(field, str) and field not in out:
            out[field] = value
    return out


def _periods_ok(env: dict[str, Any], day: str) -> bool:
    periods = {ev.get("period") for ev in env.get("evidence") or [] if isinstance(ev, dict) and ev.get("period")}
    return not periods or periods == {day}


def _latest(snapshot_dir: Path, day: str) -> dict[str, tuple[dict[str, Any], Path]]:
    chosen: dict[str, tuple[str, dict[str, Any], Path]] = {}
    for path in sorted(snapshot_dir.glob("*.json")):
        env = _envelope(path)
        if not env or env.get("status") != "ok" or _day(env) != day:
            continue
        endpoint = env.get("script") or env.get("endpoint")
        if not isinstance(endpoint, str):
            continue
        key = next((k for k, v in ENDPOINTS.items() if endpoint == v), None)
        if key is None:
            continue
        stamp = env.get("fetched_at") or ""
        if key not in chosen or stamp > chosen[key][0]:
            chosen[key] = (stamp, env, path)
    return {k: (v[1], v[2]) for k, v in chosen.items()}


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _pool_changes(env: dict[str, Any]) -> list[float]:
    values: list[float] = []
    for ev in env.get("evidence") or []:
        if not isinstance(ev, dict) or ev.get("field") != "pool_change_pct":
            continue
        n = _num(ev.get("value"))
        if n is not None:
            values.append(n)
    return values


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 6) if values else None


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    return round(ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2, 6)


def _boards(env: dict[str, Any]) -> dict[str, int]:
    counts: dict[int, int] = {}
    for ev in env.get("evidence") or []:
        if not isinstance(ev, dict) or ev.get("field") != "pool_limit_days":
            continue
        value = ev.get("value")
        if isinstance(value, str):
            value = value.split()[0]
        n = _int(value)
        if n is not None and n > 0:
            counts[n] = counts.get(n, 0) + 1
    return {str(k): counts[k] for k in sorted(counts)}


def build(snapshot_dir: Path, day: str) -> dict[str, Any]:
    selected = _latest(snapshot_dir, day)
    for key, (env, _) in selected.items():
        if not _periods_ok(env, day):
            raise ValueError(f"{day}: {key} 快照含非同日 evidence")
    daily = selected.get("daily", (None, None))[0]
    if daily is None:
        raise ValueError(f"{day}: 没有 cn_shortline_daily 同日快照")
    f = _fields(daily)
    limit_up = _int(f.get("limit_up_count"))
    highest = _int(f.get("ladder_highest"))
    broken_rate = _num(f.get("broken_rate"))
    if limit_up is None or highest is None or broken_rate is None:
        raise ValueError(f"{day}: 每日情绪读数缺少涨停/最高板/炸板率")
    sent = _fields(selected.get("sentiment", (None, None))[0] or {})
    broken = _int(sent.get("break_board_count"))
    limit_down = _int(sent.get("limit_down_count"))
    if broken is None or limit_down is None:
        raise ValueError(f"{day}: 缺少涨停/炸板/跌停三池计数，不能从炸板率倒推")
    zt_env = selected.get("zt", (None, None))[0]
    boards = _boards(zt_env) if zt_env else {}
    if zt_env is not None:
        zt_count = _int(_fields(zt_env).get("limit_up_pool_count"))
        if zt_count is not None and zt_count != limit_up:
            raise ValueError(f"{day}: 涨停池 {zt_count} 与情绪读数 {limit_up} 不一致")
        if boards and sum(boards.values()) != limit_up:
            raise ValueError(f"{day}: 连板分布 {sum(boards.values())} 与涨停池 {limit_up} 不一致")
    yzt_env = selected.get("yzt", (None, None))[0]
    yzt_count = _int(_fields(yzt_env).get("yesterday_limit_up_pool_count")) if yzt_env else None
    sample = _int(f.get("money_effect_sample"))
    if yzt_count is not None and sample is not None and yzt_count != sample:
        raise ValueError(f"{day}: 昨日涨停池 {yzt_count} 与赚钱效应样本 {sample} 不一致")
    yzt_values = _pool_changes(yzt_env) if yzt_env else []
    if yzt_values and sample is not None and len(yzt_values) != sample:
        raise ValueError(f"{day}: 昨日涨停逐股涨跌 {len(yzt_values)} 与样本 {sample} 不一致")
    dragon_env = selected.get("dragon", (None, None))[0]
    dragon_fields = _fields(dragon_env) if dragon_env else {}
    dragon_refs = sorted({ev.get("raw_ref") for ev in (dragon_env or {}).get("evidence") or []
                          if isinstance(ev, dict) and ev.get("raw_ref")})
    sources = []
    for key, (env, path) in selected.items():
        raw_refs = sorted({ev.get("raw_ref") for ev in env.get("evidence") or [] if isinstance(ev, dict) and ev.get("raw_ref")})
        sources.append({"kind": key, "endpoint": env.get("script"), "fetched_at": env.get("fetched_at"),
                        "raw_refs": raw_refs, "snapshot": path.name})
    payload = {
        "schema": 1,
        "date": day,
        "source": "eastmoney+calc",
        "fetched_at": max((str(s.get("fetched_at") or "") for s in sources), default=""),
        "limit_up": limit_up,
        "limit_down": limit_down,
        "broken": broken,
        "broken_rate": broken_rate,
        "seal_rate": round(1 - broken_rate, 6),
        "highest_board": highest,
        "boards": boards,
        "money_effect_sample": len(yzt_values) if yzt_values else sample,
        "money_effect_avg_ret": _mean(yzt_values),
        "money_effect_median_ret": _median(yzt_values) if yzt_values else _num(f.get("money_effect_median_ret")),
        "deep_loss5": _int(f.get("loss_deep5_count")),
        "promotion_base": _int(f.get("promotion_base")),
        "promotion_promoted": _int(f.get("promotion_promoted")),
        "promotion_rate": _num(f.get("promotion_rate")),
        "dragon_rows": _int(dragon_fields.get("dragon_tiger_market_count")),
        "dragon_stocks": _int(dragon_fields.get("dragon_tiger_market_stocks")),
        "dragon_detail_pointer": dragon_refs[0] if dragon_refs else None,
        "dragon_detail_available": bool(dragon_refs),
        "sources": sources,
    }
    payload["digest"] = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return payload




def build_close_json(path: Path, day: str) -> dict[str, Any]:
    """Compact facts from the one-day ``shortline/review-close.json`` package."""
    raw = json.loads(path.read_text())
    if raw.get("version") != 1 or raw.get("day") != day or not isinstance(raw.get("page"), dict):
        raise ValueError(f"{day}: 收盘包版本/日期不符")
    blocks = {b.get("id"): b for b in raw["page"].get("blocks") or [] if isinstance(b, dict)}
    for key in ("sentiment", "zt_pool", "yzt", "dragon"):
        block = blocks.get(key)
        if block and block.get("status") not in ("ok", "partial"):
            raise ValueError(f"{day}: {key} 块状态为 {block.get('status')}，不能作为完整来源")
    for key in ("sentiment", "zt_pool", "yzt"):
        block = blocks.get(key)
        if block and not _periods_ok(block.get("envelope") or {}, day):
            raise ValueError(f"{day}: {key} 块含非同日 evidence")
    zt_extra = (blocks.get("zt_pool") or {}).get("envelope", {}).get("extra") or {}
    if zt_extra.get("date") not in (None, day):
        raise ValueError(f"{day}: 涨停池 extra.date={zt_extra.get('date')} 与收盘包日期不符")
    sent = _fields(blocks.get("sentiment", {}).get("envelope") or {})
    zt = blocks.get("zt_pool") or {}
    zt_fields = _fields(zt.get("envelope") or {})
    limit_up, broken, limit_down = _int(sent.get("limit_up_count")), _int(sent.get("break_board_count")), _int(sent.get("limit_down_count"))
    if limit_up is None or broken is None or limit_down is None:
        raise ValueError(f"{day}: 收盘包缺少涨停/炸板/跌停计数")
    if _int(zt_fields.get("limit_up_pool_count")) not in (None, limit_up):
        raise ValueError(f"{day}: 收盘包涨停池与计数不一致")
    yzt = blocks.get("yzt") or {}
    yzt_values = _pool_changes(yzt.get("envelope") or {})
    dragon = _fields((blocks.get("dragon") or {}).get("envelope") or {})
    dragon_status = (blocks.get("dragon") or {}).get("status")
    dragon_rows = _int(dragon.get("dragon_tiger_market_count"))
    dragon_stocks = _int(dragon.get("dragon_tiger_market_stocks"))
    if dragon_status == "partial" and not dragon_rows:
        dragon_rows = dragon_stocks = None
    boards = _boards(zt.get("envelope") or {})
    if boards and sum(boards.values()) != limit_up:
        raise ValueError(f"{day}: 收盘包连板分布 {sum(boards.values())} 与涨停池 {limit_up} 不一致")
    payload = {
        "schema": 1, "date": day, "source": "eastmoney+calc", "fetched_at": str(raw.get("saved_at") or ""),
        "limit_up": limit_up, "limit_down": limit_down, "broken": broken,
        "broken_rate": round(broken / (limit_up + broken), 6) if limit_up + broken else None,
        "seal_rate": round(limit_up / (limit_up + broken), 6) if limit_up + broken else None,
        "highest_board": max((int(x) for x in boards), default=None),
        "boards": boards,
        "money_effect_sample": len(yzt_values) if yzt_values else None,
        "money_effect_avg_ret": _mean(yzt_values), "money_effect_median_ret": _median(yzt_values), "deep_loss5": None,
        "promotion_base": None, "promotion_promoted": None, "promotion_rate": None,
        "dragon_rows": dragon_rows if dragon_rows else None,
        "dragon_stocks": dragon_stocks if dragon_stocks else None,
        "dragon_detail_pointer": None,
        "dragon_detail_available": False,
        "sources": [{"kind": k, "status": blocks.get(k, {}).get("status"), "fetched_at": (blocks.get(k, {}).get("envelope") or {}).get("fetched_at")}
                    for k in ("sentiment", "zt_pool", "yzt", "dragon") if k in blocks],
    }
    payload["digest"] = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return payload

def ensure_revision_triggers(db_path: Path) -> None:
    """Monotonic per-day revision for every stock/quality row mutation."""
    db = sqlite3.connect(db_path)
    try:
        db.execute("CREATE TABLE IF NOT EXISTS review_fact_revision (trade_date TEXT PRIMARY KEY, version INTEGER NOT NULL) WITHOUT ROWID")
        for table in ("stock_money_flow_daily", "sina_flow_quality"):
            for op, row in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD")):
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS review_fact_revision_{table}_{op.lower()}
                    AFTER {op} ON {table} BEGIN
                    INSERT INTO review_fact_revision(trade_date,version) VALUES({row}.trade_date,1)
                    ON CONFLICT(trade_date) DO UPDATE SET version=version+1;
                    END""")
            # A row moved between dates must invalidate BOTH the old and new
            # day; NEW-only triggers leave the old day's cache looking current.
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS review_fact_revision_{table}_update_old
                AFTER UPDATE OF trade_date ON {table} WHEN OLD.trade_date <> NEW.trade_date BEGIN
                INSERT INTO review_fact_revision(trade_date,version) VALUES(OLD.trade_date,1)
                ON CONFLICT(trade_date) DO UPDATE SET version=version+1;
                END""")
        db.commit()
    finally:
        db.close()


def _db_signature(db_path: Path) -> str:
    st = db_path.stat()
    return f"{st.st_dev}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}"


def build_flow_day(db_path: Path, day: str) -> dict[str, Any]:
    """Narrow per-date width/industry facts derived from audited stock rows."""
    ensure_revision_triggers(db_path)
    db = sqlite3.connect(db_path)
    try:
        # One read transaction covers rows, audit counts, signature and
        # revision. A concurrent revision cannot make the rows and revision
        # come from different snapshots.
        db.execute("BEGIN")
        quality = {row[0]: row[1] for row in db.execute(
            "SELECT scope_id,traded_count FROM sina_flow_quality WHERE trade_date=?", (day,))}
        rows = list(db.execute("""SELECT scope_id,industry,return_pct,
            (super_amount_minor+large_amount_minor+small_amount_minor+retail_amount_minor)/100.0
            FROM stock_money_flow_daily WHERE trade_date=? AND scope_id IN ('SSE_A','SZSE_A','BSE_TOTAL')""", (day,)))
        sig = db.execute("SELECT max(snapshot_id),max(close_snapshot_id),count(*) FROM stock_money_flow_daily WHERE trade_date=?", (day,)).fetchone()
        revision = db.execute("SELECT version FROM review_fact_revision WHERE trade_date=?", (day,)).fetchone()
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise
    finally:
        db.close()
    if not rows:
        raise ValueError(f"{day}: 没有逐股资金行")
    unknown_names = {"", "未分类", "未知", "其它", "其他"}
    returns: dict[str, list[float]] = {}
    industries: dict[str, dict[str, dict[str, Any]]] = {}
    unknown: dict[str, dict[str, Any]] = {}
    combined: list[float] = []
    for scope, industry, rate, amount in rows:
        scope = str(scope); rate = None if rate is None else float(rate)
        if rate is not None:
            returns.setdefault(scope, []).append(rate)
            if scope in ("SSE_A", "SZSE_A"):
                combined.append(rate)
        if scope not in ("SSE_A", "SZSE_A"):
            continue
        name = (industry or "").strip()
        if name in unknown_names:
            u = unknown.setdefault(day, {"count": 0, "amount": 0.0})
            u["count"] += 1
            u["amount"] = None if u["amount"] is None or amount is None else u["amount"] + float(amount)
            continue
        g = industries.setdefault(day, {}).setdefault(name, {"values": [], "count": 0, "amount": 0.0})
        g["count"] += 1
        if rate is not None: g["values"].append(rate)
        g["amount"] = None if g["amount"] is None or amount is None else g["amount"] + float(amount)

    def med(vals: list[float]) -> float | None:
        if not vals: return None
        vals = sorted(vals); mid = len(vals)//2
        return round(vals[mid] if len(vals)%2 else (vals[mid-1]+vals[mid])/2, 9)
    breadth = {}
    valid = []
    for scope in ("SSE_A", "SZSE_A", "BSE_TOTAL"):
        vals = returns.get(scope, [])
        q = quality.get(scope)
        if q is not None and q > 0 and len(vals) <= q and len(vals) * 1000 >= q * 995:
            valid.append(scope)
        if vals:
            m = med(vals)
            if m is not None:
                breadth[scope] = {"covered": len(vals), "median": m,
                    "up": sum(x > 0 for x in vals), "down": sum(x < 0 for x in vals), "flat": sum(x == 0 for x in vals),
                    "above3": sum(x > 3 for x in vals), "below3": sum(x < -3 for x in vals)}
    items = []
    for name, g in industries.get(day, {}).items():
        vals = g["values"]
        items.append({"industry": name, "stock_count": g["count"],
                      "ew_day_pct": round(sum(vals)/len(vals), 9) if vals else None,
                      "amount": g["amount"]})
    u = unknown.get(day, {"count": 0, "amount": 0.0})
    both = "SSE_A" in valid and "SZSE_A" in valid
    return {"schema": 1, "date": day, "db_stat": _db_signature(db_path),
            "data_sig": [sig[0], sig[1], sig[2]], "revision": revision[0] if revision else 0,
            "breadth": breadth, "industries": items,
            "combinedMedian": med(combined) if both else None,
            "auditedScopes": sorted(quality), "validScopes": valid,
            "unknownCount": u["count"], "unknownAmount": u["amount"]}


_HISTORY_SCOPES = {"ALL": None, "SSE": "SSE_A", "SZSE": "SZSE_A", "BSE": "BSE_TOTAL"}
_HISTORY_UNKNOWN = {"", "未分类", "未知", "其它", "其他"}


def _h_bucket(rate: float) -> int:
    if rate == 0: return 0
    return min(10, int((rate + 0.999999999) // 1)) if rate > 0 else -min(10, int((-rate + 0.999999999) // 1))


def _h_round(v):
    return None if v is None else round(v, 9)


def build_history_flow_day(db_path: Path, day: str) -> dict[str, Any]:
    """Write-side 4-market summaries for historyFlows.

    Only codes/amounts/returns and aggregate buckets are stored; display names
    are resolved at read time so a name source change does not require copying
    pool rows into every day.
    """
    ensure_revision_triggers(db_path)
    db = sqlite3.connect(db_path)
    try:
        db.execute("BEGIN")
        try:
            quality_rows = list(db.execute("SELECT scope_id,traded_count,price_differences,same_day_sides FROM sina_flow_quality WHERE trade_date=?", (day,)))
        except sqlite3.OperationalError:
            quality_rows = [(*row, None, None) for row in db.execute("SELECT scope_id,traded_count FROM sina_flow_quality WHERE trade_date=?", (day,))]
        stock_cols = {row[1] for row in db.execute("PRAGMA table_info(stock_money_flow_daily)")}
        net_expr = "net_minor" if "net_minor" in stock_cols else "NULL"
        large_expr = "(super_net_minor+large_net_minor)" if {"super_net_minor","large_net_minor"} <= stock_cols else "NULL"
        amount_expr = ("(super_amount_minor+large_amount_minor+small_amount_minor+retail_amount_minor)/100.0"
                       if {"super_amount_minor","large_amount_minor","small_amount_minor","retail_amount_minor"} <= stock_cols else "NULL")
        rows = list(db.execute(f"""SELECT symbol,scope_id,industry,return_pct,{net_expr}, {large_expr}, {amount_expr}
            FROM stock_money_flow_daily WHERE trade_date=?""", (day,)))
        sig = db.execute("SELECT count(*) FROM stock_money_flow_daily WHERE trade_date=?", (day,)).fetchone()
        revision = db.execute("SELECT version FROM review_fact_revision WHERE trade_date=?", (day,)).fetchone()
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK"); raise
    finally:
        db.close()
    if not rows:
        raise ValueError(f"{day}: 没有逐股资金行")
    quality = {str(r[0]): r[1] for r in quality_rows}
    quality_full = {str(r[0]): r for r in quality_rows}
    markets: dict[str, Any] = {}
    for market, scope in _HISTORY_SCOPES.items():
        subset = [r for r in rows if scope is None or str(r[1]) == scope]
        if not subset: continue
        stats: dict[str, dict[str, int]] = {}
        buckets = {k: 0 for k in range(-11, 12)}
        covered = unknown_rates = 0
        named: dict[str, dict[str, Any]] = {}
        unknown = {"count": 0, "amount": 0.0}
        total_amount = 0.0
        total_missing = False
        for symbol, sc, industry, rate, net, large, amount in subset:
            sc = str(sc)
            st = stats.setdefault(sc, {"covered": 0, "total": 0})
            st["total"] += 1
            a = None if amount is None else float(amount)
            if a is None: total_missing = True
            else: total_amount += a
            if rate is None:
                unknown_rates += 1
            else:
                covered += 1; st["covered"] += 1
                buckets[_h_bucket(float(rate))] += 1
            name = (industry or "").strip()
            if name in _HISTORY_UNKNOWN:
                unknown["count"] += 1
                unknown["amount"] = None if unknown["amount"] is None or a is None else unknown["amount"] + a
                continue
            g = named.setdefault(name, {"count": 0, "total": 0.0, "large": 0.0, "amount": 0.0,
                                        "total_missing": False, "large_missing": False, "amount_missing": False,
                                        "returns": []})
            g["count"] += 1
            if net is None: g["total_missing"] = True
            else: g["total"] += float(net) / 100
            if large is None: g["large_missing"] = True
            else: g["large"] += float(large) / 100
            if a is None: g["amount_missing"] = True
            else: g["amount"] += a
            if rate is not None: g["returns"].append(float(rate))
        valid = []
        for sc, st in stats.items():
            q = quality.get(sc)
            if q is not None and q > 0 and st["covered"] <= q and st["covered"] * 1000 >= q * 995:
                valid.append(sc)
        required = sorted(stats)
        return_valid = bool(required) and all(sc in valid for sc in required)
        groups = []
        for name, g in named.items():
            groups.append({"industry": name, "stock_count": g["count"],
                "total_net": None if g["total_missing"] else _h_round(g["total"]),
                "large_net": None if g["large_missing"] else _h_round(g["large"]),
                "amount": None if g["amount_missing"] else _h_round(g["amount"]),
                "ew_day_pct": _h_round(sum(g["returns"]) / len(g["returns"])) if return_valid and g["returns"] else None})
        named_amounts = [g["amount"] for g in groups]
        classified = None if any(v is None for v in named_amounts) else _h_round(sum(named_amounts))
        amount = None if total_missing else _h_round(total_amount)
        top = sorted([r for r in subset if r[6] is not None], key=lambda r: (-float(r[6]), str(r[0])))[:20]
        top_rows = [{"symbol": str(r[0]), "amount": _h_round(float(r[6])),
                     "return_pct": (_h_round(float(r[3])) if r[3] is not None and str(r[1]) in valid else None),
                     "industry": (None if not (r[2] or "").strip() or str(r[2]).strip() in _HISTORY_UNKNOWN else str(r[2]).strip())}
                    for r in top]
        inflow = sorted([g for g in groups if g["total_net"] is not None and g["total_net"] > 0],
                        key=lambda g: (-g["total_net"], g["industry"]))[:5]
        outflow = sorted([g for g in groups if g["total_net"] is not None and g["total_net"] < 0],
                         key=lambda g: (g["total_net"], g["industry"]))[:5]
        qrow = quality_full.get(scope or "ALL_A")
        markets[market] = {"schema": 1, "date": day, "market": market, "available": True,
            "stocks": len(subset), "industries": len(groups),
            "unclassified": unknown["count"], "unclassified_amount": None if unknown["count"] and unknown["amount"] is None else (unknown["amount"] if unknown["count"] else None),
            "amount": amount, "classified_amount": classified,
            "valid_scopes": valid, "buckets": [{"key": k, "count": buckets[k]} for k in range(11, -12, -1)],
            "bucket_covered": covered, "bucket_unknown": unknown_rates,
            "bucket_scope": market, "bucket_sample": len(subset), "return_valid": return_valid,
            "net_inflow": inflow, "net_outflow": outflow, "turnover_top": top_rows,
            "quality": {"traded_count": qrow[1], "price_differences": qrow[2], "same_day_sides": qrow[3]} if qrow is not None else None}
    return {"schema": 1, "date": day, "data_sig": [None, None, sig[0] if sig else 0],
            "revision": revision[0] if revision else 0, "markets": markets}


def publish_history_flow_day(db_path: Path, day: str) -> dict[str, Any]:
    last = "revision changed"
    for _attempt in range(2):
        payload = build_history_flow_day(db_path, day)
        body = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        db = sqlite3.connect(db_path)
        try:
            db.execute(f"PRAGMA busy_timeout={os.environ.get('VRA_FACTS_BUSY_TIMEOUT','5000')}")
            db.execute("CREATE TABLE IF NOT EXISTS vra_review_close (trade_date TEXT, kind TEXT, payload TEXT, "
                       "PRIMARY KEY(trade_date,kind)) WITHOUT ROWID")
            db.execute("BEGIN IMMEDIATE")
            now_rev = db.execute("SELECT version FROM review_fact_revision WHERE trade_date=?", (day,)).fetchone()
            now_count = db.execute("SELECT count(*) FROM stock_money_flow_daily WHERE trade_date=?", (day,)).fetchone()
            expected = int(payload.get("revision") or 0)
            expected_count = int((payload.get("data_sig") or [None, None, None])[2] or 0)
            if int(now_rev[0] if now_rev else 0) != expected or int(now_count[0] if now_count else 0) != expected_count:
                db.execute("ROLLBACK"); last = "revision changed"; continue
            old = db.execute("SELECT payload FROM vra_review_close WHERE trade_date=? AND kind='history_flow_day'", (day,)).fetchone()
            if old and old[0] == body:
                db.execute("COMMIT"); return {"date": day, "written": False, "reason": "identical"}
            db.execute("INSERT INTO vra_review_close VALUES (?,?,?) ON CONFLICT(trade_date,kind) DO UPDATE SET payload=excluded.payload",
                       (day, "history_flow_day", body))
            db.execute("COMMIT")
            return {"date": day, "written": True, "bytes": len(body), "digest": sha256(body.encode()).hexdigest()}
        except Exception:
            try: db.execute("ROLLBACK")
            except Exception: pass
            raise
        finally:
            db.close()
    raise RuntimeError(f"{day}: {last}; history facts retry failed")


def publish_flow_day(db_path: Path, day: str) -> dict[str, Any]:
    """Build and publish with a read-snapshot/write-revision check.

    The read transaction can finish just before a writer commits. We therefore
    verify the revision (and row count) again inside BEGIN IMMEDIATE before
    replacing the row; a mismatch rebuilds once from a fresh snapshot.
    """
    last_reason = "revision changed"
    for _attempt in range(2):
        payload = build_flow_day(db_path, day)
        body = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        db = sqlite3.connect(db_path)
        try:
            db.execute(f"PRAGMA busy_timeout={os.environ.get('VRA_FACTS_BUSY_TIMEOUT','5000')}")
            db.execute("CREATE TABLE IF NOT EXISTS vra_review_close (trade_date TEXT, kind TEXT, payload TEXT, "
                       "PRIMARY KEY(trade_date,kind)) WITHOUT ROWID")
            db.execute("BEGIN IMMEDIATE")
            now_rev = db.execute("SELECT version FROM review_fact_revision WHERE trade_date=?", (day,)).fetchone()
            now_count = db.execute("SELECT count(*) FROM stock_money_flow_daily WHERE trade_date=?", (day,)).fetchone()
            expected_rev = int(payload.get("revision") or 0)
            expected_count = int((payload.get("data_sig") or [None, None, None])[2] or 0)
            if int(now_rev[0] if now_rev else 0) != expected_rev or int(now_count[0] if now_count else 0) != expected_count:
                db.execute("ROLLBACK")
                last_reason = "revision changed"
                continue
            old = db.execute("SELECT payload FROM vra_review_close WHERE trade_date=? AND kind='flow_day'", (day,)).fetchone()
            if old and old[0] == body:
                db.execute("COMMIT"); return {"date": day, "written": False, "reason": "identical"}
            db.execute("INSERT INTO vra_review_close VALUES (?,?,?) ON CONFLICT(trade_date,kind) DO UPDATE SET payload=excluded.payload",
                       (day, "flow_day", body))
            db.execute("COMMIT")
            return {"date": day, "written": True, "bytes": len(body), "digest": sha256(body.encode()).hexdigest()}
        except Exception:
            try: db.execute("ROLLBACK")
            except Exception: pass
            raise
        finally:
            db.close()
    raise RuntimeError(f"{day}: {last_reason}; 重试后仍未取得一致快照")

def _merge(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    if old.get("date") != new.get("date"):
        raise ValueError("不能跨日合并事实")
    old_time = str(old.get("fetched_at") or "")
    new_time = str(new.get("fetched_at") or "")
    merged = dict(old)
    # A newer or equal same-day package may fill/update fields; an older package
    # may only fill fields that the existing row never had.
    for key, value in new.items():
        if key in ("digest", "sources", "date", "schema"):
            continue
        if value is None:
            continue
        if key == "boards" and not value:
            continue
        if new_time >= old_time or old.get(key) is None:
            merged[key] = value
    merged["schema"] = max(int(old.get("schema") or 0), int(new.get("schema") or 0))
    merged["source"] = new.get("source") or old.get("source")
    merged["fetched_at"] = max(old_time, new_time)
    sources = {}
    for item in [*(old.get("sources") or []), *(new.get("sources") or [])]:
        if not isinstance(item, dict):
            continue
        key = (item.get("kind"), item.get("endpoint"), item.get("snapshot"))
        previous = sources.get(key)
        if previous is None or str(item.get("fetched_at") or "") >= str(previous.get("fetched_at") or ""):
            sources[key] = item
    merged["sources"] = sorted(sources.values(), key=lambda x: (str(x.get("kind")), str(x.get("fetched_at"))))
    merged["digest"] = hashlib.sha256(json.dumps({k: v for k, v in merged.items() if k != "digest"},
                                                  sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return merged


def publish(db_path: Path, facts: dict[str, Any]) -> dict[str, Any]:
    if facts.get("schema") != 1 or not isinstance(facts.get("date"), str) or len(facts["date"]) != 10:
        raise ValueError("事实 schema/日期无效")
    db = sqlite3.connect(db_path)
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute(f"PRAGMA busy_timeout={os.environ.get('VRA_FACTS_BUSY_TIMEOUT','5000')}")
        db.execute("CREATE TABLE IF NOT EXISTS vra_review_close (trade_date TEXT, kind TEXT, payload TEXT, "
                   "PRIMARY KEY(trade_date,kind)) WITHOUT ROWID")
        db.execute("BEGIN IMMEDIATE")
        old_row = db.execute("SELECT payload FROM vra_review_close WHERE trade_date=? AND kind=?",
                             (facts["date"], KIND)).fetchone()
        old = None
        if old_row:
            old = json.loads(old_row[0])
            if not isinstance(old, dict):
                raise ValueError("已有压缩事实格式无效，拒绝覆盖")
        if old is not None and old.get("date") != facts["date"]:
            raise ValueError("已有压缩事实日期不符，拒绝覆盖")
        merged = facts if old is None else _merge(old, facts)
        body = json.dumps(merged, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        if old is not None and old_row[0] == body:
            db.execute("COMMIT")
            return {"date": facts["date"], "written": False, "reason": "identical"}
        db.execute("INSERT INTO vra_review_close VALUES (?,?,?) ON CONFLICT(trade_date,kind) DO UPDATE SET payload=excluded.payload",
                   (facts["date"], KIND, body))
        db.execute("COMMIT")
        return {"date": facts["date"], "written": True, "bytes": len(body), "digest": merged["digest"],
                "preserved": bool(old and any(old.get(k) is not None and merged.get(k) == old.get(k) for k in old if k not in ("digest", "sources")))}
    except Exception:
        try: db.execute("ROLLBACK")
        except Exception: pass
        raise
    finally:
        db.close()

def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--day", required=True, type=date.fromisoformat)
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--snapshots", type=Path)
    src.add_argument("--close-json", type=Path)
    p.add_argument("--db", required=True, type=Path)
    a = p.parse_args(argv)
    try:
        facts = build_close_json(a.close_json, a.day.isoformat()) if a.close_json else build(a.snapshots, a.day.isoformat())
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 2
    result = publish(a.db, facts)
    flow = publish_flow_day(a.db, a.day.isoformat())
    history = publish_history_flow_day(a.db, a.day.isoformat())
    print(json.dumps({"ok": True, "facts": facts, "publish": result, "flow_day": flow, "history_flow_day": history}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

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
import subprocess
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Any

from .payload_codec import decode_payload_json, decode_payload_text, encode_payload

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
    return build_close_package(raw, day)


def _trusted_block(key: str, block: dict[str, Any], day: str) -> bool:
    env = block.get("envelope") or {}
    if _day(env) != day or not _periods_ok(env, day):
        return False
    if block.get("status") == "ok":
        return True
    if block.get("status") != "partial":
        return False
    extra = env.get("extra") or {}
    if key == "daily":
        return extra.get("settled") is True
    if key in ("zt_pool", "yzt"):
        field = "limit_up_pool_count" if key == "zt_pool" else "yesterday_limit_up_pool_count"
        total = _int(extra.get("rows_total"))
        return total is not None and total > 0 and total == _int(_fields(env).get(field))
    # Partial dragon counts may be zero because the source has not disclosed
    # yet or may reflect an incomplete response. Never publish such counts.
    return False


def build_close_package(raw: dict[str, Any], day: str) -> dict[str, Any]:
    """Each observed module contributes independently, with explicit same-day evidence."""
    blocks = {}
    for block in raw["page"].get("blocks") or []:
        if not isinstance(block, dict):
            continue
        key = block.get("id")
        if key in ("sentiment", "zt_pool", "yzt", "dragon", "daily") and _trusted_block(key, block, day):
            blocks[key] = block
    def envelope(key: str) -> dict[str, Any]:
        return blocks.get(key, {}).get("envelope") or {}

    def count(value: Any) -> int | None:
        n = _num(value)
        return int(n) if n is not None and n >= 0 and n.is_integer() else None

    sent, zt, yzt, dragon, daily = (envelope(k) for k in ("sentiment", "zt_pool", "yzt", "dragon", "daily"))
    sf, zf, yf, df, cf = map(_fields, (sent, zt, yzt, dragon, daily))
    limit_up = count(sf.get("limit_up_count"))
    pool_count = count(zf.get("limit_up_pool_count"))
    if limit_up is None:
        limit_up = pool_count if pool_count is not None else count(cf.get("limit_up_count"))
    broken, limit_down = count(sf.get("break_board_count")), count(sf.get("limit_down_count"))
    boards = _boards(zt)
    if pool_count != limit_up or pool_count is None or sum(boards.values()) != pool_count:
        boards = {}
    highest = max((int(x) for x in boards), default=None)
    if pool_count == 0 and limit_up == 0:
        highest = 0
    if highest is None and count(cf.get("limit_up_count")) == limit_up:
        highest = count(cf.get("ladder_highest"))
    yzt_values = _pool_changes(yzt)
    yzt_count = count(yf.get("yesterday_limit_up_pool_count"))
    daily_sample = count(cf.get("money_effect_sample"))
    sample = yzt_count if yzt_count is not None else daily_sample
    complete_yzt = yzt_count is not None and len(yzt_values) == yzt_count
    denom = limit_up + broken if limit_up is not None and broken is not None else None
    dragon_refs = sorted({ev["raw_ref"] for ev in dragon.get("evidence") or [] if isinstance(ev, dict) and isinstance(ev.get("raw_ref"), str)})
    sources = []
    for key, block in blocks.items():
        env = envelope(key)
        refs = sorted({ev["raw_ref"] for ev in env.get("evidence") or [] if isinstance(ev, dict) and isinstance(ev.get("raw_ref"), str)})
        sources.append({"kind": key, "endpoint": env.get("script"), "status": block.get("status"),
                        "fetched_at": env.get("fetched_at"), "raw_refs": refs, **({"snapshot": block["snapshot"]} if "snapshot" in block else {})})
    payload = {
        "schema": 1, "date": day, "source": "eastmoney+calc", "fetched_at": str(raw.get("saved_at") or ""),
        "limit_up": limit_up, "limit_down": limit_down, "broken": broken,
        "broken_rate": round(broken / denom, 6) if denom and broken is not None else None,
        "seal_rate": round(limit_up / denom, 6) if denom and limit_up is not None else None,
        "highest_board": highest, "boards": boards,
        "money_effect_sample": sample,
        "money_effect_avg_ret": _mean(yzt_values) if complete_yzt else None,
        "money_effect_median_ret": _median(yzt_values) if complete_yzt else (_num(cf.get("money_effect_median_ret")) if daily_sample == sample else None),
        "deep_loss5": count(cf.get("loss_deep5_count")),
        "promotion_base": count(cf.get("promotion_base")), "promotion_promoted": count(cf.get("promotion_promoted")),
        "promotion_rate": _num(cf.get("promotion_rate")),
        "dragon_rows": count(df.get("dragon_tiger_market_count")), "dragon_stocks": count(df.get("dragon_tiger_market_stocks")),
        "dragon_detail_pointer": dragon_refs[0] if dragon_refs else None, "dragon_detail_available": bool(dragon_refs),
        "sources": sources,
    }
    if not any(payload[k] is not None for k in ("limit_up", "limit_down", "broken", "highest_board", "money_effect_sample", "promotion_base", "dragon_rows", "dragon_stocks")):
        raise ValueError(f"{day}: 没有可归档的同日短线读数")
    payload["digest"] = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return payload


def replay_snapshots(snapshot_dir: Path, db_path: Path, through: str, close_json: Path | None = None) -> dict[str, Any]:
    """Replay locally retained, date-verified post-close captures during routine sync."""
    with sqlite3.connect(db_path) as db:
        sessions = {r[0] for r in db.execute("SELECT day FROM calendar_day WHERE calendar_code='SSE' AND session IN ('full','half') AND day<=?", (through,))}
    selected: dict[str, dict[str, dict[str, Any]]] = {}
    aliases = {"zt": "zt_pool", **{k: k for k in ENDPOINTS if k != "zt"}}
    def consider(day: str, block: dict[str, Any], stamp: str) -> None:
        if day not in sessions or not _trusted_block(block["id"], block, day):
            return
        try:
            at = datetime.fromisoformat(stamp)
            if at.tzinfo is None or at.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M") < day + " 15:35":
                return
        except (ValueError, TypeError):
            return
        prev = selected.setdefault(day, {}).get(block["id"])
        if prev is None or stamp >= prev["_stamp"]:
            selected[day][block["id"]] = {**block, "_stamp": stamp}
    for key, endpoint in ENDPOINTS.items():
        for file in snapshot_dir.glob(endpoint + "*.json"):
            env = _envelope(file)
            if env and (env.get("script") or env.get("endpoint")) == endpoint:
                consider(_day(env) or "", {"id": aliases[key], "status": env.get("status"), "envelope": env, "snapshot": file.name}, str(env.get("fetched_at") or ""))
    # Completed captures from an interrupted rolling run are already durable.
    work = db_path.parent / "raw" / "shortline-sync"
    floor = (date.fromisoformat(through) - timedelta(days=29)).isoformat()
    for file in work.glob("*/fetch/*.json"):
        if not floor <= file.parent.parent.name <= through:
            continue
        key = next((k for k, endpoint in ENDPOINTS.items() if file.stem == endpoint), None)
        if key is None:
            continue
        try:
            env = json.loads(file.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(env, dict) or env.get("script") != ENDPOINTS[key]:
            continue
        day = file.parent.parent.name
        prefix = file.parent.parent.relative_to(db_path.parent).as_posix()
        for ev in env.get("evidence") or []:
            if isinstance(ev, dict) and isinstance(ev.get("raw_ref"), str) and ev["raw_ref"].startswith("raw/"):
                ev["raw_ref"] = prefix + "/" + ev["raw_ref"]
        consider(day, {"id": aliases[key], "status": env.get("status"), "envelope": env,
                       "snapshot": file.relative_to(db_path.parent).as_posix()}, str(env.get("fetched_at") or ""))
    skipped = []
    if close_json and close_json.is_file():
        try:
            raw = json.loads(close_json.read_text())
            if raw.get("version") == 1:
                for block in raw.get("page", {}).get("blocks") or []:
                    if block.get("id") in ("sentiment", "zt_pool", "yzt", "dragon"):
                        consider(raw.get("day", ""), block, str(raw.get("saved_at") or ""))
        except (OSError, ValueError, AttributeError) as exc:
            skipped.append(f"收盘包不可读取: {exc}")
    written = 0
    for day, blocks in sorted(selected.items()):
        try:
            facts = build_close_package({"saved_at": max(b["_stamp"] for b in blocks.values()), "page": {"blocks": list(blocks.values())}}, day)
        except ValueError as exc:
            skipped.append(str(exc))
            continue
        written += int(publish(db_path, facts, content_only=True, fill_only=True)["written"])
    return {"days": len(selected), "written": written, "skipped": skipped}


def _missing_endpoints(facts: dict[str, Any]) -> list[str]:
    def missing(*fields: str) -> bool:
        return any(facts.get(k) is None for k in fields)
    result = []
    if missing("promotion_base", "promotion_promoted", "deep_loss5") or (facts.get("money_effect_sample") != 0 and missing("money_effect_median_ret")):
        result.append("daily")
    if missing("limit_up", "limit_down", "broken"):
        result.append("sentiment")
    if missing("highest_board", "limit_up") or (facts.get("limit_up", 0) and not facts.get("boards")):
        result.append("zt")
    if missing("money_effect_sample") or (facts.get("money_effect_sample", 0) and missing("money_effect_avg_ret", "money_effect_median_ret")):
        result.append("yzt")
    if missing("dragon_rows", "dragon_stocks") or (facts.get("dragon_rows", 0) and not facts.get("dragon_detail_pointer")):
        result.append("dragon")
    # The single live close package rolls over. Keep a dated envelope for
    # each pool even if its counts were already saved without durable refs.
    for endpoint, aliases in (("sentiment", {"sentiment"}), ("zt", {"zt", "zt_pool"}), ("yzt", {"yzt"})):
        sources = [r for r in facts.get("sources", []) if isinstance(r, dict) and r.get("kind") in aliases]
        if sources and endpoint not in result and not any(r.get("raw_refs") and r.get("snapshot") for r in sources):
            result.append(endpoint)
    return result


def _capture_endpoint(key: str, day: str, directory: Path) -> dict[str, Any]:
    endpoint = ENDPOINTS[key]
    args = {"trade_date": day} if key == "dragon" else {"date": day if key == "daily" else day.replace("-", "")}
    script = Path(__file__).resolve().parents[1] / ".agents/skills/data-access/scripts/fetch_endpoint.py"
    directory.mkdir(parents=True, exist_ok=True)
    envelope_path = directory / "fetch" / (endpoint + ".json")
    # An interrupted request must never replay a previous envelope as a new success.
    envelope_path.unlink(missing_ok=True)
    proc = subprocess.run([sys.executable, str(script), "--endpoint", endpoint, "--args", json.dumps(args),
                           "--out-dir", str(directory), "--timeout", "20"], capture_output=True, timeout=40)
    if proc.returncode != 0 or not envelope_path.exists():
        raise ValueError(f"{endpoint}: 未返回采集信封 ({proc.returncode})")
    return json.loads(envelope_path.read_text())


def sync_recent(db_path: Path, through: str, *, fetch=_capture_endpoint, limit: int = 2) -> dict[str, Any]:
    """Rotate recent missing sessions across routine refreshes, using registered date-capable endpoints."""
    floor = (date.fromisoformat(through) - timedelta(days=29)).isoformat()
    with sqlite3.connect(db_path) as db:
        sessions = [r[0] for r in db.execute("SELECT day FROM calendar_day WHERE calendar_code='SSE' AND session IN ('full','half') AND day BETWEEN ? AND ? ORDER BY day", (floor, through))]
        exists = db.execute("SELECT 1 FROM sqlite_schema WHERE name='vra_review_close'").fetchone()
        existing = {d: decode_payload_json(p) for d, p in db.execute("SELECT trade_date,payload FROM vra_review_close WHERE kind=? AND trade_date BETWEEN ? AND ?", (KIND, floor, through))} if exists else {}
    work = db_path.parent / "raw" / "shortline-sync"
    attempts_file = work / "attempts.json"
    try:
        attempts = json.loads(attempts_file.read_text())
    except (OSError, ValueError):
        attempts = {}
    attempts = {k: v for k, v in attempts.items() if floor <= k <= through}
    missing_days = [d for d in sessions if _missing_endpoints(existing.get(d, {}))]
    # First fill the newest session, then rotate other incomplete sessions.
    # Failed endpoints are retried in later runs without starving other dates.
    priority = [d for d in missing_days if d == through]
    remaining = sorted((d for d in missing_days if d != through), key=lambda d: (attempts.get(d, ""), d))
    results = []
    aliases = {"zt": "zt_pool", **{k: k for k in ENDPOINTS if k != "zt"}}
    for day in (priority + remaining)[:limit]:
        blocks, errors = [], {}
        directory = work / day
        for key in _missing_endpoints(existing.get(day, {})):
            try:
                env = fetch(key, day, directory)
                block = {"id": aliases[key], "status": env.get("status"), "envelope": env}
                if not _trusted_block(aliases[key], block, day):
                    raise ValueError(f"{key}: {env.get('status')} / 非同日或数据不完整")
                prefix = directory.relative_to(db_path.parent).as_posix()
                for ev in env.get("evidence") or []:
                    if isinstance(ev, dict) and isinstance(ev.get("raw_ref"), str) and ev["raw_ref"].startswith("raw/"):
                        ev["raw_ref"] = prefix + "/" + ev["raw_ref"]
                blocks.append({**block, "snapshot": prefix + "/fetch/" + ENDPOINTS[key] + ".json"})
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                errors[key] = str(exc)[:300]
        if blocks:
            try:
                facts = build_close_package({"saved_at": max(str(b["envelope"].get("fetched_at") or "") for b in blocks), "page": {"blocks": blocks}}, day)
                result = publish(db_path, facts, content_only=True, fill_only=True)
            except ValueError as exc:
                result = {"date": day, "written": False, "reason": str(exc)}
        else:
            result = {"date": day, "written": False, "reason": "没有同日有效源"}
        results.append({**result, "errors": errors})
        attempts[day] = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
        work.mkdir(parents=True, exist_ok=True)
        tmp = attempts_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(attempts, ensure_ascii=False))
        tmp.replace(attempts_file)
    return {"window": [floor, through], "incomplete_days": len(missing_days), "attempted": results}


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
    return {"schema": 1, "date": day,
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
            if old and decode_payload_text(old[0]) == body:
                db.execute("COMMIT"); return {"date": day, "written": False, "reason": "identical"}
            db.execute("INSERT INTO vra_review_close VALUES (?,?,?) ON CONFLICT(trade_date,kind) DO UPDATE SET payload=excluded.payload",
                       (day, "history_flow_day", encode_payload(body)))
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
            old_text = decode_payload_text(old[0]) if old else None
            # Legacy file timestamps change on unrelated commits. The per-day
            # revision and signature above guard the content being published.
            if old_text is not None and old_text != body and '"db_stat":' in old_text:
                previous = json.loads(old_text)
                previous.pop("db_stat", None)
                if previous == payload:
                    db.execute("COMMIT")
                    return {"date": day, "written": False, "reason": "identical"}
            if old_text is not None and old_text == body:
                db.execute("COMMIT"); return {"date": day, "written": False, "reason": "identical"}
            db.execute("INSERT INTO vra_review_close VALUES (?,?,?) ON CONFLICT(trade_date,kind) DO UPDATE SET payload=excluded.payload",
                       (day, "flow_day", encode_payload(body)))
            db.execute("COMMIT")
            return {"date": day, "written": True, "bytes": len(body), "digest": sha256(body.encode()).hexdigest()}
        except Exception:
            try: db.execute("ROLLBACK")
            except Exception: pass
            raise
        finally:
            db.close()
    raise RuntimeError(f"{day}: {last_reason}; 重试后仍未取得一致快照")

def _merge(old: dict[str, Any], new: dict[str, Any], *, fill_only: bool = False) -> dict[str, Any]:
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
        if key == "boards" and (not value or (fill_only and old.get("limit_up") is not None and sum(value.values()) != old["limit_up"])):
            continue
        if fill_only and key in ("highest_board", "boards") and old.get("limit_up") is not None and new.get("limit_up") not in (None, old["limit_up"]):
            continue
        if fill_only and key in ("broken_rate", "seal_rate") and any(old.get(k) is not None and new.get(k) not in (None,old[k]) for k in ("limit_up","broken")):
            continue
        if fill_only and key in ("money_effect_avg_ret", "money_effect_median_ret", "deep_loss5") and old.get("money_effect_sample") is not None and new.get("money_effect_sample") not in (None, old["money_effect_sample"]):
            continue
        # 缺龙虎榜的包会把 available 写成 False;False 不是“新事实”,不能擦掉已补齐的 True。
        if key == "dragon_detail_available" and value is False and old.get(key) is True:
            continue
        if (not fill_only and new_time >= old_time) or old.get(key) is None or (key == "boards" and not old.get(key)) or (key == "dragon_detail_available" and not old.get(key)):
            merged[key] = value
    filled = any(merged.get(k) != old.get(k) for k in new if k not in ("digest", "sources", "date", "schema", "fetched_at", "source"))
    merged["schema"] = max(int(old.get("schema") or 0), int(new.get("schema") or 0))
    merged["source"] = new.get("source") or old.get("source")
    merged["fetched_at"] = max(old_time, new_time)
    sources = {}
    old_sources = old.get("sources") or []
    old_ref_kinds = {x.get("kind") for x in old_sources if isinstance(x, dict) and x.get("raw_refs") and (x.get("snapshot") or x.get("kind") not in ("sentiment", "zt_pool", "yzt"))}
    new_sources = [x for x in new.get("sources") or [] if not fill_only or filled or (isinstance(x, dict) and x.get("raw_refs") and x.get("kind") not in old_ref_kinds)]
    for item in [*old_sources, *new_sources]:
        if not isinstance(item, dict):
            continue
        key = (item.get("kind"), item.get("endpoint"), item.get("snapshot"))
        previous = sources.get(key)
        if previous is None or str(item.get("fetched_at") or "") >= str(previous.get("fetched_at") or ""):
            # A partial later packet must not detach preserved fields from their original evidence.
            if previous and previous.get("raw_refs"):
                if fill_only:
                    item = {**item, "raw_refs": sorted(set(previous["raw_refs"]) | set(item.get("raw_refs") or []))}
                elif not item.get("raw_refs"):
                    item = {**item, "raw_refs": previous["raw_refs"]}
            sources[key] = item
    merged["sources"] = sorted(sources.values(), key=lambda x: (str(x.get("kind")), str(x.get("fetched_at"))))
    merged["digest"] = hashlib.sha256(json.dumps({k: v for k, v in merged.items() if k != "digest"},
                                                  sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return merged


def publish(db_path: Path, facts: dict[str, Any], *, content_only: bool = False, fill_only: bool = False) -> dict[str, Any]:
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
        old_text = decode_payload_text(old_row[0]) if old_row else None
        if old_text is not None:
            old = json.loads(old_text)
            if not isinstance(old, dict):
                raise ValueError("已有压缩事实格式无效，拒绝覆盖")
        if old is not None and old.get("date") != facts["date"]:
            raise ValueError("已有压缩事实日期不符，拒绝覆盖")
        merged = facts if old is None else _merge(old, facts, fill_only=fill_only)
        if content_only and old is not None:
            from stock_market.shortline_backfill import needs_update
            if not needs_update(old, merged):
                db.execute("COMMIT")
                return {"date": facts["date"], "written": False, "reason": "identical-content"}
        body = json.dumps(merged, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        if old is not None and old_text == body:
            db.execute("COMMIT")
            return {"date": facts["date"], "written": False, "reason": "identical"}
        db.execute("INSERT INTO vra_review_close VALUES (?,?,?) ON CONFLICT(trade_date,kind) DO UPDATE SET payload=excluded.payload",
                   (facts["date"], KIND, encode_payload(body)))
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
    src.add_argument("--replay-snapshots", type=Path)
    p.add_argument("--saved-close", type=Path)
    p.add_argument("--rolling", action="store_true")
    p.add_argument("--db", required=True, type=Path)
    a = p.parse_args(argv)
    if a.replay_snapshots is not None:
        replay = replay_snapshots(a.replay_snapshots, a.db, a.day.isoformat(), a.saved_close)
        rolling = sync_recent(a.db, a.day.isoformat()) if a.rolling else None
        print(json.dumps({"replay": replay, "rolling": rolling}, ensure_ascii=False))
        return 2 if rolling and any(row["errors"] or row.get("reason") == "没有同日有效源" for row in rolling["attempted"]) else 0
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

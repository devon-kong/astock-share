#!/usr/bin/env python3
"""独立核对短线压缩事实:东财 push2ex 原始池 JSON ↔ SQLite 事实 ↔ HTTP 响应。

不调用项目 endpoint mapper。按原始池的行字段判定池类型:
  * ``lbc`` -> 涨停池(连板数);
  * ``ylbc`` -> 昨日涨停池;
  * ``zbc`` -> 炸板池;
  * ``tc=0`` 且 pool 为空 -> 跌停/空池。

示例::

    python scripts/verify-shortline-original.py \
      --raw-dir .local/.../work-shortline/fetch/2026-11-27/raw \
      --db .local/.../market.sqlite --http .local/.../http-2026-11-27.json \
      --date 2026-11-27
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from stock_market.payload_codec import decode_payload_json


def classify(payload: dict[str, Any]) -> str | None:
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    pool = data.get("pool")
    if not isinstance(pool, list):
        return None
    if not pool:
        return "empty"
    keys = set(pool[0])
    if "lbc" in keys:
        return "limit_up"
    if "ylbc" in keys:
        return "yesterday"
    if "zbc" in keys:
        return "broken"
    return None


def latest_pool(raw_dir: Path) -> dict[str, dict[str, Any]]:
    chosen: dict[str, tuple[str, dict[str, Any]]] = {}
    for path in sorted(raw_dir.glob("*.json")):
        try:
            payload = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        kind = classify(payload)
        if kind is None:
            continue
        stamp = path.name
        if kind not in chosen or stamp > chosen[kind][0]:
            chosen[kind] = (stamp, payload)
    return {k: v[1] for k, v in chosen.items()}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--raw-dir", type=Path, required=True)
    p.add_argument("--db", type=Path, required=True)
    p.add_argument("--http", type=Path, required=True)
    p.add_argument("--date", required=True)
    a = p.parse_args()
    pools = latest_pool(a.raw_dir)
    zt = pools.get("limit_up", {}).get("data", {}).get("pool", [])
    yzt = pools.get("yesterday", {}).get("data", {}).get("pool", [])
    zb = pools.get("broken", {}).get("data", {}).get("pool", [])
    empty = pools.get("empty", {}).get("data", {}).get("pool", [])
    boards: dict[int, int] = {}
    for row in zt:
        n = int(row.get("lbc") or 0)
        if n > 0:
            boards[n] = boards.get(n, 0) + 1
    original = {
        "limit_up": len(zt),
        "limit_down": len(empty),
        "broken": len(zb),
        "highest_board": max(boards) if boards else None,
        "boards": {str(k): boards[k] for k in sorted(boards)},
        "two_plus": sum(v for k, v in boards.items() if k >= 2),
        "yesterday": len(yzt),
    }
    with sqlite3.connect(a.db) as conn:
        row = conn.execute(
            "SELECT payload FROM vra_review_close WHERE trade_date=? AND kind='shortline_facts'", (a.date,)
        ).fetchone()
    facts = decode_payload_json(row[0]) if row else None
    http = json.loads(a.http.read_text()).get("shortline_history") or {}
    db_values = None if facts is None else {
        "limit_up": facts.get("limit_up"), "limit_down": facts.get("limit_down"),
        "broken": facts.get("broken"), "highest_board": facts.get("highest_board"),
        "boards": facts.get("boards"), "two_plus": sum(v for k, v in (facts.get("boards") or {}).items() if int(k) >= 2),
        "yesterday": facts.get("money_effect_sample"),
    }
    http_values = {
        "limit_up": http.get("limit_up"), "limit_down": http.get("limit_down"),
        "broken": http.get("broken"), "highest_board": http.get("highest_board"),
        "boards": {str(x["board"]): x["count"] for x in (http.get("boards") or [])},
        "two_plus": sum(x["count"] for x in (http.get("boards") or []) if x["board"] >= 2),
        "yesterday": http.get("money_effect_sample"),
    }
    out = {"date": a.date, "original": original, "db": db_values, "http": http_values,
           "ok": original == db_values == http_values and facts is not None}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
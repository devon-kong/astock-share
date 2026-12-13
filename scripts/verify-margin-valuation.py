#!/usr/bin/env python3
"""独立核对两融余额/沪深300估值:原始文件 ↔ 隔离 SQLite ↔ HTTP 响应。

不导入项目 endpoint mapper / 解析器:
* 两融:直接读东财 RPTA_RZRQ_LSHJ 原始 JSON 的 result.data;
* 估值:直接读中证 000300 XLS 的 P/E1、D/P1(总股本口径);
* 国债:直接 read_html 中债原始 HTML 的「10年」列。
任何一边缺值都按缺值比较,不把 0 当作缺值。
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from stock_market.payload_codec import decode_payload_json

TOL = 1e-6


def _num(value: Any) -> float | None:
    if value is None or value == "" or value == "-":
        return None
    try:
        number = float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def load_margin(raw_dir: Path) -> dict[str, dict[str, float | None]]:
    path = next(raw_dir.glob("eastmoney_datacenter_RPTA_RZRQ_LSHJ_*.json"), None)
    if path is None:
        raise FileNotFoundError("缺少东财两融原始 JSON")
    payload = json.loads(path.read_text())
    out: dict[str, dict[str, float | None]] = {}
    for row in payload["result"]["data"]:
        day = str(row["DIM_DATE"])[:10]
        out[day] = {
            "balance": _num(row.get("RZRQYE")),
            "financing": _num(row.get("RZYE")),
            "short": _num(row.get("RQYE")),
            "buy": _num(row.get("RZMRE")),
            "net": _num(row.get("RZJME")),
            "float_pct": _num(row.get("RZYEZB")),
        }
    return out


def load_valuation(raw_dir: Path) -> dict[str, dict[str, float | None]]:
    path = next(raw_dir.glob("csindex_index_valuation_*.xls"), None)
    if path is None:
        raise FileNotFoundError("缺少中证估值原始 XLS")
    frame = pd.read_excel(path, dtype=str)
    frame.columns = ["".join(str(c).split()) for c in frame.columns]
    date_col = next(c for c in frame.columns if c.startswith("日期"))
    code_col = next(c for c in frame.columns if c.startswith("指数代码"))
    pe_col = next(c for c in frame.columns if c.startswith("市盈率1（总股本）"))
    dy_col = next(c for c in frame.columns if c.startswith("股息率1（总股本）"))
    pe2_col = next(c for c in frame.columns if c.startswith("市盈率2（计算用股本）"))
    dy2_col = next(c for c in frame.columns if c.startswith("股息率2（计算用股本）"))
    out: dict[str, dict[str, float | None]] = {}
    for _, row in frame.iterrows():
        if str(row[code_col]).zfill(6) != "000300":
            continue
        raw_date = str(row[date_col])
        day = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}" if len(raw_date) == 8 else raw_date[:10]
        out[day] = {
            "pe": _num(row[pe_col]),
            "pe_calc": _num(row[pe2_col]),
            "dy": _num(row[dy_col]),
            "dy_calc": _num(row[dy2_col]),
        }
    return out


def load_y10(raw_dir: Path) -> dict[str, float | None]:
    path = next(raw_dir.glob("chinabond_*.html"), None)
    if path is None:
        raise FileNotFoundError("缺少中债原始 HTML")
    tables = pd.read_html(str(path))
    table = next(t for t in tables
                 if any(str(v).strip() == "10年" for v in t.iloc[0].tolist()))
    table.columns = [str(c).strip() for c in table.iloc[0].tolist()]
    table = table.iloc[1:].reset_index(drop=True)
    out: dict[str, float | None] = {}
    for _, row in table.iterrows():
        day = str(row["日期"])[:10]
        out[day] = _num(row["10年"])
    return out


def db_facts(db_path: Path, day: str) -> dict[str, Any]:
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT kind,payload FROM vra_review_close WHERE trade_date=? AND kind IN ('margin_balance','index_valuation')",
            (day,),
        ).fetchall()
    return {kind: decode_payload_json(payload) for kind, payload in rows}


def compare(label: str, got: Any, want: Any, differences: list[dict[str, Any]]) -> None:
    if got is None and want is None:
        return
    if got is None or want is None:
        differences.append({"at": label, "got": got, "want": want})
        return
    try:
        if abs(float(got) - float(want)) > TOL:
            differences.append({"at": label, "got": got, "want": want})
    except (TypeError, ValueError):
        if got != want:
            differences.append({"at": label, "got": got, "want": want})


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", type=Path, required=True)
    p.add_argument("--raw-dir", type=Path, required=True)
    p.add_argument("--http-dir", type=Path, required=True)
    p.add_argument("--dates", required=True, help="逗号分隔")
    a = p.parse_args()
    margin = load_margin(a.raw_dir)
    valuation = load_valuation(a.raw_dir)
    y10 = load_y10(a.raw_dir)
    out: dict[str, Any] = {"ok": True, "dates": {}, "differences": []}
    for day in [x.strip() for x in a.dates.split(",") if x.strip()]:
        facts = db_facts(a.db, day)
        http_path = a.http_dir / f"http-{day}.json"
        http = json.loads(http_path.read_text()) if http_path.exists() else {}
        item: dict[str, Any] = {"day": day, "original": {}, "db": {}, "http": {}}
        m = margin.get(day)
        mv = valuation.get(day)
        y = y10.get(day)
        item["original"]["margin"] = m
        item["original"]["valuation"] = mv
        item["original"]["y10"] = y
        dbm = facts.get("margin_balance")
        dbv = facts.get("index_valuation")
        item["db"]["margin"] = dbm
        item["db"]["valuation"] = dbv
        hm = http.get("margin_history") or {}
        hv = http.get("valuation_history") or {}
        item["http"]["margin"] = {k: hm.get(k) for k in ("balance", "financing", "short", "financingBuy", "net", "floatPct")}
        item["http"]["valuation"] = {k: hv.get(k) for k in ("pe", "peCalc", "dy", "dyCalc", "y10")}

        if m is not None:
            for key, db_key in (("balance", "balance"), ("financing", "financing_balance"), ("short", "securities_balance"),
                                ("buy", "financing_buy"), ("net", "financing_net_buy"), ("float_pct", "financing_float_pct")):
                compare(f"{day}.db.margin.{key}", dbm.get(db_key) if dbm else None, m[key], out["differences"])
            for key, http_key in (("balance", "balance"), ("financing", "financing"), ("short", "short"),
                                  ("buy", "financingBuy"), ("net", "net"), ("float_pct", "floatPct")):
                compare(f"{day}.http.margin.{key}", hm.get(http_key), m[key], out["differences"])
        else:
            if dbm is not None:
                out["differences"].append({"at": f"{day}.db.margin.exists", "got": True, "want": False})
            compare(f"{day}.http.margin.balance", hm.get("balance"), None, out["differences"])

        if mv is not None:
            for key, db_key in (("pe", "pe_total"), ("pe_calc", "pe_calculation"), ("dy", "dividend_yield_total_percent"),
                                ("dy_calc", "dividend_yield_calculation_percent")):
                compare(f"{day}.db.valuation.{key}", dbv.get(db_key) if dbv else None, mv[key], out["differences"])
            compare(f"{day}.db.valuation.y10", dbv.get("treasury_10y_percent") if dbv else None, y, out["differences"])
            for key, http_key in (("pe", "pe"), ("pe_calc", "peCalc"), ("dy", "dy"), ("dy_calc", "dyCalc")):
                compare(f"{day}.http.valuation.{key}", hv.get(http_key), mv[key], out["differences"])
            compare(f"{day}.http.valuation.y10", hv.get("y10"), y, out["differences"])
        else:
            if dbv is not None:
                out["differences"].append({"at": f"{day}.db.valuation.exists", "got": True, "want": False})
            compare(f"{day}.http.valuation.pe", hv.get("pe"), None, out["differences"])
        out["dates"][day] = item
    out["ok"] = not out["differences"]
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
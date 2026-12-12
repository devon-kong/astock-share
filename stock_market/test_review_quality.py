from datetime import datetime
import csv
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

import pytest

from stock_market.review_quality import SCOPES, SESSIONS, audit, main

DAY = "2026-12-11"
FIRST = "2026-12-10"
WAIT = datetime.fromisoformat("2026-12-11T17:00:00+08:00")
CUTOFF = datetime.fromisoformat("2026-12-15T17:00:00+08:00")
SOURCE = Path(__file__).parent


def write(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return sha256(body).hexdigest()


def record(conn, root, path, data, *, provider="fixture", url="https://fixture.invalid", stamp=f"{DAY}T16:00:00+08:00"):
    body = json.dumps(data).encode()
    digest = write(root / path, body)
    return conn.execute(
        "INSERT INTO source_snapshot(provider,source_url,fetched_at,raw_path,sha256) VALUES(?,?,?,?,?)",
        (provider, url, stamp, path, digest),
    ).lastrowid


def close_calendar(conn, root, days):
    sid = record(conn, root, "data/raw/calendar.json", {
        "XSHG": days, "XHKG": days, "connect_observed": {scope: days for scope in SESSIONS[4:]},
    }, provider="calendar")
    conn.executemany("INSERT INTO calendar_day VALUES(?,?,'full',NULL,?)",
                     ((scope, day, sid) for scope in SESSIONS for day in days))


def create(tmp_path, days=(FIRST, DAY)):
    path = tmp_path / "data" / "market.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.executescript((SOURCE / "schema.sql").read_text())
        conn.executescript((SOURCE / "supplemental.sql").read_text())
        close_calendar(conn, tmp_path, days)
        conn.executemany("INSERT INTO market_scope VALUES(?,?,?,'a_shares',?,?,?)",
                         ((s, exchange, s, first, last, "fixture") for s, (exchange, first, last) in SCOPES.items()))
    return path


def choose(rows, group, scope, metric, day=DAY):
    return next(row for row in rows if (row.group, row.scope, row.metric, row.trade_date, row.entity)
                == (group, scope, metric, day, ""))


def run(path, *groups, day=DAY, cutoff=CUTOFF):
    return list(audit(path, day, day, as_of=cutoff, groups=groups))


def test_daily_detects_missing_field_zero_wrong_date_and_altered_bytes(tmp_path):
    path = create(tmp_path)
    original = "data/raw/sse-day.json"
    with sqlite3.connect(path) as conn:
        sid = record(conn, tmp_path, original, {"result": [
            {"PRODUCT_CODE": "17", "TRADE_DATE": DAY, "TRADE_AMT": 0, "TOTAL_VALUE": 4},
        ]}, provider="SSE", url=f"https://query.sse.com.cn/commonQuery.do?SEARCH_DATE={DAY}")
        wrong = record(conn, tmp_path, "data/raw/wrong.json", {"result": [
            {"PRODUCT_CODE": "01", "TRADE_DATE": FIRST, "TRADE_AMT": 4},
        ]}, provider="SSE", url="https://query.sse.com.cn/commonQuery.do")
        conn.executemany("INSERT INTO market_daily VALUES(?,?,?,?,'observed',?,NULL)", [
            ("SSE_TOTAL", DAY, "turnover", 0, sid), ("SSE_TOTAL", DAY, "total_cap", 500, sid),
            ("SSE_MAIN_A", DAY, "turnover", 40_000_000_000, wrong),
        ])
        conn.execute("INSERT INTO market_daily VALUES('SSE_TOTAL',?,'float_cap',NULL,'missing',NULL,NULL)", (DAY,))
    rows = run(path, "market_daily")
    assert choose(rows, "market_daily", "SSE_TOTAL", "turnover").status == "valid"
    assert choose(rows, "market_daily", "SSE_TOTAL", "turnover").value == 0
    assert choose(rows, "market_daily", "SSE_TOTAL", "total_cap").status == "invalid_evidence"
    assert choose(rows, "market_daily", "SSE_TOTAL", "float_cap").status == "missing_value"
    assert choose(rows, "market_daily", "SSE_TOTAL", "listed_count").status == "missing_row"
    assert choose(rows, "market_daily", "SSE_MAIN_A", "turnover").status == "invalid_evidence"
    (tmp_path / original).write_text("{}")
    corrupted = choose(run(path, "market_daily"), "market_daily", "SSE_TOTAL", "turnover")
    assert corrupted.status == "invalid_evidence"
    assert "SHA256" in corrupted.detail


def test_detects_missing_whole_calendar_day_and_rejects_empty_groups(tmp_path):
    path = create(tmp_path, [FIRST, "2026-12-14"])
    rows = list(audit(path, FIRST, "2026-12-14", as_of=CUTOFF, groups=("calendar",)))
    assert choose(rows, "calendar", "SSE", "session", DAY).status == "missing_row"
    with pytest.raises(ValueError, match="未知指标组"):
        run(path, "unregistered")


def test_json_margin_disclosure_and_units(tmp_path):
    path = create(tmp_path)
    body = {"code": 0, "result": {"data": [{"DIM_DATE": DAY, "RZRQYE": 100, "RZYE": 100, "RQYE": 0}], "pages": 1}}
    ref = "raw/eastmoney.json"
    digest = write(tmp_path / "data" / "raw" / "margin-valuation" / ref, json.dumps(body).encode())
    payload = {
        "date": DAY, "kind": "margin_balance", "market": "CN", "unit": "CNY", "balance": 100,
        "financing_balance": 100, "securities_balance": 0, "financing_buy": None,
        "fetched_at": "2026-12-14T08:15:00+08:00",
        "source_refs": [{"raw_ref": ref, "sha256": digest, "url": "https://eastmoney.invalid"}],
    }
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO vra_review_close VALUES(?, 'margin_balance', ?)", (DAY, json.dumps(payload)))
    due = run(path, "margin_balance")
    assert choose(due, "margin_balance", "ALL_A", "securities_balance").status == "valid"
    assert choose(due, "margin_balance", "ALL_A", "financing_buy").status == "missing_value"
    assert "JSON 键缺失" in choose(due, "margin_balance", "ALL_A", "financing_net_buy").detail
    early = run(path, "margin_balance", cutoff=WAIT)
    assert {row.status for row in early} == {"not_due"}
    with sqlite3.connect(path) as conn:
        payload["unit"] = "CNY_minor"
        conn.execute("UPDATE vra_review_close SET payload=?", (json.dumps(payload),))
    assert choose(run(path, "margin_balance"), "margin_balance", "ALL_A", "balance").status == "invalid_evidence"


def test_stock_membership_set_and_per_field_partial_coverage(tmp_path):
    path = create(tmp_path)
    members = ["600001.SH", "600002.SH", "000001.SZ", "830001.BJ"]
    values = [{"SECUCODE": ticker, "TRADE_DATE": DAY} for ticker in members]
    reference = "data/raw/roster.json"
    body = {"result": {"pages": 1, "count": len(values), "data": values}}
    with sqlite3.connect(path) as conn:
        sid = record(conn, tmp_path, reference, body)
        digest = conn.execute("SELECT sha256 FROM source_snapshot WHERE snapshot_id=?", (sid,)).fetchone()[0]
        for scope, count in [("SSE_A", 2), ("SZSE_A", 1), ("BSE_TOTAL", 1)]:
            conn.execute("INSERT INTO market_daily VALUES(?,?,'listed_count',?,'observed',?,NULL)", (scope, DAY, count, sid))
        conn.executemany("""INSERT INTO stock_money_flow_daily
            (symbol,trade_date,scope_id,board,industry,snapshot_id,net_minor,return_pct)
            VALUES(?,?,?,'fixture',' fixture ',?,0,NULL)""",
            [(ticker, DAY, "SSE_A", sid) for ticker in ("sh600001", "sh600999")])
    manifest = {"trade_date": DAY, "sources": {"valuations": {"path": reference, "digest": digest}}, "suspended": []}
    write(tmp_path / "data/raw/daily-breadth" / (DAY + ".json"), json.dumps(manifest).encode())
    rows = run(path, "stock_flow")
    assert choose(rows, "stock_flow", "SSE_A", "membership").status == "partial_coverage"
    assert {row.entity: row.status for row in rows if row.entity} == {
        "sh600002": "missing_row", "sh600999": "unexpected_entity",
        "sz000001": "missing_row", "bj830001": "missing_row",
    }
    net = choose(rows, "stock_flow", "SSE_A", "net_minor")
    assert net.status == "partial_coverage" and "实值为零 1" in net.detail


def test_dragon_requires_all_pages_and_counts_same_day_unique_records(tmp_path):
    path = create(tmp_path)
    refs = []
    for d, code, ident in ((FIRST, "000002", 8), (DAY, "000001", 9)):
        row = {"TRADE_DATE": d, "SECURITY_CODE": code, "TRADE_ID": ident, "EXPLANATION": "fixture"}
        body = json.dumps({"success": True, "code": 0, "result": {"data": [row], "count": 2, "pages": 2}}).encode()
        digest = sha256(body).hexdigest()
        write(tmp_path / "data/raw/dragon-history" / (digest + ".json"), body)
        refs.append([digest, f"{DAY}T18:00:00+08:00", "https://fixture.invalid"])
    manifest = tmp_path / "data/raw/dragon-history" / f"{FIRST}_{DAY}.json"
    write(manifest, json.dumps(refs).encode())
    pointer = f"raw/dragon-history/{refs[1][0]}.json"
    payload = {
        "date": DAY, "dragon_rows": 1, "dragon_stocks": 1, "dragon_detail_available": True,
        "dragon_detail_pointer": pointer, "sources": [
            {"kind": "dragon", "endpoint": "em_daily_dragon_tiger",
             "fetched_at": f"{DAY}T18:00:00+08:00", "raw_refs": [pointer]}],
    }
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO vra_review_close VALUES(?,'shortline_facts',?)", (DAY, json.dumps(payload)))
    assert choose(run(path, "shortline_facts"), "shortline_facts", "ALL_A", "dragon_rows").status == "valid"
    (tmp_path / "data/raw/dragon-history" / (refs[0][0] + ".json")).unlink()
    assert choose(run(path, "shortline_facts"), "shortline_facts", "ALL_A", "dragon_rows").status == "invalid_evidence"


def test_cli_read_only_exit_and_baseline(tmp_path):
    path = create(tmp_path)
    flags = ["--db", str(path), "--start", FIRST, "--end", DAY, "--as-of", CUTOFF.isoformat(), "--groups", "calendar"]
    baseline = tmp_path / "before"
    after = tmp_path / "after"
    before_hash = sha256(path.read_bytes()).hexdigest()
    assert main([*flags, "--out", str(baseline)]) == 0
    assert sha256(path.read_bytes()).hexdigest() == before_hash
    with sqlite3.connect(path) as conn:
        conn.execute("DELETE FROM calendar_day WHERE calendar_code='SSE' AND day=?", (DAY,))
    assert main([*flags, "--out", str(after), "--baseline", str(baseline)]) == 1
    rows = list(csv.DictReader((after / "difference.csv").read_text().splitlines()))
    assert rows[0]["change"] == "degraded"
    summary = json.loads((after / "summary.json").read_text())
    assert summary["expected_due"] == summary["valid"] + summary["unresolved"]
    assert main([*flags, "--as-of", WAIT.isoformat(), "--out", str(after), "--baseline", str(baseline)]) == 2

#!/usr/bin/env python3
"""按日回补短线压缩事实(涨停/跌停/连板/炸板/昨日池/龙虎榜)。

优先复用本机已抓的 ``.local/snapshots``;某日缺 ``cn_shortline_daily`` 等端点时,
再按公开东财池端点补抓(东财这几张池只保留最近约一个月,抓不到就如实失败,
不会用相邻日或 0 填充)。写入仍走 ``stock_market.review_facts.publish``,
同内容不写、同日值变化递增 revision。

示例::

    # 只回补指定的一个交易日(先找快照,找不到再联网)
    python scripts/backfill-shortline-facts.py \
      --db .local/acceptance-20261210-margin/isolated/market/data/market.sqlite \
      --dates 2026-11-27

    # 扫描一个区间内所有交易日(11-27~12-10),逐日复用/补抓
    python scripts/backfill-shortline-facts.py \
      --db .local/.../market.sqlite --scan 2026-11-27:2026-12-10
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
from stock_market import review_facts  # noqa: E402

FETCH = PROJECT / ".agents/skills/data-access/scripts/fetch_endpoint.py"
ENDPOINTS = (
    ("cn_shortline_daily", lambda day: {"date": day}),
    ("em_limit_up_sentiment", lambda day: {"date": day.replace("-", "")}),
    ("em_zt_pool", lambda day: {"date": day.replace("-", "")}),
    ("em_yzt_pool", lambda day: {"date": day.replace("-", "")}),
    ("em_daily_dragon_tiger", lambda day: {"trade_date": day}),
)


def _run_fetch(endpoint: str, args: dict[str, Any], out: Path) -> dict[str, Any]:
    cmd = [sys.executable, str(FETCH), "--endpoint", endpoint, "--args", json.dumps(args, ensure_ascii=False),
           "--out-dir", str(out), "--timeout", "60"]
    run = subprocess.run(cmd, cwd=PROJECT, text=True, capture_output=True)
    path = out / "fetch" / f"{endpoint}.json"
    if not path.exists():
        raise RuntimeError(f"{endpoint} 没有产出信封: {(run.stderr or run.stdout)[-500:]}")
    payload = json.loads(path.read_text())
    if payload.get("status") != "ok":
        raise RuntimeError(f"{endpoint} 状态 {payload.get('status')}: {payload.get('errors')}")
    return payload


def _wrap_snapshots(fetch_dir: Path, snapshot_dir: Path) -> None:
    """把 fetch 信封包成 review_facts 读取的 snapshot 形状,不复制 evidence。"""
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    for endpoint, _ in ENDPOINTS:
        path = fetch_dir / "fetch" / f"{endpoint}.json"
        if not path.exists():
            continue
        env = json.loads(path.read_text())
        wrapped = {
            "schema": 1,
            "key": endpoint,
            "endpoint": endpoint,
            "symbol": "",
            "fetched_at": env.get("fetched_at"),
            "payload": {"envelope": env},
        }
        (snapshot_dir / f"{endpoint}.json").write_text(json.dumps(wrapped, ensure_ascii=False))


def _fetch_day(day: str, root: Path) -> Path:
    fetch_dir = root / "fetch" / day
    fetch_dir.mkdir(parents=True, exist_ok=True)
    for endpoint, args in ENDPOINTS:
        _run_fetch(endpoint, args(day), fetch_dir)
    snapshot_dir = root / "snapshots" / day
    _wrap_snapshots(fetch_dir, snapshot_dir)
    return snapshot_dir


def _build_from_snapshots(snapshot_dir: Path, day: str) -> dict[str, Any] | None:
    try:
        return review_facts.build(snapshot_dir, day)
    except (ValueError, OSError, KeyError):
        return None


def _has_flow_facts(db: Path, day: str) -> bool:
    with sqlite3.connect(db) as conn:
        got = conn.execute(
            "SELECT count(*) FROM vra_review_close WHERE trade_date=? AND kind IN ('flow_day','history_flow_day')",
            (day,),
        ).fetchone()[0]
    return got == 2


def backfill_day(db: Path, day: str, *, snapshots: Path, work: Path, flow_facts: bool = True,
                 force: bool = False) -> dict[str, Any]:
    facts = _build_from_snapshots(snapshots, day)
    source = "snapshots"
    cached_day = work / "snapshots" / day
    if cached_day.exists() and cached_day.resolve() != snapshots.resolve():
        cached = _build_from_snapshots(cached_day, day)
        if cached is not None:
            if facts is None:
                facts, source = cached, "work-snapshots"
            else:
                # A primary snapshot can be usable but incomplete. A same-day
                # cached package may carry the late dragon row/raw evidence.
                facts = review_facts._merge(facts, cached)
                source = "snapshots+work-snapshots"
    if facts is None:
        snapshot_dir = _fetch_day(day, work)
        facts = _build_from_snapshots(snapshot_dir, day)
        source = "fetched"
    if facts is None:
        raise RuntimeError(f"{day}: 快照和公开池都没有足够的同日端点,拒绝用 0 填充;不写 0/邻近日")
    result = {"date": day, "source": source, "facts": review_facts.publish(db, facts, content_only=not force)}
    if not result["facts"].get("written") and (not flow_facts or _has_flow_facts(db, day)):
        return result
    if flow_facts:
        try:
            result["flow_day"] = review_facts.publish_flow_day(db, day)
            result["history_flow_day"] = review_facts.publish_history_flow_day(db, day)
        except Exception as exc:  # 逐股资金缺失不阻断涨停事实
            result["flow_facts_error"] = str(exc)
    return result


def calendar_days(db: Path, start: str, end: str) -> list[str]:
    with sqlite3.connect(db) as conn:
        rows = conn.execute(
            "SELECT day FROM calendar_day WHERE calendar_code='SSE' AND session IN ('full','half') "
            "AND day BETWEEN ? AND ? ORDER BY day",
            (start, end),
        ).fetchall()
    return [str(r[0]) for r in rows]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", type=Path, required=True, help="目标 market.sqlite;验收必须传隔离库")
    p.add_argument("--snapshots", type=Path, default=PROJECT / ".local/snapshots")
    p.add_argument("--work", type=Path, default=None, help="联网补抓的临时/证据目录")
    p.add_argument("--dates", help="逗号分隔的 YYYY-MM-DD")
    p.add_argument("--scan", help="START:END,按 SQLite 交易日历扫描")
    p.add_argument("--no-flow-facts", action="store_true", help="只写短线事实,不写 flow_day/history_flow_day")
    p.add_argument("--force", action="store_true", help="即使核心值相同也重写(用于强制刷新来源元数据)")
    a = p.parse_args(argv)
    if not a.dates and not a.scan:
        p.error("--dates 或 --scan 至少给一个")
    days: list[str] = []
    if a.dates:
        days.extend(x.strip() for x in a.dates.split(",") if x.strip())
    if a.scan:
        start, _, end = a.scan.partition(":")
        if not start or not end:
            p.error("--scan 格式为 START:END")
        days.extend(calendar_days(a.db, start, end))
    days = sorted({d for d in days if len(d) == 10})
    work = (a.work or (a.db.parent / "raw" / "shortline-backfill")).resolve()
    work.mkdir(parents=True, exist_ok=True)
    out: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    for day in days:
        try:
            out.append(backfill_day(a.db, day, snapshots=a.snapshots, work=work, flow_facts=not a.no_flow_facts, force=a.force))
        except Exception as exc:
            failures.append({"date": day, "error": str(exc)})
    print(json.dumps({"db": str(a.db), "days": days, "results": out, "failures": failures}, ensure_ascii=False, indent=2))
    return 0 if not failures else 2


if __name__ == "__main__":
    raise SystemExit(main())

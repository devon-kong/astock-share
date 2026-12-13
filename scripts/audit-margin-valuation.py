#!/usr/bin/env python3
"""Read-only daily-review disclosure audit. Output one record per expected metric."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from stock_market import margin_valuation as mv
from stock_market.payload_codec import decode_payload_json


def calendar(db, start, end):
    rows = dict(db.execute(
        "SELECT c.day,c.session FROM calendar_day c JOIN source_snapshot s USING(snapshot_id) "
        "WHERE c.calendar_code='SSE' AND c.day BETWEEN ? AND ? AND s.provider='calendar'",
        (start, end),
    ))
    cursor, stop = date.fromisoformat(start), date.fromisoformat(end)
    expected = []
    while cursor <= stop:
        day = cursor.isoformat()
        if rows.get(day) not in {'full', 'half', 'closed'}:
            raise ValueError(f"SSE 交易日历缺档、来源或状态异常: {day}")
        if rows[day] in {'full', 'half'}:
            expected.append(day)
        cursor += timedelta(days=1)
    if not expected:
        raise ValueError("检查范围没有交易日")
    return expected


def audit(db, db_path, days, as_of, *, extra_originals=None):
    margin_pending = set()
    for day, following in zip(days, [*days[1:], None]):
        if following is None:
            following, = db.execute(
                "SELECT min(day) FROM calendar_day WHERE calendar_code='SSE' "
                "AND session IN ('full','half') AND day>?", (day,),
            ).fetchone()
        if following:
            if as_of < datetime.fromisoformat(following + 'T18:30:00+08:00'):
                margin_pending.add(day)
        elif as_of.date() <= date.fromisoformat(day) + timedelta(days=1):
            # No next session is recorded. One calendar-day later still has no T+1 evening.
            margin_pending.add(day)
        elif day == days[-1]:
            raise ValueError(f"缺少 {day} 后续交易日历，无法独立判断两融披露时限")

    verified = {}
    for kind, metrics, sources in (
        (mv.MARGIN_KIND, mv.MARGIN_KEYS, (mv.MARGIN_SOURCE,) * len(mv.MARGIN_KEYS)),
        (mv.VALUATION_KIND, mv.VALUATION_KEYS, (mv.VALUATION_SOURCE,) * 4 + (mv.BOND_SOURCE,)),
    ):
        grouped = dict(db.execute(
            "SELECT trade_date,payload FROM vra_review_close WHERE kind=? AND trade_date BETWEEN ? AND ?",
            (kind, days[0], days[-1]),
        ))
        for day in days:
            raw = grouped.get(day)
            try:
                obj = decode_payload_json(raw) if raw else {}
            except (TypeError, ValueError):
                obj = None
            invalid = raw is not None and (
                not isinstance(obj, dict) or obj.get("date") != day or obj.get("kind") != kind
            )
            if invalid:
                obj = {}
            per_metric = mv._metric_map_legacy(obj, list(metrics), mv.VALUATION_COMPANIONS)
            for metric, source in zip(metrics, sources):
                info = per_metric.get(metric, {})
                value = obj.get(metric)
                status = "observed"
                if invalid:
                    status = "invalid_record"
                elif not obj:
                    status = "missing_row"
                elif metric not in obj or mv._as_float(value) is None:
                    status = "missing_value"
                elif value != info.get("value") or info.get("state") not in {"observed", "retained"}:
                    status = "invalid_metric"
                elif metric == "treasury_10y_percent" and obj.get("treasury_10y_date") != day:
                    status = "invalid_companion_day"
                elif info.get("source") != source or str((info.get("last_attempt") or {}).get("error") or "").startswith(
                    "balance_identity:"
                ):
                    status = "source_or_value_conflict"
                else:
                    refs = info.get("source_refs") or []
                    valid = False
                    for ref in refs:
                        name = str(ref.get("raw_ref") or "")
                        sha = str(ref.get("sha256") or "")
                        key = (name, sha)
                        if key not in verified:
                            candidates = [db_path.parent / "raw/margin-valuation" / name, db_path.parent / name]
                            if extra_originals:
                                candidates.append(extra_originals / name)
                            verified[key] = bool(name and sha and any(
                                p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == sha for p in candidates
                            ))
                        valid |= verified[key]
                    if not valid:
                        status = "invalid_evidence"
                    elif info.get("state") != "observed":
                        status = "retained"
                if kind == mv.MARGIN_KIND and day in margin_pending and status in {"missing_row", "missing_value"}:
                    status = "pending_disclosure"
                yield dict(day=day, market="CN", entity="000300" if kind == mv.VALUATION_KIND else "market",
                           kind=kind, metric=metric, source=source, status=status,
                           value=value, revision=info.get("revision"), evidence=";".join(
                               r.get("raw_ref") or "" for r in (info.get("source_refs") or [])
                           ))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", required=True, type=Path)
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--as-of", required=True)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--originals", type=Path)
    a = p.parse_args()
    as_of = datetime.fromisoformat(a.as_of)
    if as_of.utcoffset() != timedelta(hours=8) or as_of < datetime.fromisoformat(a.end + 'T18:30:00+08:00'):
        p.error("--as-of 须带北京时间偏移且不早于 end 日 18:30")
    with closing(sqlite3.connect(a.db.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        days = calendar(db, a.start, a.end)
        result = list(audit(db, a.db, days, as_of, extra_originals=a.originals))
    with a.out.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(result[0]))
        writer.writeheader()
        writer.writerows(result)
    counts = Counter((r["metric"], r["status"]) for r in result)
    print(json.dumps({"rules": "disclosures-v1", "as_of": a.as_of, "start": a.start, "end": a.end,
                      "days": len(days), "metrics": {metric: {
                          status: total for (key, status), total in sorted(counts.items()) if key == metric
                      } for metric in (*mv.MARGIN_KEYS, *mv.VALUATION_KEYS)}}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

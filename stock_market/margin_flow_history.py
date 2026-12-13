"""Validate and replay date-pinned Eastmoney exchange financing originals."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .margin_valuation import HISTORY_START, MARGIN_KIND, _as_day
from .objects import managed, write_capture
from .payload_codec import decode_payload_json
from .pipeline import open_market_writer, snapshot
from .sources import Snapshot

VENUES = {"SSE": ("007", HISTORY_START), "SZSE": ("001", HISTORY_START), "BSE": ("002", "2023-02-13")}
REPORT = "RPTA_WEB_RZRQ_LSSH"
COLUMNS = ("DIM_DATE", "SCDM", "RZMRE", "RZCHE", "RZJME")
FIELDS = ("buy_minor", "repay_minor", "net_minor")
LAUNCH_NOTICE = "https://www.bse.cn/important_news/200015060.html"
BSE_FORMULA = "https://www.bse.cn/disclosure/rzrq_trans_list.html"


def currency_minor(value):
    if value is None:
        return None
    if type(value) not in (int, Decimal) or not Decimal(value).is_finite():
        raise ValueError(f"东财分所融资存在无效金额 {value!r}")
    return int((Decimal(value) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def read_pages(root, records, venue, start, end, page_size, *, columns=COLUMNS):
    code, active = VENUES[venue]
    captures = {}
    rows = {}
    previous = None
    count = None
    for number, item in enumerate(records, 1):
        original = Snapshot(**item)
        url = urlsplit(original.url)
        query = {
            "reportName": [REPORT], "columns": [",".join(columns)],
            "filter": [f'(SCDM="{code}")(DIM_DATE>=\'{start}\')(DIM_DATE<=\'{end}\')'],
            "pageNumber": [str(number)], "pageSize": [str(page_size)],
            "sortColumns": ["DIM_DATE"], "sortTypes": ["-1"],
        }
        if (original.provider != "Eastmoney-margin" or not managed(original.path)
                or original.path != f"data/raw/Eastmoney-margin/{original.digest}.raw"
                or (url.scheme, url.netloc, url.path) != ("https", "datacenter-web.eastmoney.com", "/api/data/v1/get")
                or parse_qs(url.query) != query):
            raise ValueError(f"{venue} 第 {number} 页来源与指定市场或日期范围不符")
        raw = (root / original.path).read_bytes()
        if hashlib.sha256(raw).hexdigest() != original.digest:
            raise ValueError(f"{venue} 第 {number} 页原件哈希错误")
        captures[original] = raw
        obj = json.loads(raw, parse_float=Decimal)
        result = obj.get("result")
        if obj.get("success") is not True or obj.get("code") != 0 or not isinstance(result, dict):
            raise ValueError(f"{venue} 第 {number} 页响应失败")
        data, total, pages = result.get("data"), result.get("count"), result.get("pages")
        if (type(total) is not int or total <= 0 or type(pages) is not int
                or pages != (total + page_size - 1) // page_size or pages != len(records)
                or not isinstance(data, list) or len(data) != min(page_size, total - (number - 1) * page_size)
                or (count is not None and count != total)):
            raise ValueError(f"{venue} 第 {number} 页存在缺页、行数不匹配或总条数漂移")
        count = total
        for row in data:
            day = _as_day(row.get("DIM_DATE"))
            if (row.get("SCDM") != code or not day or not max(start, active) <= day <= end
                    or (previous is not None and day >= previous)):
                raise ValueError(f"{venue} 第 {number} 页存在市场错配、错日、重复行或顺序漂移")
            previous = day
            amounts = tuple(currency_minor(row[col]) for col in COLUMNS[2:])
            buy, repay, net = amounts
            if buy is not None and buy < 0 or repay is not None and repay < 0:
                raise ValueError(f"{venue} {day} 买入或偿还额无效")
            if None not in amounts and buy - repay != net:
                raise ValueError(f"{venue} {day} 买入－偿还不等于净买入")
            rows[day] = (amounts, original)
    if count is None or len(rows) != count:
        raise ValueError(f"{venue} 原件分页不完整")
    return rows, captures


def expected_days(db, venue, start, end):
    sessions = db.execute("SELECT day FROM calendar_day WHERE calendar_code=? "
                          "AND session IN ('full','half') AND day BETWEEN ? AND ? ORDER BY day",
                          (venue, max(start, VENUES[venue][1]), end)).fetchall()
    return {row[0] for row in sessions}


def selected(db, table, venue, start, end):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name=? AND type='table'", (table,)).fetchone() is None:
        return {}
    return {day: (buy, repay, net) for day, buy, repay, net in db.execute(
        f"SELECT trade_date,buy_minor,repay_minor,net_minor FROM {table} WHERE scope_id=? "
        "AND trade_date BETWEEN ? AND ?", (venue, start, end),
    )}


def replay(db_path, manifest, start, end):
    spec = json.loads(manifest.read_bytes())
    if not spec["start"] <= start <= end <= spec["end"] or set(spec["venues"]) != set(VENUES):
        raise ValueError("重放范围或市场与原件清单不符")
    target_root = db_path.resolve().parent.parent
    archive = (manifest.parent / spec.get("archive", "venue-source")).resolve()
    captured = {}
    facts = {}
    for venue, entries in spec["venues"].items():
        parsed, originals = read_pages(archive, entries, venue, spec["start"], spec["end"], spec["page_size"])
        facts[venue] = {d: row for d, row in parsed.items() if start <= d <= end}
        captured.update(originals)
    launch_probe = None
    if "bse_launch" in spec:
        launch = VENUES["BSE"][1]
        launch_info = spec["bse_launch"]
        _, originals = read_pages(archive, [launch_info], "BSE", launch, launch, spec["page_size"], columns=("ALL",))
        (original, raw), = originals.items()
        row, = json.loads(raw, parse_float=Decimal)["result"]["data"]
        buy, balance = currency_minor(row["RZMRE"]), currency_minor(row["RZYE"])
        if buy is None or balance is None or not 0 <= balance <= buy:
            raise ValueError("北交所启动首日原件中的融资余额异常")
        launch_probe = {"day": launch, "source_sha256": original.digest, "source_url": original.url,
                        "launch_notice": LAUNCH_NOTICE, "formula_url": BSE_FORMULA,
                        "buy_minor": buy, "balance_minor": balance, "prev_balance_minor_by_rule": 0,
                        "derived_repay_minor": buy - balance, "derived_net_minor": balance}
        captured.update(originals)

    with closing(open_market_writer(db_path)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        expected = {venue: expected_days(db, venue, start, end) for venue in VENUES}
        if not expected["SSE"] or expected["SSE"] != expected["SZSE"]:
            raise ValueError("分所融资重放缺少一致的沪深交易日历")
        for venue, rows in facts.items():
            if unexpected := set(rows) - expected[venue]:
                raise ValueError(f"{venue} 披露原件含不适用日期 {sorted(unexpected)}")
        for original, raw in captured.items():
            write_capture(target_root, target_root / original.path, raw, None, b"")

        summary = {}
        sid = {}
        for venue, rows in facts.items():
            old = selected(db, "margin_flow_daily", venue, start, end)
            partial = selected(db, "margin_flow_partial", venue, start, end)
            summary[venue] = {"expected_days": len(expected[venue]), "source_days": len(rows), "written": 0,
                              "partial_written": 0, "identical": 0, "overlap": 0,
                              "missing_days": sorted(expected[venue] - rows.keys()), "conflicts": [],
                              "partial_fields": {}}
            report = summary[venue]
            for day, (values, original) in rows.items():
                if day in old or day in partial:
                    previous = old.get(day) or partial[day]
                    report["overlap"] += 1
                    if previous == values:
                        report["identical"] += 1
                        continue
                    if any(a is not None and b is not None and a != b for a, b in zip(previous, values)):
                        report["conflicts"].append({"day": day, "old": previous, "source": values})
                        continue
                    if day in old:
                        continue
                incomplete = [key for key, value in zip(FIELDS, values) if value is None]
                if incomplete:
                    report["partial_fields"][day] = incomplete
                    if all(value is None for value in values):
                        continue
                with db:
                    if original not in sid:
                        sid[original] = snapshot(db, original)
                    if incomplete:
                        db.execute("CREATE TABLE IF NOT EXISTS margin_flow_partial ("
                                   "scope_id TEXT, trade_date TEXT, buy_minor INTEGER, repay_minor INTEGER, net_minor INTEGER,"
                                   "snapshot_id INTEGER NOT NULL REFERENCES source_snapshot(snapshot_id),"
                                   "PRIMARY KEY(scope_id,trade_date)) WITHOUT ROWID")
                        result = db.execute("INSERT OR IGNORE INTO margin_flow_partial VALUES (?,?,?,?,?,?)",
                                            (venue, day, *values, sid[original]))
                        report["partial_written"] += result.rowcount
                    else:
                        result = db.execute("INSERT OR IGNORE INTO margin_flow_daily VALUES (?,?,?,?,?,?)",
                                            (venue, day, *values, sid[original]))
                        report["written"] += result.rowcount

    coverage, compared, differences = {}, {"buy_minor": 0, "net_minor": 0}, []
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for venue in VENUES:
            coverage[venue] = selected(db, "margin_flow_partial", venue, start, end)
            coverage[venue].update(selected(db, "margin_flow_daily", venue, start, end))
            summary[venue]["committed_values"] = {
                field: sum(row[i] is not None for row in coverage[venue].values())
                for i, field in enumerate(FIELDS)
            }
        for day, payload in db.execute("SELECT trade_date,payload FROM vra_review_close WHERE kind=? "
                                       "AND trade_date BETWEEN ? AND ?", (MARGIN_KIND, start, end)):
            p = decode_payload_json(payload)
            venues = [key for key in VENUES if day in expected[key]]
            for i, key in ((0, "financing_buy"), (2, "financing_net_buy")):
                amounts = [coverage[venue].get(day, (None, None, None))[i] for venue in venues]
                if not venues or None in amounts or p.get(key) is None:
                    continue
                national = int(Decimal(str(p[key])) * 100)
                total = sum(amounts)
                compared[FIELDS[i]] += 1
                if abs(total - national) > 100:
                    differences.append({"day": day, "field": FIELDS[i], "reported_minor": national,
                                        "sum_minor": total, "delta_minor": total - national})
            if launch_probe and day == launch_probe["day"]:
                inferred = sum(coverage[venue][day][2] for venue in venues if venue != "BSE")
                inferred += launch_probe["derived_net_minor"]
                national = int(Decimal(str(p["financing_net_buy"])) * 100)
                launch_probe.update(national_net_minor=national, inferred_sum_net_minor=inferred,
                                    delta_minor=inferred - national)
    return {"db": str(db_path), "start": start, "end": end, "venues": summary,
            "national_compared": compared, "national_differences": differences,
            "bse_launch_derived_diagnostic": launch_probe}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    args = parser.parse_args()
    result = replay(args.db, args.manifest, args.start, args.end)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 2 if any(venue["conflicts"] for venue in result["venues"].values()) or result["national_differences"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Replay provenance-pinned original disclosure files into an explicitly chosen SQLite DB."""
from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import re
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from stock_market import margin_valuation as mv
from stock_market.objects import atomic_bytes

CSI_HEADER = {
    "市盈率1（总股本）P/E1": "pe_total",
    "市盈率2（计算用股本）P/E2": "pe_calculation",
    "股息率1（总股本）D/P1": "dividend_yield_total_percent",
    "股息率2（计算用股本）D/P2": "dividend_yield_calculation_percent",
}


def original(root, item, source, archive):
    file = (root / item["file"]).resolve()
    raw = file.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != item["sha256"]:
        raise mv.FactError(f"原件 SHA-256 不符: {file.name}")
    expected = {
        mv.MARGIN_SOURCE: ("datacenter-web.eastmoney.com", "/api/data/v1/get"),
        mv.VALUATION_SOURCE: ("oss-ch.csindex.com.cn", urlsplit(mv.VALUATION_URL).path),
        mv.BOND_SOURCE: ("yield.chinabond.com.cn", "/cbweb-pbc-web/pbc/historyQuery"),
    }
    url = urlsplit(item["url"])
    legacy_csi = url.scheme == "http" and url.netloc == "www.csindex.com.cn" and (
        url.path == "/uploads/file/autofile/indicator/000300indicator.xls"
    )
    if (url.scheme, url.netloc, url.path) != ("https", *expected[source]) and not (
        source == mv.VALUATION_SOURCE and legacy_csi and item.get("archive_url")
    ):
        raise mv.FactError(f"{source} 来源地址不符")
    archived_meta = {}
    if archive_url := item.get("archive_url"):
        if source != mv.VALUATION_SOURCE or not re.fullmatch(
            r"https://web\.archive\.org/web/\d{14}id_/" + re.escape(item["url"]), archive_url
        ):
            raise mv.FactError("中证历史 XLS 回放网址不符")
        wire = (root / item["archive_payload"]).read_bytes() if item.get("archive_payload") else raw
        if (base64.b32encode(hashlib.sha1(wire).digest()).decode() != item["cdx_digest"]
                or (gzip.decompress(wire) if item.get("archive_payload") else wire) != raw):
            raise mv.FactError("中证历史 XLS 与 Wayback CDX 传输摘要不符")
        archived_meta = {"archive_url": archive_url, "cdx_digest": item["cdx_digest"]}
        if item.get("archive_payload"):
            wire_path = archive / "raw" / f"csindex-wayback-{hashlib.sha256(wire).hexdigest()}.gz"
            if not wire_path.exists():
                atomic_bytes(wire_path, wire, durable=True)
            if wire_path.read_bytes() != wire:
                raise mv.FactError("已归档 Wayback GZIP 与原件不符")
            archived_meta["archive_transport_ref"] = wire_path.relative_to(archive).as_posix()
    path = archive / "raw" / f"{source}-{digest}{file.suffix}"
    if not path.exists():
        atomic_bytes(path, raw, durable=True)
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise mv.FactError(f"目标库已归档原件哈希不符: {path.name}")
    return raw, {"raw_ref": path.relative_to(archive).as_posix(), "sha256": digest, "url": item["url"],
                 "kind": "raw", **archived_meta}


def margin_pages(root, spec, archive):
    for i, item in enumerate(spec["pages"], 1):
        query = parse_qs(urlsplit(item["url"]).query)
        required = {
            "reportName": mv.MARGIN_REPORT, "pageNumber": str(i), "pageSize": str(spec["page_size"]),
            "filter": f"(DIM_DATE>='{spec['start']}')(DIM_DATE<='{spec['end']}')",
            "sortColumns": "DIM_DATE", "sortTypes": "-1",
        }
        if any(query.get(k) != [v] for k, v in required.items()):
            raise mv.FactError(f"东财原件第 {i} 页网址与指定日期区间或页码不符")
        raw, ref = original(root, item, mv.MARGIN_SOURCE, archive)
        yield json.loads(raw), [ref]


def csi_rows(raw):
    mv._data_scripts()
    from sources.astock_ported import _official_columns, _official_date, _official_excel, _official_number

    frame = _official_excel(SimpleNamespace(content=raw))
    _official_columns(frame, ["日期Date", "指数代码IndexCode", *CSI_HEADER])
    rows = {}
    for row in frame.to_dict("records"):
        value = str(row["日期Date"]).strip()
        day = _official_date(value.removesuffix(" 00:00:00"))
        if str(row["指数代码IndexCode"]).zfill(6) != mv.INDEX_CODE or day in rows:
            raise mv.FactError(f"中证 Excel 日期重复或指数错误: {day}")
        rows[day] = {dst: _official_number(row[src]) for src, dst in CSI_HEADER.items()}
    if not rows:
        raise mv.FactError("中证 Excel 原件为空")
    return rows


def bond_rows(raw, url):
    mv._data_scripts()
    from sources.astock_ported import _CHINABOND_HEADER, CHINABOND_CURVE_NAMES

    query = parse_qs(urlsplit(url).query)
    start, end = query["startDate"][0], query["endDate"][0]
    if query.get("qxId") != ["hzsylqx"]:
        raise mv.FactError("中债原件不是国债收益率曲线")
    text = re.sub(r"<!--.*?-->", "", raw.decode("utf-8"), flags=re.S)
    tables = text.split("<table")
    table_rows = re.findall(r"<tr[^>]*>(.*?)</tr>", tables[-1], re.S) if len(tables) > 2 else []
    cells = [[re.sub(r"<[^>]+>|\s+", "", cell) for cell in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)]
             for row in table_rows]
    if not cells or cells[0] != _CHINABOND_HEADER:
        raise mv.FactError("中债原件表头不符")
    values = {}
    for row in cells[1:]:
        if len(row) != len(_CHINABOND_HEADER):
            raise mv.FactError("中债原件行列数不符")
        day = mv._as_day(row[1])
        value = mv._as_float(row[_CHINABOND_HEADER.index("10年")])
        if not day or not start <= day <= end or row[0] != CHINABOND_CURVE_NAMES["treasury"] or day in values:
            raise mv.FactError(f"中债原件出现错日、重复或曲线类型不符: {row[1]}")
        if value is not None:
            values[day] = value
    return values


def replay(db_path, manifest, start, end):
    root = manifest.resolve().parent
    obj = json.loads(manifest.read_bytes())
    archive = db_path.parent / "raw/margin-valuation"
    spec = obj["margin"]
    margin = mv._checked_margin_pages(margin_pages(root, spec, archive), spec["start"], spec["end"], spec["page_size"])
    if not margin.rows:
        raise mv.FactError("东财分页原件无记录")
    csi, bonds = {}, {}
    for source, entries, rows in (
        (mv.VALUATION_SOURCE, obj["valuation"], csi),
        (mv.BOND_SOURCE, obj["treasury_10y"], bonds),
    ):
        for item in entries:
            raw, ref = original(root, item, source, archive)
            stamp = mv._normalize_stamp(item["fetched_at"])
            parsed = csi_rows(raw) if source == mv.VALUATION_SOURCE else bond_rows(raw, item["url"])
            for day, value in parsed.items():
                if day in rows and rows[day][0] != value:
                    raise mv.FactError(f"{source} 原件在 {day} 互相冲突")
                rows.setdefault(day, (value, ref, stamp, (min(parsed), max(parsed)), len(parsed)))
    def source_info(row, provider):
        if row is None:
            return {"source": provider, "source_url": None, "source_refs": []}
        return {"source": provider, "source_url": row[1]["url"], "source_refs": [row[1]], "fetched_at": row[2]}

    with closing(mv._connect(db_path)) as db:
        days = set(mv._calendar_days(db, start, end))
        if not days:
            raise mv.FactError("重放区间缺交易日")
        margin_days = {row["date"] for row in margin.rows}
        actions = {"margin": [], "valuation": []}
        for row in margin.rows:
            day = row["date"]
            if day not in days:
                continue
            data, states, errors = mv._margin_data(row, (min(margin_days), max(margin_days)), len(margin.rows))
            if errors:
                raise mv.FactError(f"东财原件在 {day} 有字段或平衡式异常: {errors}")
            ref = margin.refs_for(day)[0]
            captured = next(item for item in spec["pages"] if item["sha256"] == ref["sha256"])
            actions["margin"].append(mv.write_fact(
                db, mv.MARGIN_KIND, day, data, source=mv.MARGIN_SOURCE, source_url=mv.MARGIN_URL,
                source_refs=[ref], fetched_at=captured["fetched_at"], value_keys=mv.MARGIN_KEYS,
                metric_states=states, fill_only=True,
            ))
        for day in sorted(days & (csi.keys() | bonds.keys())):
            csi_row, bond_row = csi.get(day), bonds.get(day)
            csi_meta, bond_meta = source_info(csi_row, mv.VALUATION_SOURCE), source_info(bond_row, mv.BOND_SOURCE)
            data, states, errors = mv._valuation_data(
                csi_row[0] if csi_row else {}, bond_row[0] if bond_row else None,
                day, "observed" if bond_row else "missing_row", None,
                csi_row[3] if csi_row else None, csi_row[4] if csi_row else 0,
            )
            keys = (mv.CSI_KEYS if csi_row else ()) + (mv.BOND_KEYS if bond_row else ())
            stamps = [r[2] for r in (csi_row, bond_row) if r is not None]
            actions["valuation"].append(mv.write_fact(
                db, mv.VALUATION_KIND, day, data, source="csindex+chinabond" if bond_row else mv.VALUATION_SOURCE,
                source_url=csi_meta["source_url"], source_refs=[*csi_meta["source_refs"], *bond_meta["source_refs"]],
                fetched_at=max(stamps), value_keys=mv.VALUATION_KEYS, metric_states=states, metric_errors=errors,
                metric_sources={**dict.fromkeys(mv.CSI_KEYS, csi_meta), mv.BOND_KEYS[0]: bond_meta},
                metric_companions=mv.VALUATION_COMPANIONS, attempt_keys=keys, fill_only=True,
            ))
        summary = {key: {k: v for k, v in mv._summarize(values).items() if k != "items"}
                   for key, values in actions.items()}
        return {"start": start, "end": end, "days": len(days), "db": str(db_path), **summary,
                "uncovered": {key: sorted(days - source_days) for key, source_days in
                              (("margin", margin_days), ("csi", csi.keys()), ("treasury_10y", bonds.keys()))},
                "unexpected_dates": {key: sorted(d for d in source_days - days if start <= d <= end)
                                     for key, source_days in (("margin", margin_days), ("csi", csi.keys()),
                                                              ("treasury_10y", bonds.keys()))}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("--db 必须指向现有数据库")
    result = replay(args.db, args.manifest, args.start, args.end)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 2 if any(result[key]["conflicts"] for key in ("margin", "valuation")) else 0


if __name__ == "__main__":
    raise SystemExit(main())

"""按交易日归档全市场两融余额与沪深300逐日估值,供每日复盘历史态离线读取。

设计边界(与页面/Agent 共用同一份事实):

* **两融余额**来自东方财富数据中心 ``RPTA_RZRQ_LSHJ``(全市场逐日汇总),
  字段 ``RZRQYE / RZYE / RQYE / RZMRE / RZJME / RZYEZB``。近期同步取一页,
  历史按日期范围固定分页，每页最多 250 条；T 日数据通常 T+1 披露。
* **沪深300估值**来自中证指数官网 ``000300indicator.xls``(总股本口径
  ``P/E1`` 与 ``D/P1``,计算用股本口径单列)。该文件当前只给最近约 20 个
  交易日,逐日累积后历史区间才会变长;文件里没有的日期保持缺失。
* **10 年国债**来自中债国债收益率曲线，按自己的日期窗口分段采集。与估值精确
  匹配同日后才能计算利差。中债某日失败时保留同日上次成功值(标 retained)。
* 事实写入既有 ``vra_review_close(trade_date,kind,payload)`` 小型按日事实表,
  原件按 SHA-256 归档，旧值修订归档到独立小表。数据库沿用 WAL。写入使用
  ``BEGIN IMMEDIATE`` + busy_timeout,同一天内容相同不写,值变化时递增
  ``revision`` 并保留 ``first_fetched_at`` 与上一版 ``data_digest``。
* 回补只写显式传入的 ``--db``;默认路径仅用于正常同步,测试/验收必须传隔离库。

命令行::

    python -m stock_market.margin_valuation --db .local/market/data/market.sqlite \
        backfill --start 2026-11-13 --end 2026-12-10
    python -m stock_market.margin_valuation sync --day 2026-12-10 --lookback 10

``backfill`` 会先读 SQLite 里的交易所交易日历,只落交易日;源里出现周末/节假日
或日历外日期时跳过并计入 ``unexpected_dates``,不会把它们写成 0。
"""
from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import math
import os
import sqlite3
import sys
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo
from stock_market.objects import atomic_bytes
from stock_market.payload_codec import decode_payload_json, encode_payload

PROJECT = Path(__file__).resolve().parents[1]
DATA_SCRIPTS = PROJECT / ".agents/skills/data-access/scripts"
MARGIN_KIND = "margin_balance"
VALUATION_KIND = "index_valuation"
INDEX_CODE = "000300"
INDEX_NAME = "沪深300"
MARGIN_DAYS_MAX = 250
HISTORY_START = "2014-12-01"
MARGIN_REPORT = "RPTA_RZRQ_LSHJ"
MARGIN_COLUMNS = dict(zip(
    ("rzrqye", "rzye", "rqye", "rzmre", "rzjme", "rzye_float_pct"),
    ("RZRQYE", "RZYE", "RQYE", "RZMRE", "RZJME", "RZYEZB"),
))
BOND_SEGMENT_DAYS = 92
MARGIN_SOURCE = "eastmoney"
VALUATION_SOURCE = "csindex"
CSINDEX_PERF_SOURCE = "csindex_perf"
BOND_SOURCE = "chinabond"
MARGIN_ENDPOINT = "datacenter RPTA_RZRQ_LSHJ"
VALUATION_ENDPOINT = "csindex 000300indicator.xls"
CSINDEX_PERF_ENDPOINT = "csindex perf/index-perf"
BOND_ENDPOINT = "chinabond treasury 10y"
MARGIN_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPTA_RZRQ_LSHJ"
VALUATION_URL = (
    "https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/file/"
    f"autofile/indicator/{INDEX_CODE}indicator.xls"
)
CSINDEX_PERF_URL = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
INDEX_TRI_CODE = "H00300"
PERF_VALUATION_KEYS = ("pe_perf_ttm", "dividend_yield_tri_1y_percent")
SHANGHAI = ZoneInfo("Asia/Shanghai")


class FactError(RuntimeError):
    """源/库状态不满足“完整事实”的要求;调用方应保留缺口而不是写 0。"""


def default_db() -> Path:
    root = Path(
        os.environ.get("VRA_MARKET_ROOT")
        or (Path(os.environ.get("VRA_DATA_ROOT") or PROJECT / ".local") / "market")
    ).resolve()
    return root / "data/market.sqlite"


def _data_scripts() -> None:
    if str(DATA_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(DATA_SCRIPTS))


def _sh_now() -> str:
    return datetime.now(SHANGHAI).isoformat(timespec="seconds")


def _as_day(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()[:10].replace("/", "-")
    if len(text) != 10:
        return None
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def _as_float(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _as_int(value: Any) -> int | None:
    number = _as_float(value)
    return int(number) if number is not None else None


def _capture(raw_dir: Path | None, source: str, endpoint: str):
    _data_scripts()
    from sources._http import capture

    return capture(str(raw_dir) if raw_dir is not None else None, source, endpoint)


@dataclass
class FetchResult:
    rows: list[dict[str, Any]]
    raw_refs: list[dict[str, Any]]
    source_url: str | None
    fetched_at: str
    row_refs: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    def refs_for(self, day: str) -> list[dict[str, Any]]:
        return self.row_refs.get(day, self.raw_refs)


def _margin_page(start: str, end: str, page: int, page_size: int,
                 raw_dir: Path | None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    _data_scripts()
    from sources._http import em_json

    with _capture(raw_dir, MARGIN_SOURCE, MARGIN_REPORT) as cap:
        result = em_json(
            MARGIN_URL.split("?")[0],
            params={"reportName": MARGIN_REPORT, "columns": "ALL",
                    "filter": f"(DIM_DATE>='{start}')(DIM_DATE<='{end}')",
                    "pageNumber": page, "pageSize": page_size, "sortColumns": "DIM_DATE",
                    "sortTypes": "-1", "source": "WEB", "client": "WEB"},
        )
    return result, list(cap.raws)


def _checked_margin_pages(pages, start: str, end: str, page_size: int) -> FetchResult:
    """Validate the complete date-pinned page set before yielding any fact candidate."""
    rows: list[dict[str, Any]] = []
    refs: list[dict[str, Any]] = []
    row_refs: dict[str, list[dict[str, Any]]] = {}
    count: int | None = None
    page_count = 0
    previous_day: str | None = None
    consumed = 0
    for index, (response, page_refs) in enumerate(pages, 1):
        consumed = index
        if not isinstance(response, dict):
            raise FactError(f"东财两融第 {index} 页不是 JSON 对象")
        if index == 1 and response.get("code") == 9201:
            return FetchResult([], page_refs, MARGIN_URL, _sh_now())
        result = response.get("result")
        if response.get("code") != 0 or response.get("success") is not True or not isinstance(result, dict):
            raise FactError(f"东财两融第 {index} 页失败，code={response.get('code')}")
        total, n_pages, data = result.get("count"), result.get("pages"), result.get("data")
        if (type(total) is not int or total <= 0 or type(n_pages) is not int
                or n_pages != (total + page_size - 1) // page_size
                or not isinstance(data, list) or not 1 <= index <= n_pages
                or len(data) != min(page_size, total - (index - 1) * page_size)):
            raise FactError(f"东财两融第 {index} 页记录数或总页数不符")
        if count is None:
            count, page_count = total, n_pages
        elif (count, page_count) != (total, n_pages):
            raise FactError(f"东财两融第 {index} 页分页总数漂移")
        refs.extend(page_refs)
        for rec in data:
            day = _as_day(rec.get("DIM_DATE")) if isinstance(rec, dict) else None
            if day is None or not start <= day <= end or (previous_day is not None and day >= previous_day):
                raise FactError(f"东财两融第 {index} 页存在错日、重复或顺序漂移: {day}")
            previous_day = day
            rows.append({"date": day, **{key: _as_float(rec.get(column)) for key, column in MARGIN_COLUMNS.items()}})
            row_refs[day] = page_refs
    if count != len(rows) or consumed != page_count:
        raise FactError(f"东财两融分页未取全: {consumed}/{page_count} 页, {len(rows)}/{count} 行")
    return FetchResult(list(reversed(rows)), refs, MARGIN_URL, _sh_now(), row_refs)


def fetch_margin_history(start: str, end: str, page_size: int = MARGIN_DAYS_MAX,
                         *, raw_dir: Path | None = None) -> FetchResult:
    page_size = max(5, min(int(page_size), MARGIN_DAYS_MAX))

    def pages():
        first, refs = _margin_page(start, end, 1, page_size, raw_dir)
        yield first, refs
        for page in range(2, first["result"]["pages"] + 1):
            yield _margin_page(start, end, page, page_size, raw_dir)

    return _checked_margin_pages(pages(), start, end, page_size)


def fetch_margin(days: int = MARGIN_DAYS_MAX, *, raw_dir: Path | None = None) -> FetchResult:
    """东财全市场两融逐日汇总;返回所有原始字段,不在源层做任何推算。"""
    _data_scripts()
    from sources.eastmoney import market_margin_history

    days = max(5, min(int(days), MARGIN_DAYS_MAX))
    with _capture(raw_dir, MARGIN_SOURCE, "market_margin_history") as cap:
        raw = market_margin_history(days)
    rows: list[dict[str, Any]] = []
    for row in raw:
        day = _as_day(row.get("date"))
        if not day:
            continue
        rows.append(
            {
                "date": day,
                "rzrqye": _as_float(row.get("rzrqye")),
                "rzye": _as_float(row.get("rzye")),
                "rqye": _as_float(row.get("rqye")),
                "rzmre": _as_float(row.get("rzmre")),
                "rzjme": _as_float(row.get("rzjme")),
                "rzye_float_pct": _as_float(row.get("rzye_float_pct")),
                "_raw": row.get("_raw"),
            }
        )
    rows.sort(key=lambda r: r["date"])
    return FetchResult(
        rows=rows,
        raw_refs=list(cap.raws),
        source_url=MARGIN_URL,
        fetched_at=_sh_now(),
    )


def fetch_valuation(*, raw_dir: Path | None = None) -> FetchResult:
    """中证官网 000300 指标文件;只保留总股本/计算用股本两套官方字段。"""
    _data_scripts()
    from sources.astock_ported import index_valuation

    with _capture(raw_dir, VALUATION_SOURCE, "index_valuation") as cap:
        frame = index_valuation(INDEX_CODE)
    rows: list[dict[str, Any]] = []
    source_url = VALUATION_URL
    fetched_at = _sh_now()
    for rec in frame.to_dict("records"):
        day = _as_day(rec.get("date"))
        if not day:
            continue
        code = str(rec.get("index_code") or "").zfill(6)
        if code != INDEX_CODE:
            raise FactError(f"中证估值文件返回了不同指数: {code}")
        rows.append(
            {
                "date": day,
                "index_code": INDEX_CODE,
                "pe_total": _as_float(rec.get("pe_total")),
                "pe_calculation": _as_float(rec.get("pe_calculation")),
                "dividend_yield_total_percent": _as_float(rec.get("dividend_yield_total_percent")),
                "dividend_yield_calculation_percent": _as_float(rec.get("dividend_yield_calculation_percent")),
            }
        )
        source_url = str(rec.get("source_url") or source_url)
        stamp = str(rec.get("fetched_at") or "")
        if stamp:
            fetched_at = stamp
    rows.sort(key=lambda r: r["date"])
    return FetchResult(
        rows=rows,
        raw_refs=list(cap.raws),
        source_url=source_url,
        fetched_at=_normalize_stamp(fetched_at),
    )


def fetch_treasury_10y(start: str, end: str, *, raw_dir: Path | None = None) -> FetchResult:
    """中债国债收益率曲线,只取 10 年档;按日返回。"""
    _data_scripts()
    from sources.astock_defaults import chinabond_yield_curve

    with _capture(raw_dir, BOND_SOURCE, "chinabond_yield_curve") as cap:
        frame = chinabond_yield_curve(start, end, "treasury")
    out: dict[str, float | None] = {}
    source_url: str | None = None
    fetched_at = _sh_now()
    for rec in frame.to_dict("records"):
        day = _as_day(rec.get("date"))
        if not day:
            continue
        out[day] = _as_float(rec.get("10y"))
        source_url = str(rec.get("source_url") or source_url or "")
        stamp = str(rec.get("fetched_at") or "")
        if stamp:
            fetched_at = stamp
    rows = [{"date": d, "treasury_10y_percent": out[d]} for d in sorted(out)]
    return FetchResult(
        rows=rows,
        raw_refs=list(cap.raws),
        source_url=source_url,
        fetched_at=_normalize_stamp(fetched_at),
    )


def _csindex_perf_day(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    if len(s) == 8 and s.isdigit():
        s = f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return _as_day(s)


def _one_year_prior(day_str: str) -> str:
    d = date.fromisoformat(day_str)
    try:
        return d.replace(year=d.year - 1).isoformat()
    except ValueError:
        return d.replace(year=d.year - 1, month=2, day=28).isoformat()


def _default_perf_http_get(url: str) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; VibeAStock/2.0)",
            "Referer": "https://www.csindex.com.cn/",
            "Accept": "application/json, text/plain, */*",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read()


def fetch_csindex_perf_history(
    start: str,
    end: str,
    *,
    raw_dir: Path | None = None,
    http_get=None,
) -> FetchResult:
    """Fetch CSI 300 (000300) and CSI 300 TRI (H00300) from CSIndex zero-auth perf/index-perf.

    Fetches 1 extra calendar year before `start` so trailing 1Y TRI/PI implied dividend yield:
        ((H00300_t / H00300_{t-1y}) / (000300_t / 000300_{t-1y}) - 1) * 100
    can be computed deterministically for every trading day in [start, end].
    """
    start_day = _as_day(start)
    end_day = _as_day(end)
    if not start_day or not end_day or start_day > end_day:
        raise FactError(f"无效的中证历史区间: {start} ~ {end}")
    getter = http_get or _default_perf_http_get
    fetch_start = (date.fromisoformat(_one_year_prior(start_day)) - timedelta(days=20)).isoformat()
    series: dict[str, dict[str, dict[str, float | None]]] = {INDEX_CODE: {}, INDEX_TRI_CODE: {}}
    raw_refs: list[dict[str, Any]] = []
    row_refs: dict[str, list[dict[str, Any]]] = {}
    fetched_at = _sh_now()

    for code in (INDEX_CODE, INDEX_TRI_CODE):
        # Chunk by <= 730 days to avoid upstream truncation on long spans
        for seg_start, seg_end in _intervals(fetch_start, end_day, length=730):
            qs = urllib.parse.urlencode({
                "indexCode": code,
                "startDate": seg_start.replace("-", ""),
                "endDate": seg_end.replace("-", ""),
            })
            url = f"{CSINDEX_PERF_URL}?{qs}"
            body = getter(url)
            digest = hashlib.sha256(body).hexdigest()
            ref: dict[str, Any] = {
                "source": CSINDEX_PERF_SOURCE,
                "endpoint": CSINDEX_PERF_ENDPOINT,
                "url": url,
                "sha256": digest,
                "bytes": len(body),
                "fetched_at": fetched_at,
            }
            if raw_dir is not None:
                raw_sub = raw_dir / "raw"
                raw_sub.mkdir(parents=True, exist_ok=True)
                fname = f"csindex-perf-{code}-{seg_start}-{seg_end}-{digest[:12]}.json"
                atomic_bytes(raw_sub / fname, body, durable=True)
                ref["raw_ref"] = f"raw/{fname}"
            raw_refs.append(ref)
            try:
                payload = json.loads(body.decode("utf-8"))
            except Exception as exc:
                raise FactError(f"中证 perf/index-perf JSON 解析失败 ({code}): {exc}") from exc
            if not isinstance(payload, dict) or str(payload.get("code")) != "200":
                raise FactError(f"中证 perf/index-perf 返回错误 ({code}): code={payload.get('code') if isinstance(payload, dict) else type(payload)}")
            items = payload.get("data")
            if not isinstance(items, list):
                continue
            for rec in items:
                if not isinstance(rec, dict):
                    continue
                day = _csindex_perf_day(rec.get("tradeDate"))
                if not day:
                    continue
                series[code][day] = {
                    "close": _as_float(rec.get("close")),
                    "peg": _as_float(rec.get("peg")),
                }
                if start_day <= day <= end_day:
                    row_refs.setdefault(day, []).append(ref)

    common_days = sorted(
        d for d in series[INDEX_CODE]
        if d in series[INDEX_TRI_CODE]
        and (series[INDEX_CODE][d].get("close") or 0) > 0
        and (series[INDEX_TRI_CODE][d].get("close") or 0) > 0
    )
    rows: list[dict[str, Any]] = []
    for day in sorted(d for d in series[INDEX_CODE] if start_day <= d <= end_day):
        pi_rec = series[INDEX_CODE][day]
        pe_perf = pi_rec.get("peg")
        pi_close = pi_rec.get("close")
        tri_rec = series[INDEX_TRI_CODE].get(day) or {}
        tri_close = tri_rec.get("close")
        dy_tri: float | None = None
        base_day: str | None = None
        if pi_close and pi_close > 0 and tri_close and tri_close > 0 and common_days:
            target_prior = _one_year_prior(day)
            idx = bisect.bisect_right(common_days, target_prior) - 1
            if idx >= 0:
                cand = common_days[idx]
                gap_days = (date.fromisoformat(target_prior) - date.fromisoformat(cand)).days
                if 0 <= gap_days <= 35:
                    base_pi = series[INDEX_CODE][cand].get("close")
                    base_tri = series[INDEX_TRI_CODE][cand].get("close")
                    if base_pi and base_pi > 0 and base_tri and base_tri > 0:
                        implied = ((tri_close / base_tri) / (pi_close / base_pi) - 1.0) * 100.0
                        if math.isfinite(implied):
                            dy_tri = round(implied, 4)
                            base_day = cand
        rows.append({
            "date": day,
            "pe_perf_ttm": pe_perf,
            "dividend_yield_tri_1y_percent": dy_tri,
            "tri_base_date": base_day,
        })
    return FetchResult(
        rows=rows,
        raw_refs=raw_refs,
        source_url=CSINDEX_PERF_URL,
        fetched_at=fetched_at,
        row_refs=row_refs,
    )


def _perf_missing_days(db: sqlite3.Connection, start: str, end: str) -> list[str]:
    """Return SSE trading days in [start, end] that lack BOTH pe_total AND pe_perf_ttm."""
    missing: list[str] = []
    for day, raw in db.execute(
        "SELECT c.day, v.payload FROM calendar_day c "
        "LEFT JOIN vra_review_close v ON v.trade_date=c.day AND v.kind=? "
        "WHERE c.calendar_code='SSE' AND c.session IN ('full','half') "
        "AND c.day BETWEEN ? AND ? ORDER BY c.day",
        (VALUATION_KIND, start, end),
    ):
        p = (decode_payload_json(raw) or {}) if raw else {}
        if _as_float(p.get("pe_total")) is not None:
            continue
        if _as_float(p.get("pe_perf_ttm")) is not None:
            continue
        missing.append(str(day))
    return missing


def backfill_csindex_perf(
    db_path: Path,
    start: str,
    end: str,
    *,
    raw_dir: Path | None = None,
    evidence_mode: str = "hash_only",
    http_get=None,
) -> dict[str, Any]:
    """Backfill pe_perf_ttm and dividend_yield_tri_1y_percent into vra_review_close(index_valuation).

    Strictly skips dates that already have pe_total or pe_perf_ttm (0 fetches when nothing missing).
    NEVER overwrites or modifies official XLS fields (pe_total, pe_calculation,
    dividend_yield_total_percent, dividend_yield_calculation_percent) or treasury_10y_percent.
    """
    start_day = _as_day(start)
    end_day = _as_day(end)
    if not start_day or not end_day or start_day > end_day:
        raise FactError(f"无效的中证历史区间: {start} ~ {end}")
    db = _connect(db_path)
    temp_capture = None
    try:
        missing = _perf_missing_days(db, start_day, end_day)
        if not missing:
            return {
                "db": str(db_path),
                "start": start_day,
                "end": end_day,
                "missing": 0,
                "written": 0,
                "skipped": True,
                "fetches": 0,
            }
        capture_dir = raw_dir
        if capture_dir is None and evidence_mode == "full_archive":
            from tempfile import TemporaryDirectory
            temp_capture = TemporaryDirectory(prefix="vra-csindex-perf-")
            capture_dir = Path(temp_capture.name)
        result = fetch_csindex_perf_history(
            missing[0], missing[-1],
            raw_dir=capture_dir if evidence_mode == "full_archive" else None,
            http_get=http_get,
        )
        if evidence_mode == "full_archive" and capture_dir is not None:
            archive = db_path.parent / "raw" / "margin-valuation"
            result = archive_fetch(result, CSINDEX_PERF_SOURCE, capture_dir, archive)
        by_day = {r["date"]: r for r in result.rows}
        written = 0
        identical = 0
        missing_set = set(missing)
        db.execute("BEGIN IMMEDIATE")
        try:
            for day in missing:
                rec = by_day.get(day)
                if not rec:
                    continue
                pe_perf = rec.get("pe_perf_ttm")
                dy_tri = rec.get("dividend_yield_tri_1y_percent")
                if pe_perf is None and dy_tri is None:
                    continue
                existing_row = db.execute(
                    "SELECT payload FROM vra_review_close WHERE trade_date=? AND kind=?",
                    (day, VALUATION_KIND),
                ).fetchone()
                old = decode_payload_json(existing_row[0]) if existing_row else None
                # Double-check inside transaction: never touch a day that already has pe_total or pe_perf_ttm
                if old and (_as_float(old.get("pe_total")) is not None or _as_float(old.get("pe_perf_ttm")) is not None):
                    identical += 1
                    continue
                refs = result.refs_for(day)
                attempt = result.fetched_at
                if old is None:
                    payload: dict[str, Any] = {
                        "schema": 2,
                        "kind": VALUATION_KIND,
                        "date": day,
                        "market": "CN",
                        "market_label": "沪深300（跨沪深两市）",
                        "unit_pe": "倍",
                        "unit_yield": "%",
                        "index_code": INDEX_CODE,
                        "index_name": INDEX_NAME,
                        "pe_total": None,
                        "pe_calculation": None,
                        "dividend_yield_total_percent": None,
                        "dividend_yield_calculation_percent": None,
                        "treasury_10y_percent": None,
                        "treasury_10y_date": None,
                        "pe_perf_ttm": pe_perf,
                        "dividend_yield_tri_1y_percent": dy_tri,
                        "metrics": {},
                        "metric_states": {
                            "pe_total": "missing",
                            "pe_calculation": "missing",
                            "dividend_yield_total_percent": "missing",
                            "dividend_yield_calculation_percent": "missing",
                            "treasury_10y_percent": "missing",
                        },
                        "retained_metrics": [],
                        "missing": list(VALUATION_KEYS),
                        "errors": {},
                        "status": "partial",
                        "source": CSINDEX_PERF_SOURCE,
                        "source_url": CSINDEX_PERF_URL,
                        "source_refs": [],
                        "fetched_at": attempt,
                        "first_fetched_at": attempt,
                        "last_attempt_at": attempt,
                        "revision": 1,
                        "value_revision": 1,
                    }
                else:
                    payload = dict(old)
                    payload["metrics"] = dict(old.get("metrics") or {})
                    payload["metric_states"] = dict(old.get("metric_states") or {})
                    payload["pe_perf_ttm"] = pe_perf
                    payload["dividend_yield_tri_1y_percent"] = dy_tri
                    payload["revision"] = int(old.get("revision") or 0) + 1
                    payload["last_attempt_at"] = attempt
                for perf_key, val in (("pe_perf_ttm", pe_perf), ("dividend_yield_tri_1y_percent", dy_tri)):
                    st = "observed" if val is not None else "missing"
                    payload["metric_states"][perf_key] = st
                    payload["metrics"][perf_key] = {
                        "value": val,
                        "state": st,
                        "revision": 1 if val is not None else 0,
                        "observed_at": attempt if val is not None else None,
                        "source": CSINDEX_PERF_SOURCE,
                        "source_url": CSINDEX_PERF_URL,
                        "source_refs": refs,
                    }
                payload["source_refs"] = _dedupe_refs([*(payload.get("source_refs") or []), *refs])
                body = _canonical(payload)
                db.execute(
                    "INSERT INTO vra_review_close VALUES (?,?,?) "
                    "ON CONFLICT(trade_date,kind) DO UPDATE SET payload=excluded.payload",
                    (day, VALUATION_KIND, encode_payload(body)),
                )
                written += 1
            db.execute("COMMIT")
        except BaseException:
            try:
                db.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        return {
            "db": str(db_path),
            "start": start_day,
            "end": end_day,
            "missing": len(missing_set),
            "written": written,
            "identical": identical,
            "skipped": False,
            "fetches": len(result.raw_refs),
        }
    finally:
        db.close()
        if temp_capture is not None:
            temp_capture.cleanup()


def _normalize_stamp(stamp: str) -> str:
    """把源里的 UTC/无时区时间统一成北京时间 ISO,页面与事实里只出现一种写法。"""
    try:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return _sh_now()
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=SHANGHAI)
    return parsed.astimezone(SHANGHAI).isoformat(timespec="seconds")


def _canonical(data: dict[str, Any]) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _data_digest(data: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical(data).encode("utf-8")).hexdigest()


def _connect(db_path: Path) -> sqlite3.Connection:
    if not db_path.exists():
        raise FactError(f"数据库不存在: {db_path}")
    db = sqlite3.connect(db_path)
    try:
        mode = db.execute("PRAGMA journal_mode=WAL").fetchone()
        if not mode or str(mode[0]).lower() != "wal":
            raise FactError(f"数据库无法启用 WAL: {db_path}")
        db.execute(f"PRAGMA busy_timeout={int(os.environ.get('VRA_FACTS_BUSY_TIMEOUT', '5000'))}")
        db.execute("PRAGMA journal_size_limit=8388608")
        db.execute(
            "CREATE TABLE IF NOT EXISTS vra_review_close (trade_date TEXT, kind TEXT, payload TEXT, "
            "PRIMARY KEY(trade_date,kind)) WITHOUT ROWID"
        )
        return db
    except BaseException:
        db.close()
        raise


def _calendar_days(db: sqlite3.Connection, start: str, end: str) -> list[str]:
    rows = db.execute(
        "SELECT day FROM calendar_day WHERE calendar_code='SSE' AND session IN ('full','half') "
        "AND day BETWEEN ? AND ? ORDER BY day",
        (start, end),
    ).fetchall()
    return [str(r[0]) for r in rows]


def _metric_map_legacy(old: dict[str, Any] | None, keys: list[str],
                       companions: dict[str, tuple[str, ...]]) -> dict[str, dict[str, Any]]:
    """把旧 payload 的扁平字段规范成 per-metric 结构;不改变旧值。"""
    out: dict[str, dict[str, Any]] = {}
    if not old:
        return out
    stored = old.get("metrics") if isinstance(old.get("metrics"), dict) else {}
    for key in keys:
        item = stored.get(key)
        if not isinstance(item, dict):
            value = old.get(key)
            # Legacy valuation payloads carried both sources in one list.
            legacy_source = old.get("source")
            legacy_url = old.get("source_url")
            legacy_refs = old.get("source_refs") or []
            if old.get("kind") == VALUATION_KIND:
                legacy_source = BOND_SOURCE if key == "treasury_10y_percent" else VALUATION_SOURCE
                matched = [r for r in legacy_refs if isinstance(r, dict) and
                           legacy_source in (str(r.get("url")) + str(r.get("raw_ref")))]
                if matched:
                    legacy_refs = matched
                    legacy_url = matched[0].get("url") or legacy_url
                elif key == "treasury_10y_percent":
                    legacy_url = old.get("treasury_source_url")
            item = {
                "value": value,
                "state": "observed" if value is not None else "missing",
                "revision": 1 if value is not None else 0,
                "observed_at": old.get("fetched_at"),
                "source": legacy_source,
                "source_url": legacy_url,
                "source_refs": legacy_refs,
            }
        item = dict(item)
        comps: dict[str, Any] = {}
        for comp in companions.get(key, ()):
            have = item.get("companions") if isinstance(item.get("companions"), dict) else {}
            comps[comp] = have.get(comp) if comp in have else old.get(comp)
        if comps:
            item["companions"] = comps
        out[key] = item
    return out


def _dedupe_refs(refs: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for ref in refs:
        if not isinstance(ref, dict):
            continue
        key = _canonical({k: ref.get(k) for k in ("raw_ref", "sha256", "url", "kind")})
        if key in seen:
            continue
        seen.add(key)
        out.append(dict(ref))
    return out


def write_fact(
    db: sqlite3.Connection,
    kind: str,
    day: str,
    data: dict[str, Any],
    *,
    status: str = "observed",
    missing: Iterable[str] = (),
    source: str,
    source_url: str | None,
    source_refs: Iterable[dict[str, Any]] = (),
    fetched_at: str,
    schema: int = 1,
    digest_keys: Iterable[str] | None = None,
    value_keys: Iterable[str] | None = None,
    metric_states: dict[str, str] | None = None,
    metric_errors: dict[str, str] | None = None,
    metric_sources: dict[str, dict[str, Any]] | None = None,
    metric_companions: dict[str, Iterable[str]] | None = None,
    attempt_day: str | None = None,
    retain_missing: bool = True,
    attempt_keys: Iterable[str] | None = None,
    fill_only: bool = False,
) -> dict[str, Any]:
    """同日同 kind 的 per-metric upsert。

    - 本次成功返回的指标:值变化才递增该指标的 ``revision``;同值重抓不写。
    - 本次采集失败/缺行:保留**同一交易日、同一指标**上一次成功值,记
      ``state=retained``、``last_attempt``、错误文本和旧来源引用;不跨日补,
      也不把旧值伪装成本次 observed。
    - 独立指标(例如 PE)本次有值就更新,不因为另一个指标(例如中债 10Y)
      失败而阻塞。
    - 重复读写:值/状态/错误/尝试日都相同则不写;尝试日变化时最多每天写一次。
    """
    keys = list(value_keys or digest_keys or [])
    if not keys:
        raise FactError("write_fact 需要 value_keys/digest_keys;不能把元数据当指标")
    selected = set(keys if attempt_keys is None else attempt_keys)
    companions = {k: tuple(v) for k, v in (metric_companions or {}).items()}
    body_data = {k: v for k, v in data.items() if k not in {"fetched_at", "data_digest", "revision"}}
    attempt = _normalize_stamp(fetched_at)
    attempt_day = attempt_day or attempt[:10]
    states_in = metric_states or {}
    errors_in = metric_errors or {}
    src_in = metric_sources or {}
    source_refs = list(source_refs)
    source_in = {key: src_in.get(key) or {"source": source, "source_url": source_url,
                                          "source_refs": list(source_refs)} for key in keys}

    db.execute("BEGIN IMMEDIATE")
    try:
        old_row = db.execute(
            "SELECT payload FROM vra_review_close WHERE trade_date=? AND kind=?", (day, kind)
        ).fetchone()
        old: dict[str, Any] | None = None
        if old_row:
            try:
                old = decode_payload_json(old_row[0])
            except (TypeError, ValueError) as exc:
                raise FactError(f"{day} {kind} 已有事实不是 JSON,拒绝覆盖") from exc
            if not isinstance(old, dict) or old.get("date") != day or old.get("kind") != kind:
                raise FactError(f"{day} {kind} 已有事实日期/种类不符,拒绝覆盖")

        old_metrics = _metric_map_legacy(old, keys, companions)
        effective: dict[str, Any] = {}
        metrics: dict[str, dict[str, Any]] = {}
        value_changes: list[str] = []
        state_changes: list[str] = []
        recovered: list[str] = []
        retained: list[str] = []
        failed: list[str] = []
        conflicts: list[str] = []

        for key in keys:
            new_value = body_data.get(key)
            requested = states_in.get(key)
            if requested is None:
                requested = "observed" if new_value is not None else "missing_row"
            # 源同时给了错误和值:值优先,但错误仍记在尝试记录里。
            if new_value is not None:
                requested = "observed"
            oldm = old_metrics.get(key) or {}
            old_value = oldm.get("value")
            old_state = str(oldm.get("state") or ("observed" if old_value is not None else "missing"))
            old_revision = int(oldm.get("revision") or 0)
            old_observed = oldm.get("observed_at")
            old_refs = oldm.get("source_refs") or []
            src = source_in.get(key) or {}
            metric_attempt = _normalize_stamp(src.get("fetched_at") or attempt)
            metric_day = attempt_day if not src.get("fetched_at") else metric_attempt[:10]
            evidence_update = (fill_only and old_value == new_value and new_value is not None
                               and (old_state != "observed" or not old_refs))
            wrong_companion = any((oldm.get("companions") or {}).get(comp) != body_data.get(comp)
                                  for comp in companions.get(key, ()) if body_data.get(comp) is not None)
            stale = bool(old_observed and metric_attempt < _normalize_stamp(old_observed))
            if key in selected and new_value is not None and old_value is not None and old_value != new_value:
                if fill_only or stale:
                    conflicts.append(key)
            if key not in selected or key in conflicts or (old_value is not None and (
                (fill_only and not evidence_update and not wrong_companion) or (not fill_only and stale)
            )):
                meta = oldm or {"value": None, "state": "missing", "revision": 0,
                                "observed_at": None, "source": src.get("source"),
                                "source_url": src.get("source_url"), "source_refs": []}
                metrics[key] = meta
                effective[key] = meta.get("value")
                effective.update(meta.get("companions") or {})
                if meta["state"] == "retained":
                    retained.append(key)
                if meta.get("value") is None:
                    failed.append(key)
                continue

            if requested == "observed" and new_value is not None:
                value_changed = old_value is None or new_value != old_value
                state_changed = old_state != "observed"
                if value_changed:
                    revision = old_revision + 1
                    previous_value = old_value
                    previous_observed = old_observed
                    observed_at = metric_attempt
                    refs = src.get("source_refs") or []
                    source_now = src.get("source") or source
                    url_now = src.get("source_url") if "source_url" in src else source_url
                    value_changes.append(key)
                    if old is not None and old_state != "observed":
                        recovered.append(key)
                elif state_changed or evidence_update or wrong_companion:
                    # 同值恢复:值没有修订,但状态从 retained/missing 回到 observed。
                    revision = old_revision
                    previous_value = oldm.get("previous_value")
                    previous_observed = oldm.get("previous_observed_at")
                    # Recovery is a new successful observation even when the value is unchanged.
                    observed_at = metric_attempt
                    refs = src.get("source_refs") or []
                    source_now = src.get("source") or source
                    url_now = src.get("source_url")
                    recovered.append(key)
                else:
                    revision = old_revision
                    previous_value = oldm.get("previous_value")
                    previous_observed = oldm.get("previous_observed_at")
                    observed_at = old_observed or metric_attempt
                    refs = old_refs
                    source_now = oldm.get("source") or src.get("source") or source
                    url_now = oldm.get("source_url") if oldm.get("source_url") is not None else (src.get("source_url") if "source_url" in src else source_url)
                meta: dict[str, Any] = {
                    "value": new_value, "state": "observed", "revision": revision,
                    "observed_at": observed_at, "source": source_now, "source_url": url_now,
                    "source_refs": refs, "previous_value": previous_value,
                    "previous_observed_at": previous_observed,
                    "last_attempt": {"at": metric_attempt, "day": metric_day, "state": "observed", "error": errors_in.get(key)},
                }
                if state_changed:
                    state_changes.append(key)
                if not (value_changed or state_changed or evidence_update or wrong_companion) and (
                    (oldm.get("last_attempt") or {}).get("error") == errors_in.get(key)
                ):
                    meta = dict(oldm)
                effective[key] = new_value
            else:
                error = errors_in.get(key)
                if old_value is not None and retain_missing:
                    retained.append(key)
                    meta = {
                        "value": old_value, "state": "retained", "revision": old_revision,
                        "observed_at": old_observed, "source": oldm.get("source") or src.get("source") or source,
                        "source_url": oldm.get("source_url") if oldm.get("source_url") is not None else (src.get("source_url") if "source_url" in src else source_url),
                        "source_refs": old_refs,
                        "last_attempt": {"at": metric_attempt, "day": metric_day, "state": requested, "error": error},
                        "retained_since": oldm.get("retained_since") or metric_attempt,
                        "previous_value": oldm.get("previous_value"),
                        "previous_observed_at": oldm.get("previous_observed_at"),
                    }
                    effective[key] = old_value
                    old_attempt = oldm.get("last_attempt") if isinstance(oldm.get("last_attempt"), dict) else {}
                    if (old_state != "retained" or old_attempt.get("state") != requested
                            or old_attempt.get("error") != error or old_attempt.get("day") != metric_day):
                        changed = True
                    else:
                        changed = False
                else:
                    failed.append(key)
                    meta = {
                        "value": None, "state": "failed" if requested == "failed" else "missing",
                        "revision": old_revision, "observed_at": None,
                        "source": src.get("source") or source,
                        "source_url": src.get("source_url") if "source_url" in src else source_url,
                        "source_refs": [],
                        "last_attempt": {"at": metric_attempt, "day": metric_day, "state": requested, "error": error},
                        "previous_value": old_value, "previous_observed_at": old_observed,
                    }
                    effective[key] = None
                    old_attempt = oldm.get("last_attempt") if isinstance(oldm.get("last_attempt"), dict) else {}
                    changed = (old is None or old_state != meta["state"]
                               or old_attempt.get("state") != requested
                               or old_attempt.get("error") != error
                               or old_attempt.get("day") != metric_day)
                if changed:
                    state_changes.append(key)
                # per-metric changed flag is folded below

            if meta["state"] != "observed":
                meta.setdefault("last_attempt", {}).update({
                    "source_url": src.get("source_url"),
                    "source_refs": src.get("source_refs") or [],
                })
            # companion fields follow the metric state; never mix another day's value.
            comps: dict[str, Any] = {}
            for comp in companions.get(key, ()):
                if meta["state"] == "observed":
                    comp_value = body_data.get(comp) if body_data.get(comp) is not None else (
                        (oldm.get("companions") or {}).get(comp) if isinstance(oldm.get("companions"), dict)
                        else (old.get(comp) if old else None)
                    )
                elif meta["state"] == "retained":
                    comp_value = ((oldm.get("companions") or {}).get(comp)
                                  if isinstance(oldm.get("companions"), dict)
                                  else (old.get(comp) if old else None))
                else:
                    comp_value = None
                comps[comp] = comp_value
                effective[comp] = comp_value
            if comps:
                meta["companions"] = comps
            metrics[key] = meta

        # 汇总是否要写:值、状态、错误、尝试日任一变化即写;否则完全幂等。
        changed = False
        if old is None:
            changed = True
        else:
            old_by_key = {k: old_metrics.get(k) or {} for k in keys}
            for key in keys:
                if key not in selected:
                    continue
                nm, om = metrics[key], old_by_key.get(key) or {}
                if nm.get("value") != om.get("value"):
                    changed = True; break
                if nm.get("state") != om.get("state"):
                    changed = True; break
                if nm.get("companions") != om.get("companions") or nm.get("source_refs") != om.get("source_refs"):
                    changed = True; break
                # observed 且同值:成功重抓不因为“今天又抓了一次”写库。
                # retained/failed:同一天重复失败不写;跨天最多写一次,保留尝试日。
                if (nm.get("last_attempt") or {}).get("error") != (om.get("last_attempt") or {}).get("error"):
                    changed = True; break
                if nm.get("state") != "observed" or om.get("state") != "observed":
                    if (nm.get("last_attempt") or {}).get("day") != (om.get("last_attempt") or {}).get("day"):
                        changed = True; break
                    if (nm.get("last_attempt") or {}).get("state") != (om.get("last_attempt") or {}).get("state"):
                        changed = True; break

        value_digest = _data_digest({key: effective.get(key) for key in keys})
        errors = {key: (metrics[key].get("last_attempt") or {}).get("error") for key in keys
                  if (metrics[key].get("last_attempt") or {}).get("error")}
        status_now = ("observed" if all(metrics[key]["state"] == "observed" for key in keys)
                      else "partial" if any(effective.get(key) is not None for key in keys) else "missing")
        state_digest = _data_digest({
            "values": {key: effective.get(key) for key in keys},
            "states": {key: metrics[key]["state"] for key in keys},
            "errors": errors,
            "attempt_states": {key: (metrics[key].get("last_attempt") or {}).get("state") for key in keys},
            "attempt_days": {key: (metrics[key].get("last_attempt") or {}).get("day")
                             for key in keys if metrics[key]["state"] != "observed"},
        })
        if not changed:
            db.execute("COMMIT")
            return {"date": day, "kind": kind, "written": False, "reason": "identical",
                    "revision": (old or {}).get("revision"), "state_digest": state_digest,
                    "conflicts": conflicts}

        revision = int((old or {}).get("revision") or 0) + 1
        all_refs: list[dict[str, Any]] = []
        for key in keys:
            all_refs.extend(metrics[key].get("source_refs") or [])
        all_refs.extend(source_refs)
        if old and body_data.get("source_window") is None:
            body_data["source_window"] = old.get("source_window")
            body_data["source_rows"] = old.get("source_rows")
        if kind == VALUATION_KIND:
            body_data["treasury_source_url"] = metrics["treasury_10y_percent"].get("source_url")
        payload: dict[str, Any] = {
            "schema": schema,
            "kind": kind,
            "date": day,
            **{k: v for k, v in body_data.items() if k not in keys and k not in companions},
            **effective,
            "metrics": metrics,
            "metric_states": {key: metrics[key]["state"] for key in keys},
            "retained_metrics": sorted(set(retained)),
            "missing": sorted(set(failed) | {key for key in keys if effective.get(key) is None}),
            "errors": errors,
            "status": status_now,
            "source": (old or {}).get("source", source) if kind == VALUATION_KIND and not (
                selected & set(VALUATION_KEYS[:-1])
            ) else source,
            "source_url": source_url or (old or {}).get("source_url"),
            "source_refs": _dedupe_refs(all_refs),
            "fetched_at": attempt,
            "first_fetched_at": (old or {}).get("first_fetched_at") or attempt,
            "last_attempt_at": attempt,
            "revision": revision,
            "value_revision": max((int(metrics[key]["revision"] or 0) for key in keys), default=0),
            "replaces_digest": (old or {}).get("data_digest"),
            "previous_state_digest": (old or {}).get("state_digest"),
            "data_digest": value_digest,
            "state_digest": state_digest,
        }
        if kind == VALUATION_KIND and old:
            for perf_key in PERF_VALUATION_KEYS:
                if perf_key in old and perf_key not in payload:
                    payload[perf_key] = old[perf_key]
                old_ps = (old.get("metric_states") or {}).get(perf_key)
                if old_ps is not None and perf_key not in payload["metric_states"]:
                    payload["metric_states"][perf_key] = old_ps
                old_pm = (old.get("metrics") or {}).get(perf_key)
                if isinstance(old_pm, dict) and perf_key not in payload["metrics"]:
                    payload["metrics"][perf_key] = old_pm
                    all_refs.extend(old_pm.get("source_refs") or [])
            payload["source_refs"] = _dedupe_refs(all_refs)
        if recovered:
            payload["recovered_metrics"] = sorted(set(recovered))
        if retained:
            payload["retained_metrics"] = sorted(set(retained))
        body = _canonical(payload)
        for key in value_changes:
            previous = old_metrics.get(key)
            if previous and previous.get("value") is not None:
                db.execute("CREATE TABLE IF NOT EXISTS vra_disclosure_revision ("
                           "trade_date TEXT, kind TEXT, metric TEXT, value_revision INTEGER, payload TEXT, "
                           "PRIMARY KEY(trade_date,kind,metric,value_revision)) WITHOUT ROWID")
                db.execute("INSERT OR IGNORE INTO vra_disclosure_revision VALUES (?,?,?,?,?)",
                           (day, kind, key, previous.get("revision", 1), _canonical(previous)))
        db.execute(
            "INSERT INTO vra_review_close VALUES (?,?,?) "
            "ON CONFLICT(trade_date,kind) DO UPDATE SET payload=excluded.payload",
            (day, kind, encode_payload(body)),
        )
        db.execute("COMMIT")
        reason = "created" if old is None else ("retained" if retained and not value_changes else
                                                    "recovered" if recovered and not value_changes else "revised")
        return {"date": day, "kind": kind, "written": True, "reason": reason,
                "revision": revision, "value_revision": payload["value_revision"],
                "value_changes": value_changes, "state_changes": state_changes,
                "retained": sorted(set(retained)), "errors": errors, "conflicts": conflicts,
                "bytes": len(body.encode("utf-8")), "data_digest": value_digest,
                "state_digest": state_digest}
    except BaseException:
        try:
            db.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise

MARGIN_KEYS = ("balance", "financing_balance", "securities_balance",
               "financing_buy", "financing_net_buy", "financing_float_pct")
VALUATION_KEYS = ("pe_total", "pe_calculation", "dividend_yield_total_percent",
                  "dividend_yield_calculation_percent", "treasury_10y_percent")
CSI_KEYS, BOND_KEYS = VALUATION_KEYS[:-1], VALUATION_KEYS[-1:]
VALUATION_COMPANIONS = {"treasury_10y_percent": ("treasury_10y_date",)}


def _fact_exists(db: sqlite3.Connection, kind: str, day: str) -> bool:
    return db.execute("SELECT 1 FROM vra_review_close WHERE trade_date=? AND kind=?",
                      (day, kind)).fetchone() is not None


def _margin_data(row: dict[str, Any], window: tuple[str, str] | None,
                 source_rows: int) -> tuple[dict[str, Any], dict[str, str], dict[str, str]]:
    values = {
        "balance": row.get("rzrqye"),
        "financing_balance": row.get("rzye"),
        "securities_balance": row.get("rqye"),
        "financing_buy": row.get("rzmre"),
        "financing_net_buy": row.get("rzjme"),
        "financing_float_pct": row.get("rzye_float_pct"),
    }
    states = {key: ("observed" if value is not None else "missing_row") for key, value in values.items()}
    errors: dict[str, str] = {key: "missing_row: 东财两融该日缺少该字段"
                              for key, value in values.items() if value is None}
    if all(values[key] is not None for key in ("balance", "financing_balance", "securities_balance")):
        if abs(values["balance"] - (values["financing_balance"] + values["securities_balance"])) > 1:
            errors["balance"] = "balance_identity: RZRQYE != RZYE + RQYE"
            values["balance"] = None
            states["balance"] = "failed"
    data = {
        "market": "CN",
        "market_label": "全市场（沪深京）",
        "unit": "CNY",
        **values,
        "source_window": list(window) if window else None,
        "source_rows": source_rows,
    }
    return data, states, errors


def _valuation_data(
    row: dict[str, Any],
    treasury: float | None,
    treasury_day: str | None,
    treasury_state: str,
    treasury_error: str | None,
    window: tuple[str, str] | None,
    source_rows: int,
) -> tuple[dict[str, Any], dict[str, str], dict[str, str]]:
    values = {
        "pe_total": row.get("pe_total"),
        "pe_calculation": row.get("pe_calculation"),
        "dividend_yield_total_percent": row.get("dividend_yield_total_percent"),
        "dividend_yield_calculation_percent": row.get("dividend_yield_calculation_percent"),
        "treasury_10y_percent": treasury,
    }
    states = {key: ("observed" if value is not None else "missing_row") for key, value in values.items()}
    states["treasury_10y_percent"] = treasury_state
    errors: dict[str, str] = {}
    if treasury_error:
        errors["treasury_10y_percent"] = treasury_error
    for key in VALUATION_KEYS[:-1]:
        if values[key] is None:
            errors[key] = "missing_row: 中证 000300 该日缺少该字段"
    data = {
        "market": "CN",
        "market_label": "沪深300（跨沪深两市）",
        "unit_pe": "倍",
        "unit_yield": "%",
        "index_code": INDEX_CODE,
        "index_name": INDEX_NAME,
        **values,
        "treasury_10y_date": treasury_day if treasury is not None else None,
        "source_window": list(window) if window else None,
        "source_rows": source_rows,
    }
    return data, states, errors

def _summarize(actions: list[dict[str, Any]]) -> dict[str, Any]:
    written = sum(1 for x in actions if x.get("written"))
    identical = sum(1 for x in actions if x.get("reason") == "identical")
    return {
        "requested": len(actions),
        "written": written,
        "identical": identical,
        "revisioned": sum(1 for x in actions if x.get("reason") in ("revised", "retained", "recovered")),
        "retained": sum(1 for x in actions if x.get("reason") == "retained"),
        "recovered": sum(1 for x in actions if x.get("reason") == "recovered"),
        "conflicts": [{"day": x["date"], "metrics": x["conflicts"]} for x in actions if x.get("conflicts")],
        "items": actions,
    }


def _archived_range(db: sqlite3.Connection, kind: str) -> tuple[str | None, str | None]:
    row = db.execute("SELECT min(trade_date), max(trade_date) FROM vra_review_close WHERE kind=?",
                     (kind,)).fetchone()
    return (str(row[0]), str(row[1])) if row and row[0] else (None, None)


def _first_missing(db: sqlite3.Connection, kind: str, start: str, end: str) -> str | None:
    keys = MARGIN_KEYS if kind == MARGIN_KIND else VALUATION_KEYS[:-1]
    missing = _missing_days(db, kind, start, end, keys, limit=1)
    return missing[0] if missing else None


def _missing_days(db: sqlite3.Connection, kind: str, start: str, end: str,
                  keys: Iterable[str], *, limit: int | None = None) -> list[str]:
    missing: list[str] = []
    for day, raw in db.execute(
        "SELECT c.day,v.payload FROM calendar_day c "
        "LEFT JOIN vra_review_close v ON v.trade_date=c.day AND v.kind=? "
        "WHERE c.calendar_code='SSE' AND c.session IN ('full','half') "
        "AND c.day BETWEEN ? AND ? ORDER BY c.day",
        (kind, start, end),
    ):
        p = (decode_payload_json(raw) or {}) if raw else {}
        if any(_as_float(p.get(key)) is None
               or ((p.get("metric_states") or {}).get(key, "observed") != "observed")
               or (key == "treasury_10y_percent" and p.get("treasury_10y_date") != day)
               for key in keys):
            missing.append(day)
            if limit is not None and len(missing) >= limit:
                break
    return missing


def _auto_start(db: sqlite3.Connection, end: str, lookback: int,
                margin_window: tuple[str, str] | None,
                val_window: tuple[str, str] | None) -> str | None:
    """首次 refresh 取源全窗口;停机/空洞从最早缺口续起;日常回看 lookback 天。

    只用来决定**扫描/请求的起点**,不改变任何已归档值;各源仍只写自己窗口内的行。
    关键:不仅看最后归档日,还查源窗口内**最早缺失的交易日**,所以即便只回看了
    10 天、11-27 仍在公开源窗口内,也会被自动补上,而不是永久漏掉。
    """
    candidates: list[str] = []
    lookback = max(0, int(lookback))
    day_start = (date.fromisoformat(end) - timedelta(days=lookback)).isoformat()
    for kind, window in ((MARGIN_KIND, margin_window), (VALUATION_KIND, val_window)):
        if not window:
            continue
        first, last = _archived_range(db, kind)
        if last is None:
            candidates.append(window[0])
            continue
        # 日常:回看 lookback 天;停机:从最后归档日(含)继续。
        candidates.append(min(day_start, last))
        # 归档起点晚于源窗口:说明还没覆盖源全窗口,先补窗口起点。
        if first is None or first > window[0]:
            candidates.append(window[0])
        else:
            # 已覆盖窗口起点但中间有洞:从最早洞开始补。
            missing = _first_missing(db, kind, window[0], min(last, end))
            if missing:
                candidates.append(missing)
    if not candidates:
        return None
    start = min(candidates)
    earliest = min(window[0] for window in (margin_window, val_window) if window)
    if start < earliest:
        start = earliest
    if start > end:
        start = end
    return start


def archive_fetch(result: FetchResult, source: str, captured_at: Path, archive: Path) -> FetchResult:
    """Keep hash-addressed originals beside the target DB before any fact transaction."""
    stored: dict[str, dict[str, Any]] = {}
    for ref in result.raw_refs:
        name, digest = ref.get("raw_ref"), ref.get("sha256")
        if not name or not digest:  # Legacy test doubles or calls without capture.
            continue
        file = captured_at / "raw" / Path(name).name
        contents = file.read_bytes()
        if hashlib.sha256(contents).hexdigest() != digest:
            raise FactError(f"{source} 原件 SHA-256 不符: {file.name}")
        archived = archive / "raw" / f"{source}-{digest}{file.suffix}"
        if archived.exists():
            if hashlib.sha256(archived.read_bytes()).hexdigest() != digest:
                raise FactError(f"{source} 已归档原件损坏: {archived.name}")
        else:
            atomic_bytes(archived, contents, durable=True)
        stored[name] = {**ref, "raw_ref": archived.relative_to(archive).as_posix()}
    return FetchResult(result.rows, [stored.get(ref.get("raw_ref"), ref) for ref in result.raw_refs],
                       result.source_url, result.fetched_at,
                       {day: [stored.get(ref.get("raw_ref"), ref) for ref in refs]
                        for day, refs in result.row_refs.items()})


def _intervals(start: str, end: str, length: int = BOND_SEGMENT_DAYS):
    cursor, stop = date.fromisoformat(start), date.fromisoformat(end)
    while cursor <= stop:
        through = min(stop, cursor + timedelta(days=length - 1))
        yield cursor.isoformat(), through.isoformat()
        cursor = through + timedelta(days=1)


def _row_source(result: FetchResult | None, source: str, day: str, attempt: str) -> dict[str, Any]:
    return {"source": source, "source_url": result.source_url if result else None,
            "source_refs": result.refs_for(day) if result else [], "fetched_at": attempt}


def backfill(
    db_path: Path,
    start: str | None,
    end: str,
    *,
    margin_days: int = MARGIN_DAYS_MAX,
    raw_dir: Path | None = None,
    lookback: int = 10,
) -> dict[str, Any]:
    """按 SQLite 交易日历回补区间内实际存在的两融余额/沪深300估值。

    ``start=None`` 走自动覆盖:首次(无事实)取源全窗口;长期停机从最后归档日
    继续;日常只回看 ``lookback`` 个自然日。返回的 ``missing_dates`` 是日历内
    没有事实的交易日;调用方不得把缺失写成 0。
    """
    end = _as_day(end) or ""
    if not end:
        raise FactError("end 必须是 YYYY-MM-DD")
    explicit_start = _as_day(start) if start is not None else None
    if start is not None and not explicit_start:
        raise FactError("start 必须是 YYYY-MM-DD")
    if explicit_start and explicit_start > end:
        raise FactError("start 不能晚于 end")
    db = _connect(db_path)
    temp_capture = None
    try:
        if explicit_start and not _calendar_days(db, explicit_start, end):
            raise FactError(f"{explicit_start}~{end} 没有已收盘交易日;先补齐交易日历")
        archive = db_path.parent / "raw" / "margin-valuation"
        if raw_dir is None:
            from tempfile import TemporaryDirectory

            temp_capture = TemporaryDirectory(prefix="vra-disclosures-")
            raw_dir = Path(temp_capture.name)
        raw_dir.mkdir(parents=True, exist_ok=True)
        errors: dict[str, str] = {}

        def fetch(label, source, request):
            try:
                result = request()
                return archive_fetch(result, source, raw_dir, archive)
            except Exception as exc:
                errors[label] = str(exc) or type(exc).__name__
                return None

        def rows_by_day(result):
            return {r["date"]: r for r in result.rows} if result else {}

        def window(result):
            return (result.rows[0]["date"], result.rows[-1]["date"]) if result and result.rows else None

        margin = fetch("margin", MARGIN_SOURCE, lambda: fetch_margin(margin_days, raw_dir=raw_dir))
        valuation = fetch("valuation", VALUATION_SOURCE, lambda: fetch_valuation(raw_dir=raw_dir))
        margin_window, val_window = window(margin), window(valuation)
        margin_map, val_map = rows_by_day(margin), rows_by_day(valuation)
        if margin and not margin_map:
            errors["margin"] = "东财两融近期查询无行"
        if valuation and not val_map:
            errors["valuation"] = "中证 000300 指标文件没有返回任何行"
        daily_start = (date.fromisoformat(end) - timedelta(days=max(0, lookback))).isoformat()
        margin_start = explicit_start or _auto_start(db, end, lookback, margin_window, None) or daily_start
        val_start = explicit_start or _auto_start(db, end, lookback, None, val_window) or daily_start
        effective_start = min(margin_start, val_start)
        days = _calendar_days(db, effective_start, end)
        if not days:
            raise FactError(f"{effective_start}~{end} 没有已收盘交易日;先补齐交易日历")

        # Large history requests stay distinct from the rolling snapshot, so neither
        # can mark an observation outside the interval it has actually checked.
        historical = None
        if margin_window and HISTORY_START < margin_window[0]:
            previous = (date.fromisoformat(margin_window[0]) - timedelta(days=1)).isoformat()
            history_end = min(end, previous)
            old_gaps = _missing_days(db, MARGIN_KIND, explicit_start or HISTORY_START, history_end, MARGIN_KEYS)
            if old_gaps:
                history_start = old_gaps[0]
                if explicit_start is None:
                    history_end = min(history_end, (date.fromisoformat(history_start) + timedelta(days=365)).isoformat())
                historical = fetch("margin_history", MARGIN_SOURCE, lambda: fetch_margin_history(
                    history_start, history_end, margin_days, raw_dir=raw_dir
                ))

        # Treasury has its own series and lookback. A CSI failure, a shorter
        # XLS window, or the complete absence of historic PE never limits it.
        bond_recent_start = explicit_start or daily_start
        bond_spans = list(_intervals(bond_recent_start, end))
        old_bond_days: set[str] = set()
        if explicit_start is None:
            older = (date.fromisoformat(bond_recent_start) - timedelta(days=1)).isoformat()
            old_bond_gaps = _missing_days(db, VALUATION_KIND, HISTORY_START, older, BOND_KEYS)
            if old_bond_gaps:
                oldest = old_bond_gaps[0]
                stop = min(older, (date.fromisoformat(oldest) + timedelta(days=BOND_SEGMENT_DAYS - 1)).isoformat())
                bond_spans.insert(0, (oldest, stop))
                old_bond_days.update(_calendar_days(db, oldest, stop))
        bonds = {}
        for bond_start, bond_end in bond_spans:
            label = "treasury_10y" if len(bond_spans) == 1 else f"treasury_10y:{bond_start}/{bond_end}"
            bond = fetch(label, BOND_SOURCE, lambda: fetch_treasury_10y(bond_start, bond_end, raw_dir=raw_dir))
            fetched_rows = rows_by_day(bond)
            for day in _calendar_days(db, bond_start, bond_end):
                bonds[day] = (bond, fetched_rows.get(day), errors.get(label))
        history_window = window(historical)
        history_map = rows_by_day(historical)
        effective_start = min(effective_start, min(history_map, default=end), min(bonds, default=end))
        days = _calendar_days(db, effective_start, end)
        day_set = set(days)
        margin_actions: list[dict[str, Any]] = []
        valuation_actions: list[dict[str, Any]] = []
        for day in days:
            historic_margin = day in history_map
            recent_margin = day >= margin_start and (not margin_window or margin_window[0] <= day <= margin_window[1])
            if historic_margin or (recent_margin and (day in margin_map or _fact_exists(db, MARGIN_KIND, day))):
                source = historical if historic_margin else margin
                row = history_map.get(day) or margin_map.get(day) or {}
                data, states, metric_errors = _margin_data(row, history_window if historic_margin else margin_window,
                                                           len(source.rows) if source else 0)
                if not row:
                    for key in MARGIN_KEYS:
                        states[key] = "failed" if source is None else "missing_row"
                        metric_errors[key] = errors.get("margin", "missing_row: 东财两融该日无行")
                stamp = source.fetched_at if source else _sh_now()
                meta = _row_source(source, MARGIN_SOURCE, day, stamp)
                margin_actions.append(write_fact(
                    db, MARGIN_KIND, day, data, source=MARGIN_SOURCE, source_url=meta["source_url"],
                    source_refs=meta["source_refs"], fetched_at=stamp, value_keys=MARGIN_KEYS,
                    metric_states=states, metric_errors=metric_errors, fill_only=historic_margin,
                ))

            bond, bond_row, bond_error = bonds.get(day, (None, None, None))
            treasury = bond_row.get("treasury_10y_percent") if bond_row else None
            csi_active = day >= val_start and (not val_window or val_window[0] <= day <= val_window[1])
            bond_active = day in bonds and (day not in old_bond_days or treasury is not None)
            existing = _fact_exists(db, VALUATION_KIND, day)
            # A recent provider error is reported, while a history-only 10Y
            # import leaves CSI metrics and their observation metadata untouched.
            if not ((csi_active and day in val_map) or treasury is not None
                    or (existing and (csi_active or bond_active))):
                continue
            if bond_error:
                treasury_state, treasury_error = "failed", bond_error
            elif treasury is None:
                treasury_state, treasury_error = "missing_row", "missing_row: 该日没有 10 年国债曲线"
            else:
                treasury_state, treasury_error = "observed", None
            data, states, metric_errors = _valuation_data(
                val_map.get(day, {}), treasury, day, treasury_state, treasury_error,
                val_window if csi_active else None, len(val_map),
            )
            if not val_map and csi_active:
                for key in CSI_KEYS:
                    states[key] = "failed"
                    metric_errors[key] = errors["valuation"]
            attempt_keys = (CSI_KEYS if csi_active else ()) + (BOND_KEYS if bond_active else ())
            val_stamp = valuation.fetched_at if valuation else _sh_now()
            bond_stamp = bond.fetched_at if bond else _sh_now()
            csi_meta = _row_source(valuation if csi_active else None, VALUATION_SOURCE, day, val_stamp)
            bond_meta = _row_source(bond, BOND_SOURCE, day, bond_stamp)
            valuation_actions.append(write_fact(
                db, VALUATION_KIND, day, data,
                source=f"{VALUATION_SOURCE}+{BOND_SOURCE}" if bond_meta["source_url"] else VALUATION_SOURCE,
                source_url=csi_meta["source_url"],
                source_refs=[*csi_meta["source_refs"], *bond_meta["source_refs"]],
                fetched_at=max(val_stamp, bond_stamp), value_keys=VALUATION_KEYS,
                metric_states=states, metric_errors=metric_errors,
                metric_sources={**dict.fromkeys(CSI_KEYS, csi_meta), BOND_KEYS[0]: bond_meta},
                metric_companions=VALUATION_COMPANIONS, attempt_keys=attempt_keys,
                fill_only=day in old_bond_days,
            ))

        def unexpected(label, *maps):
            return sorted({f"{label}:{d}" for values in maps for d in values
                           if effective_start <= d <= end and d not in day_set})

        # Read the committed database separately. Presence of a JSON row is
        # insufficient when a particular value or its same-day companion is absent.
        with sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True) as checked:
            margin_gaps = {key: _missing_days(checked, MARGIN_KIND, effective_start, end, [key]) for key in MARGIN_KEYS}
            val_gaps = {key: _missing_days(checked, VALUATION_KIND, effective_start, end, [key]) for key in VALUATION_KEYS}
            margin_missing = [day for day in days if not _fact_exists(checked, MARGIN_KIND, day)]
            valuation_missing = [day for day in days if not _fact_exists(checked, VALUATION_KIND, day)]
        return {
            "db": str(db_path),
            "start": effective_start,
            "requested_start": explicit_start,
            "end": end,
            "lookback": lookback,
            "calendar_days": len(days),
            "errors": errors,
            "margin": {
                "source_window": list(margin_window) if margin_window else None,
                "source_rows": len(margin_map) + len(history_map),
                "missing_dates": margin_missing,
                "missing_fields": margin_gaps,
                "unexpected_dates": unexpected("margin", margin_map, history_map),
                **_summarize(margin_actions),
            },
            "valuation": {
                "source_window": list(val_window) if val_window else None,
                "source_rows": len(val_map),
                "missing_dates": valuation_missing,
                "missing_fields": val_gaps,
                "unexpected_dates": unexpected("valuation", val_map),
                "bond_window": [bond_spans[0][0], end],
                **_summarize(valuation_actions),
            },
        }
    finally:
        db.close()
        if temp_capture is not None:
            temp_capture.cleanup()

def latest_calendar_day(db_path: Path) -> str | None:
    db = _connect(db_path)
    try:
        row = db.execute(
            "SELECT max(day) FROM calendar_day WHERE calendar_code='SSE' AND session IN ('full','half') "
            "AND day <= (SELECT max(trade_date) FROM index_daily WHERE index_id='000001.SH')"
        ).fetchone()
        return str(row[0]) if row and row[0] else None
    finally:
        db.close()


def sync(db_path: Path, day: str, lookback: int = 10, *, margin_days: int = 250,
         raw_dir: Path | None = None) -> dict[str, Any]:
    """日常/手动同步入口:以 ``day`` 为终点,自动覆盖仍可取的历史。

    日常回看 ``lookback`` 个自然日，独立补取仍在公开窗口内的逐字段缺口，
    并从交易日历中为两融和 10Y 各处理一个旧区间。相同事实由 write_fact 去重。
    """
    end = _as_day(day)
    if not end:
        raise FactError("sync --day 必须是 YYYY-MM-DD")
    try:
        date.fromisoformat(end)
    except ValueError as exc:
        raise FactError("sync --day 不是有效日期") from exc
    return backfill(db_path, None, end, margin_days=margin_days, raw_dir=raw_dir, lookback=lookback)


def inspect(db_path: Path, day: str) -> dict[str, Any]:
    db = _connect(db_path)
    try:
        out: dict[str, Any] = {"date": day, "facts": {}}
        for kind in (MARGIN_KIND, VALUATION_KIND):
            row = db.execute(
                "SELECT payload FROM vra_review_close WHERE trade_date=? AND kind=?", (day, kind)
            ).fetchone()
            out["facts"][kind] = decode_payload_json(row[0]) if row else None
        return out
    finally:
        db.close()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", type=Path, default=default_db(), help="market.sqlite(验收请显式传隔离库)")
    sub = p.add_subparsers(dest="command", required=True)
    b = sub.add_parser("backfill", help="按交易日历回补显式区间")
    b.add_argument("--start", required=True)
    b.add_argument("--end", required=True)
    b.add_argument("--margin-days", type=int, default=MARGIN_DAYS_MAX)
    b.add_argument("--raw-dir", type=Path)
    s = sub.add_parser("sync", help="日常/手动同步:以 --day 为终点回看")
    s.add_argument("--day")
    s.add_argument("--lookback", type=int, default=10)
    s.add_argument("--margin-days", type=int, default=250)
    s.add_argument("--raw-dir", type=Path)
    i = sub.add_parser("inspect", help="打印某日两条事实")
    i.add_argument("--day", required=True)
    pf = sub.add_parser("perf-backfill", help="按交易日历回补中证 perf 历史 PE-TTM 与 1Y 全收益股息率")
    pf.add_argument("--start", required=True)
    pf.add_argument("--end", required=True)
    pf.add_argument("--evidence-mode", choices=("hash_only", "full_archive"), default="hash_only")
    pf.add_argument("--raw-dir", type=Path)
    a = p.parse_args(argv)
    try:
        if a.command == "backfill":
            result = backfill(a.db, a.start, a.end, margin_days=a.margin_days, raw_dir=a.raw_dir)
        elif a.command == "sync":
            day = a.day or latest_calendar_day(a.db)
            if not day:
                raise FactError("没有已收盘交易日,无法同步")
            result = sync(a.db, day, a.lookback, margin_days=a.margin_days, raw_dir=a.raw_dir)
        elif a.command == "perf-backfill":
            result = backfill_csindex_perf(
                a.db, a.start, a.end, raw_dir=a.raw_dir, evidence_mode=a.evidence_mode
            )
        else:
            result = inspect(a.db, a.day)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if isinstance(result, dict) and result.get("errors"):
            return 2
        return 0
    except Exception as exc:  # CLI 边界:明确失败,不静默写 0
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

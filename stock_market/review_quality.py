"""Read-only completeness checks for the daily review market archive."""
from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from contextlib import closing
import csv
from dataclasses import asdict, dataclass, fields
from tempfile import TemporaryDirectory
from datetime import date, datetime, time, timedelta
from functools import cached_property, lru_cache
from itertools import groupby
from hashlib import file_digest, sha256
from io import BytesIO
from zipfile import BadZipFile
import json
from math import isfinite
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any
from urllib.parse import parse_qs, urlparse
from warnings import catch_warnings, filterwarnings
from zoneinfo import ZoneInfo

from .objects import checked_path, lookup, relative
from .payload_codec import MARKET_SCOPE_TO_ID, decode_payload_text
from .sources import BOARDS, BSE_INDEX_PUBLISHED, BSE_START, CHANNELS, CONNECT_CUT, INDEXES, METRICS, join_scopes, pack, parse_bse_daily

RULE_VERSION = "daily-review-v1"
TZ = ZoneInfo("Asia/Shanghai")
START = "2014-12-01"
GROUPS = (
    "calendar", "market_daily", "breadth", "index", "connect", "margin_flow",
    "margin_balance", "index_valuation", "shortline_facts", "stock_flow",
    "market_flow", "derived", "events",
)
NON_GAPS = frozenset(("valid", "not_due", "not_applicable"))
OPEN = frozenset(("full", "half"))
EXCHANGE_SCOPE = {"SSE": "SSE_A", "SZSE": "SZSE_A", "BSE": "BSE_TOTAL"}
SCOPES = {
    "SSE_TOTAL": ("SSE", START, None), "SSE_A": ("SSE", START, None),
    "SZSE_TOTAL": ("SZSE", START, None), "SZSE_A": ("SZSE", START, None),
    "BSE_TOTAL": ("BSE", BSE_START, None),
    **{key: (exchange, first, last) for key, (exchange, _, first, last) in BOARDS.items()},
}
SESSIONS = (*EXCHANGE_SCOPE, "XHKG", *CHANNELS)
BSE_MARGIN_START = "2023-02-13"
BREADTH = ("up_count", "down_count", "flat_count", "suspended_count", "unclassified_count")
INDEX_FIELDS = ("close_points", "open_points", "high_points", "low_points", "previous_close_points")
MARGIN_KEYS = (
    "balance", "financing_balance", "securities_balance", "financing_buy",
    "financing_net_buy", "financing_float_pct",
)
VALUATION_KEYS = (
    "pe_total", "pe_calculation", "dividend_yield_total_percent",
    "dividend_yield_calculation_percent", "treasury_10y_percent",
)
PIT_INDEXES = {"000300": ("sh.000300", "2005-04-08"), "000905": ("sh.000905", "2007-01-15"),
               "000852": ("sh.000852", "2014-10-17"), "399006": ("sz.399006", "2010-06-01")}
SHORTLINE_EVIDENCE = {
    "limit_up": ("sentiment", "zt_pool", "zt", "daily"),
    "limit_down": ("sentiment",), "broken": ("sentiment",),
    "broken_rate": ("sentiment", "daily"), "seal_rate": ("sentiment", "daily"),
    "highest_board": ("zt_pool", "zt", "daily"), "boards": ("zt_pool", "zt"),
    "promotion_base": ("daily",), "promotion_promoted": ("daily",), "promotion_rate": ("daily",),
    "money_effect_sample": ("yzt", "daily"), "money_effect_avg_ret": ("yzt",),
    "money_effect_median_ret": ("yzt", "daily"), "deep_loss5": ("daily",),
    "dragon_rows": ("dragon",), "dragon_stocks": ("dragon",),
    "dragon_detail_pointer": ("dragon",), "dragon_detail_available": ("dragon",),
}
BUCKETS = ("super", "large", "small", "retail")
FLOW_NET = ("net_minor", *(f"{b}_net_minor" for b in BUCKETS))
FLOW_TOTAL = tuple(f"{b}_amount_minor" for b in BUCKETS)
FLOW_SIDES = tuple(f"{b}_{side}_minor" for side in ("in", "out") for b in BUCKETS)
STOCK_FIELDS = (*FLOW_NET, *FLOW_TOTAL, *FLOW_SIDES, "return_pct", "rank_in_minor", "rank_out_minor", "industry")
FLOW_QUALITY = (
    "traded_count", "price_differences", "tencent_compared", "tencent_differences",
    "same_day_sides", "side_amount_differences",
)
EMPTY = frozenset(("", "-", "--", "—", "n/a", "null", "none", "未分类", "未知", "其它", "其他"))
NOT_CHECKED = (
    "逐日 API、页面和图表期望值对账，以及实时海外报价",
    "科创50非SQLite原件、历史证券简称、股票代码和行业归属的独立外部全集",
    "旧版当日 breadth/style/funds/flow_day/history_flow_day 包的全字段及读端回退",
    "从无唯一键或无全量来源清单的历史事件归档证明漏报/合法空榜",
    "非日报原件的所有逐值重解析、跨源冲突和 SQL 历史修订逐时点还原",
)


@dataclass(frozen=True)
class QualityRow:
    trade_date: str
    scope: str
    entity: str
    metric: str
    definition: str
    group: str
    status: str
    due_at: str
    detail: str = ""
    source: str = ""
    snapshot_id: int | None = None
    value: Any = None

    @property
    def key(self) -> tuple[str, str, str, str, str]:
        return self.trade_date, self.scope, self.entity, self.metric, self.definition


def sh_stamp(value: Any) -> datetime:
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("时间须包含时区")
    return stamp.astimezone(TZ)


def day_value(value: str) -> date:
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("日期格式须为 YYYY-MM-DD")
    return parsed


def json_object(value: str) -> dict[str, Any]:
    payload = json.loads(value)
    if not isinstance(payload, dict):
        raise ValueError("JSON 应为对象")
    return payload


def missing(value: Any) -> bool:
    return value is None or isinstance(value, str) and value.strip().lower() in EMPTY


def number(value: Any) -> bool:
    return type(value) in (float, int) and isfinite(value)


def stamp_on(day: str, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day_value(day), time(hour, minute), TZ)


def available_groups(groups: Iterable[str] | None) -> tuple[str, ...]:
    requested = set(GROUPS if groups is None else groups)
    if not requested or requested - set(GROUPS):
        raise ValueError(f"未知指标组：{', '.join(sorted(requested - set(GROUPS)))}")
    return tuple(group for group in GROUPS if group in requested)


class ReviewAudit:
    def __init__(self, db: sqlite3.Connection, path: Path, start: str, end: str, as_of: datetime,
                 shortline_root: Path | None = None):
        self.db = db
        self.path = path
        self.archive_root = path.parent.parent if path.parent.name == "data" else path.parent
        self.shortline_root = shortline_root.resolve() if shortline_root else None
        self.as_of = as_of
        self.tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema")}
        self.days = [
            (day_value(start) + timedelta(days=n)).isoformat()
            for n in range((day_value(end) - day_value(start)).days + 1)
        ]
        self.calendar = {
            (r["calendar_code"], r["day"]): r
            for r in db.execute("SELECT * FROM calendar_day WHERE day BETWEEN ? AND ?",
                                ((day_value(start) - timedelta(days=100)).isoformat(),
                                 (day_value(end) + timedelta(days=30)).isoformat()))
        }
        self.trade_days = [day for day in self.days if self.session("SSE", day) in OPEN]
        self.archive_trade_days = sorted(day for (scope, day), r in self.calendar.items()
                                         if scope == "SSE" and r["session"] in OPEN)
        self.snapshots = {r["snapshot_id"]: r for r in db.execute("SELECT * FROM source_snapshot")}
        self.checked_archive = lru_cache(maxsize=2048)(self._checked_archive)
        self.parsed_archive = lru_cache(maxsize=96)(self._parsed_archive)
        self.shortline_envelope = lru_cache(maxsize=32)(self._shortline_envelope)
        self.daily_report = lru_cache(maxsize=32)(self._daily_report)
        self.calendar_original = lru_cache(maxsize=32)(self._calendar_original)
        self.daily_metrics = lru_cache(maxsize=32)(self._daily_metrics)
        self.structure_day = lru_cache(maxsize=8)(self._structure_day)
        self.dragon_batches = lru_cache(maxsize=2)(self._dragon_batches)
        self.margin_or_valuation_original = lru_cache(maxsize=32)(self._margin_or_valuation_original)
        self.stock_session = lru_cache(maxsize=6)(self._stock_session)
        self.fact = lru_cache(maxsize=12)(self._fact)

    def session(self, scope: str, day: str) -> str | None:
        row = self.calendar.get((scope, day))
        return row["session"] if row else None

    def deadline(self, day: str, group: str, metric: str) -> datetime:
        if group in ("margin_flow", "margin_balance"):
            i = bisect_right(self.archive_trade_days, day)
            next_day = self.archive_trade_days[i] if i < len(self.archive_trade_days) else None
            if next_day is None:
                provisional = day_value(day) + timedelta(days=1)
                while provisional.weekday() >= 5 or self.session("SSE", provisional.isoformat()) == "closed":
                    provisional += timedelta(days=1)
                next_day = provisional.isoformat()
            return stamp_on(next_day, 8, 30)
        if group in ("connect", "index_valuation", "events") or metric.startswith("dragon_"):
            return stamp_on(day, 18, 30)
        return stamp_on(day, 16)

    def row(self, group: str, day: str, scope: str, metric: str, status: str,
            *, entity: str = "", definition: str | None = None, detail: str = "",
            source: str = "", snapshot_id: int | None = None, value: Any = None) -> QualityRow:
        due = self.deadline(day, group, metric)
        if status in ("missing_row", "missing_value", "after_cutoff", "unverified_denominator", "dependency_missing") and self.as_of < due and group != "calendar":
            status = "not_due"
        return QualityRow(day, scope, entity, metric, definition or group, group, status,
                          due.isoformat(), detail, source, snapshot_id, value)

    def table_rows(self, table: str, day: str, *, day_field: str = "trade_date") -> list[sqlite3.Row]:
        if table not in self.tables:
            return []
        return list(self.db.execute(f"SELECT * FROM {table} WHERE {day_field}=?", (day,)))

    def archive_bytes(self, path: str, *, capture: bool = False) -> bytes:
        path = path.replace("\\", "/")
        roots = [self.archive_root]
        if capture:
            roots = [self.path.parent / "raw" / "margin-valuation", self.path.parent, self.archive_root]
            if self.shortline_root and re.fullmatch(r"(?:raw/)?[A-Za-z0-9_+.-]+\.json", path):
                roots.extend([self.shortline_root / "snapshots", self.shortline_root / "mcp" / "default"])
        for root in roots:
            try:
                name = relative(root, path)
                file = checked_path(root, name)
                if not file.resolve().is_relative_to(self.archive_root) and (
                    self.shortline_root is None or not file.resolve().is_relative_to(self.shortline_root)
                ):
                    continue
                return lookup(root, name)
            except (FileNotFoundError, ValueError):
                continue
        raise FileNotFoundError("归档原件不可读")

    def _checked_archive(self, path: str, digest: str, capture: bool) -> str:
        try:
            body = self.archive_bytes(path, capture=capture)
        except (OSError, ValueError, sqlite3.Error):
            return "原件丢失或损坏"
        if not re.fullmatch(r"[0-9a-f]{64}", digest) or sha256(body).hexdigest() != digest:
            return "原件 SHA256 不符"
        return ""

    def _parsed_archive(self, path: str, capture: bool) -> dict[str, Any]:
        return json_object(self.archive_bytes(path, capture=capture))

    def snapshot(self, sid: int | None, day: str, *, group: str = "") -> tuple[str, str, str]:
        source = self.snapshots.get(sid) if sid is not None else None
        if not source:
            return "invalid_evidence", "缺少关联的原件记录", ""
        provider = source["provider"]
        try:
            captured = sh_stamp(source["fetched_at"])
        except (ValueError, TypeError):
            return "invalid_evidence", "采集时间格式异常", provider
        if group != "calendar":
            if captured.date().isoformat() < day:
                return "invalid_evidence", "原件采集日期早于业务日", provider
            if captured > self.as_of:
                return "after_cutoff", "该归档版本晚于检查时点", provider
        err = self.checked_archive(source["raw_path"], source["sha256"], False)
        if err:
            return "invalid_evidence", err, provider
        params = parse_qs(urlparse(source["source_url"]).query)
        for key, vals in params.items():
            if key.lower() in ("searchdate", "txtquerydate", "hqjsrq") and vals != [day] and vals != [day.replace("-", "")]:
                return "invalid_evidence", "原件查询日期与业务日不符", provider
        return "valid", "", provider

    def _calendar_original(self, path: str) -> dict[str, set[str]]:
        original = self.parsed_archive(path, False)
        mainland = set(original["XSHG"])
        return {"SSE": mainland, "SZSE": mainland, "BSE": mainland, "XHKG": set(original["XHKG"]),
                **{k: set(v) for k, v in original["connect_observed"].items()}}

    def calendar_rows(self, day: str, scopes: Iterable[str]) -> Iterator[QualityRow]:
        for scope in scopes:
            row = self.calendar.get((scope, day))
            if row is None:
                yield self.row("calendar", day, scope, "session", "missing_row", detail="日历缺档")
                continue
            sid = row["snapshot_id"]
            status, detail, source = self.snapshot(sid, day, group="calendar")
            session = row["session"]
            if status == "valid":
                try:
                    snapshot_path = self.snapshots[sid]["raw_path"]
                    if source == "exchange-connect-calendar-closure":
                        proof = self.parsed_archive(snapshot_path, False)
                        ref = proof["original"]
                        expected = (scope in CHANNELS and session == "closed" and [scope, day] in proof["closures"]
                                    and not self.checked_archive(ref["path"], ref["sha256"], False))
                    else:
                        original = self.calendar_original(snapshot_path)
                        before = scope == "BSE" and day < BSE_START or scope in CHANNELS and day < CHANNELS[scope][2]
                        expected = (session == "not_launched" if before else
                                    session in ("full", "half", "closed") and (day in original[scope]) == (session in OPEN))
                    if not expected:
                        status, detail = "invalid_evidence", "会话与原件或市场生效日期不符"
                except (ValueError, TypeError, OSError, AttributeError, KeyError):
                    status, detail = "invalid_evidence", "日历原件结构异常"
            yield self.row("calendar", day, scope, "session", status,
                           detail=detail, source=source, snapshot_id=sid, value=session)

    def _daily_report(self, sid: int, day: str, exchange: str) -> dict[str, Any]:
        source = self.snapshots[sid]
        provider = source["provider"]
        body = self.archive_bytes(source["raw_path"])
        if exchange == "BSE" and provider == "BSE":
            return {"BSE_TOTAL": parse_bse_daily(body, day)}
        if exchange == "SSE" and provider == "SSE":
            old = day < "2021-12-27"
            keys = {"1": "SSE_MAIN_A", "2": "SSE_MAIN_B", "48": "SSE_STAR", "12": "SSE_TOTAL"} if old else {
                "01": "SSE_MAIN_A", "02": "SSE_MAIN_B", "03": "SSE_STAR", "17": "SSE_TOTAL"}
            source_fields = ("TX_AMOUNT_FULL", "MKT_VALUE_FULL", "NEGOTIABLE_VALUE_FULL", "TX_NUM") if old else (
                "TRADE_AMT", "TOTAL_VALUE", "NEGO_VALUE", "LIST_NUM")
            day_key, category = ("CAL_DATE", "PRODUCT_TYPE") if old else ("TRADE_DATE", "PRODUCT_CODE")
            rows = {}
            for item in json_object(body)["result"]:
                scope = keys.get(str(item.get(category)))
                if scope and str(item[day_key])[:10].replace("-", "") == day.replace("-", ""):
                    if scope in rows:
                        raise ValueError("重复日报分类")
                    rows[scope] = pack([item.get(k) for k in source_fields], 10**8)
            components = ["SSE_MAIN_A"] + (["SSE_STAR"] if day >= BOARDS["SSE_STAR"][2] else [])
            rows["SSE_A"] = join_scopes(rows, components)
            rows.setdefault("SSE_TOTAL", join_scopes(rows, [*components, "SSE_MAIN_B"]))
            return rows
        if exchange == "SZSE" and provider in ("SZSE", "SZSE-day-xlsx"):
            import openpyxl

            labels = {"股票": "SZSE_TOTAL", "主板A股": "SZSE_MAIN_A", "主板B股": "SZSE_MAIN_B",
                      "创业板A股": "SZSE_GEM", "创业板": "SZSE_GEM", "中小板": "SZSE_SME_A",
                      "中小企业板": "SZSE_SME_A", "中小板A股": "SZSE_SME_A"}
            with catch_warnings():
                filterwarnings("ignore", "Workbook contains no default style")
                workbook = openpyxl.load_workbook(BytesIO(body), read_only=True)
            with closing(workbook):
                sheet = workbook.active
                sheet.reset_dimensions()
                it = iter(sheet.values)
                header = next(it)
                positions = [header.index(column) for column in ("成交金额(元)", "总市值(元)", "流通市值(元)", "数量(只)")]
                rows = {}
                for item in it:
                    if scope := labels.get(str(item[0]).strip()):
                        if scope in rows:
                            raise ValueError("重复日报分类")
                        rows[scope] = pack([item[i] for i in positions], 1)
            components = ["SZSE_MAIN_A", "SZSE_GEM"] + (["SZSE_SME_A"] if day <= BOARDS["SZSE_SME_A"][3] else [])
            rows["SZSE_A"] = join_scopes(rows, components)
            return rows
        raise ValueError("日报来源与交易所不符")

    def check_sql(self, group: str, day: str, scope: str, metric: str, found: sqlite3.Row | None,
                  *, field: str | None = None, sid_field: str | None = "snapshot_id", **key: Any) -> QualityRow:
        args = (group, day, scope, metric)
        if found is None:
            return self.row(*args, "missing_row", **key)
        column = field or metric
        columns = found.keys()
        value = found[column] if column in columns else None
        sid = found[sid_field] if sid_field in columns else None
        additional = {"snapshot_id": sid} if sid_field else {}
        if missing(value):
            return self.row(*args, "missing_value", **additional, **key)
        if not number(value):
            return self.row(*args, "invalid_value", value=value, detail="数值类型或范围异常", **additional, **key)
        if sid_field:
            status, detail, source = self.snapshot(sid, day, group=group)
            return self.row(*args, status, value=value, detail=detail, source=source, **additional, **key)
        return self.row(*args, "valid", value=value, **key)

    def market(self, day: str, group: str) -> Iterator[QualityRow]:
        definitions = {r["scope_id"]: (r["exchange"], r["valid_from"], r["valid_to"])
                       for r in self.db.execute("SELECT * FROM market_scope")}
        rows = {(r["scope_id"], r["metric"]): r for r in self.table_rows("market_daily", day)}
        for scope, (exchange, first, last) in SCOPES.items():
            if group == "breadth" and scope not in EXCHANGE_SCOPE.values():
                continue
            for metric in METRICS if group == "market_daily" else BREADTH:
                if day < first or last and day > last or self.session(exchange, day) not in OPEN:
                    yield self.row(group, day, scope, metric, "not_applicable", detail="范围未生效或市场未开市")
                    continue
                if definitions.get(scope) != (exchange, first, last):
                    yield self.row(group, day, scope, metric, "invalid_evidence", detail="数据库的市场范围定义缺失或不符")
                    continue
                found = rows.get((scope, metric))
                row = self.check_sql(group, day, scope, metric, found, field="value")
                if row.status != "valid":
                    yield row
                    continue
                assert found is not None
                if found["status"] not in ("observed", "reconstructed"):
                    yield self.row(group, day, scope, metric, "invalid_evidence", detail="已有值的状态无效")
                    continue
                if group == "market_daily":
                    try:
                        scope_rows = self.daily_report(found["snapshot_id"], day, exchange)
                        if scope_rows.get(scope, {}).get(metric) != row.value:
                            raise ValueError("日报原件与 SQLite 值不符")
                    except (ValueError, TypeError, OSError, BadZipFile, KeyError, IndexError, StopIteration) as e:
                        yield self.row(group, day, scope, metric, "invalid_evidence", value=row.value,
                                       detail=f"日报日期、单位或实值未通过复算（{type(e).__name__}）",
                                       source=row.source, snapshot_id=row.snapshot_id)
                        continue
                yield row

    def index(self, day: str) -> Iterator[QualityRow]:
        rows = {r["index_id"]: r for r in self.table_rows("index_daily", day)}
        for index_id, (_, exchange, _, first, _, _) in INDEXES.items():
            for metric in INDEX_FIELDS:
                arg = ("index", day, exchange, metric)
                if day < first or self.session(exchange, day) not in OPEN:
                    yield self.row(*arg, "not_applicable", entity=index_id, detail="指数未生效或市场未开市")
                elif index_id == "899050.BJ" and day == first and metric != "close_points":
                    yield self.row(*arg, "not_applicable", entity=index_id, source="BSE",
                                   detail="北证50基准日原表只提供基准收盘，无开高低和前序收盘")
                else:
                    row = self.check_sql(*arg, rows.get(index_id), entity=index_id)
                    yield row
        rows = {r["benchmark_code"]: r for r in self.table_rows("benchmark_close_daily", day)}
        yield self.check_sql("index", day, "ALL_A", "close_points", rows.get("399317"), entity="399317")
        for code, (ticker, first) in PIT_INDEXES.items():
            scope = "SZSE" if ticker.startswith("sz.") else "ALL_A"
            record = self.pit_indexes.get((ticker, day)) if day >= first else None
            for index, metric in enumerate(INDEX_FIELDS):
                value = record[index] if record else None
                status = "not_applicable" if day < first else "valid" if number(value) else "dependency_missing"
                yield self.row("index", day, scope, metric, status, entity=code, definition="PIT", source="PIT",
                               value=value, detail="缺经 SHA256 验证的 PIT 日线" if status == "dependency_missing" else "")

    @cached_property
    def pit_path(self) -> Path | None:
        from .breadth import RELEASE_SHA

        path = checked_path(self.archive_root, "data/raw/breadth/ashare_pit.duckdb")
        if not path.is_file():
            return None
        try:
            with path.open("rb") as raw:
                return path if file_digest(raw, "sha256").hexdigest() == RELEASE_SHA else None
        except OSError:
            return None

    @cached_property
    def pit_indexes(self) -> dict[tuple[str, str], tuple[float, ...]]:
        if self.pit_path is None:
            return {}
        import duckdb

        with duckdb.connect(str(self.pit_path), read_only=True, config={"threads": 2}) as db:
            rows = db.execute("""SELECT baostock_code,CAST(trade_date AS VARCHAR),close,open,high,low,preclose
                FROM index_daily WHERE trade_date BETWEEN ? AND ? AND baostock_code IN (?,?,?,?)""",
                (self.archive_trade_days[0], self.days[-1], *(v[0] for v in PIT_INDEXES.values()))).fetchall()
        return {(code, day): tuple(vals) for code, day, *vals in rows}

    @cached_property
    def pit_structure(self) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        if self.pit_path is None:
            return {}, {}, {}
        import duckdb
        from .report import rank_review_sectors, review_breadth, review_style

        markets = defaultdict(lambda: defaultdict(dict))
        official_anchors = defaultdict(set)
        for scope, day, metric, value, provider in self.db.execute("""
            SELECT scope_id,trade_date,metric,value,provider
            FROM market_daily LEFT JOIN source_snapshot USING(snapshot_id)
            WHERE scope_id IN ('SSE_A','SZSE_A') AND trade_date <= ?
            AND metric IN ('turnover','listed_count','up_count','down_count','flat_count')
            """, (self.days[-1],)):
            markets[scope][day][metric] = value / 1e10 if metric == "turnover" and value is not None else value
            if value is not None and metric in ("turnover", "listed_count") and provider in ("SSE", "SZSE", "SZSE-day-xlsx"):
                official_anchors[day, scope].add(metric)
        anchors = {key for key, candidates in official_anchors.items() if len(candidates) == 2}
        benchmark = {r[0]: [r[1]] for r in self.db.execute(
            "SELECT trade_date,close_points FROM benchmark_close_daily WHERE benchmark_code='399317'"
        )} if "benchmark_close_daily" in self.tables else {}
        data = {
            "end": self.days[-1], "markets": markets, "nationalIndex": {"rows": benchmark},
            "calendar": {"SSE": {day: ("full", None) for day in self.archive_trade_days}},
        }
        with duckdb.connect(str(self.pit_path), read_only=True, config={"threads": 2}) as db:
            breadth = review_breadth(db, data, anchors)
            # Keep raw sector terms until the historical archive and PIT have
            # been reconciled. The same five-session ranking code can then
            # take its inputs across the complete corrected window.
            grouped = db.execute("""
                WITH dates AS (
                  SELECT d.trade_date,s.snap_date FROM (SELECT DISTINCT trade_date FROM review_bars
                    WHERE trade_date BETWEEN ? AND ?) d ASOF LEFT JOIN
                    (SELECT DISTINCT snap_date FROM industry) s ON d.trade_date>=s.snap_date
                )
                SELECT CAST(b.trade_date AS VARCHAR),CAST(d.snap_date AS VARCHAR),coalesce(i.industry,''),
                       COUNT(*),avg(ret),sum(amount)
                FROM review_bars b JOIN dates d USING(trade_date)
                LEFT JOIN industry i ON i.security_id=b.security_id AND i.snap_date=d.snap_date
                WHERE ret IS NOT NULL GROUP BY 1,2,3
                """, (self.archive_trade_days[0], self.days[-1])).fetchall()
            historical = self.historical_structure
            for day, payload in historical.items():
                breadth[day] = payload["breadth"]
            corrected = [r for r in grouped if r[0] not in historical]
            corrected.extend([day, payload["asOf"], *r] for day, payload in historical.items() for r in payload["sectors"])
            return breadth, rank_review_sectors(corrected, data, breadth), review_style(db, data)

    @cached_property
    def historical_structure(self) -> dict[str, Any]:
        from .breadth import RELEASE_SHA

        by_day = {}
        for file in sorted((self.archive_root / "data/raw/historical-structure").glob("????-??-??.json")):
            day = file.stem
            if not self.archive_trade_days[0] <= day <= self.days[-1]:
                continue
            try:
                payload = self.parsed_archive(str(file), False)
                szse = payload["szse"]
                if (payload["trade_date"] != day or payload["pit_sha256"] != RELEASE_SHA
                        or day_value(payload["asOf"]).isoformat() > day
                        or self.checked_archive(szse["path"], szse["digest"], False)):
                    continue
                if any(self.checked_archive(b["path"], b["digest"], False) or sh_stamp(b["fetched"]) > self.as_of
                       for b in payload.get("shanghai_block_trades", [])):
                    continue
                original_breadth = payload["breadth"]
                official = self.daily_metrics(day)
                for venue in ("SSE", "SZSE"):
                    sample = original_breadth[venue]
                    if (any(sample[k] != official.get((venue + "_A", k + "_count")) for k in ("up", "down", "flat", "listed"))
                            or not number(sample["median"]) or not 0 <= sample["above3"] + sample["below3"] <= sample["covered"]
                            or sample["above3"] < 0 or sample["below3"] < 0
                            or sample["covered"] != sum(sample[k] for k in ("up", "down", "flat"))):
                        raise ValueError("历史结构归档的逐所对账值不一致")
                sectors = payload["sectors"]
                if (not number(original_breadth["combinedMedian"]) or not isinstance(sectors, list)
                        or any(len(r) != 4 or not isinstance(r[0], str) or not all(map(number, r[1:])) for r in sectors)
                        or len({r[0] for r in sectors}) != len(sectors)
                        or sum(r[1] for r in sectors) != sum(original_breadth[v]["covered"] for v in ("SSE", "SZSE"))):
                    continue
                by_day[day] = payload
            except (ValueError, TypeError, KeyError, IndexError, OSError):
                continue
        return by_day

    def _structure_day(self, day: str) -> tuple[dict[str, Any], dict[str, Any], list[Any], str]:
        from .report import rank_review_sectors

        path = f"data/raw/daily-structure/{day}.json"
        try:
            original = self.parsed_archive(path, False)
            dates = original["dates"]
            i = self.archive_trade_days.index(day)
            if original["trade_date"] != day or dates != self.archive_trade_days[max(0, i - 5):i + 1]:
                raise ValueError("结构包日期与交易日历不符")
            sources = original["sources"]
            if not sources or any(self.checked_archive(r["path"], r["digest"], False) for r in sources):
                raise ValueError("结构包原件缺失或哈希不符")
            if any(r.get("fetched") and sh_stamp(r["fetched"]) > self.as_of for r in sources):
                raise ValueError("结构包含截止时点后采集的资料")
            breadth = {}
            rows = []
            for d, window in original["windows"].items():
                if d not in dates or window["asOf"] > d:
                    raise ValueError("结构包包含错日窗口或行业快照")
                breadth[d] = window["breadth"]
                official = self.daily_metrics(d)
                for market in ("SSE", "SZSE"):
                    if any(official.get((market + "_A", k + "_count")) != breadth[d][market][k]
                           for k in ("up", "down", "flat")):
                        raise ValueError("结构包与市场宽度不符")
                rows.extend([d, window["asOf"], *row] for row in window["sectors"])
            benchmark = {d: [r["close_points"]] for d in dates for r in self.table_rows("benchmark_close_daily", d)
                         if r["benchmark_code"] == "399317"}
            context = {"calendar": {"SSE": {d: ("full", None) for d in dates}}, "nationalIndex": {"rows": benchmark}}
            sectors = rank_review_sectors(rows, context, breadth)
            return breadth[day], sectors.get(day, {}), original["style"], "daily-structure"
        except (OSError, TypeError, ValueError, KeyError, IndexError):
            breadth, sectors, style = self.pit_structure
            source = "historical-structure" if day in self.historical_structure else "PIT"
            return breadth.get(day, {}), sectors.get(day, {}), style.get(day, []), source

    def distribution_and_style(self, day: str) -> Iterator[QualityRow]:
        breadth, sectors, style, source = self.structure_day(day)
        sse, szse = breadth.get("SSE", {}), breadth.get("SZSE", {})
        for scope, row in (("SSE_A", sse), ("SZSE_A", szse), ("SHSZ_A", {
            "median": breadth.get("combinedMedian"),
            **{k: sse[k] + szse[k] for k in ("covered", "above3", "below3") if k in sse and k in szse},
        })):
            for field in ("covered", "median", "above3", "below3"):
                value = row.get(field)
                yield self.row("derived", day, scope, "stock_distribution_" + field,
                               "valid" if number(value) else "dependency_missing", value=value, source=source,
                               detail="" if number(value) else "缺同日对账的逐股日行情")
        for metric, field in (("industry_rank_day", "day"), ("industry_rank_5d", "five"), ("industry_turnover_top", "turnover")):
            value = sectors.get(field)
            yield self.row("derived", day, "SHSZ_A", metric, "valid" if value else "dependency_missing",
                           value=value, source=source, detail="" if value else "缺行情、有效行业分类或连续窗口")
        for idx, (code, metric) in enumerate((
            ("000300", "style_day_pct"), ("000300", "style_5d_pct"),
            ("000852", "style_day_pct"), ("000852", "style_5d_pct"),
        )):
            value = style[idx] if idx < len(style) else None
            yield self.row("derived", day, "ALL_A", metric, "valid" if number(value) else "dependency_missing",
                           entity=code, value=value, source=source, detail="" if number(value) else "缺可对账的指数窗口")

    def connect(self, day: str) -> Iterator[QualityRow]:
        rows = {(r["channel"], r["currency"]): r for r in self.table_rows("connect_daily", day)
                if r["product_scope"] == "channel_total"}
        for scope, (_, unit, first) in CHANNELS.items():
            found = rows.get((scope, unit))
            for metric in ("turnover_minor", "buy_minor", "sell_minor"):
                args = ("connect", day, scope, metric)
                key = {"definition": f"channel_total:{unit}"}
                if day < first or self.session(scope, day) == "closed":
                    yield self.row(*args, "not_applicable", **key, detail="通道未开放")
                elif self.session(scope, day) not in OPEN:
                    yield self.row(*args, "invalid_evidence", **key, detail="通道会话未知")
                elif day >= CONNECT_CUT and scope.endswith("_NORTH") and metric != "turnover_minor":
                    yield self.row(*args, "not_applicable", **key, detail="北向买卖分项停止披露")
                else:
                    yield self.check_sql(*args, found, **key)

    def margin_flow(self, day: str) -> Iterator[QualityRow]:
        rows = {r["scope_id"]: r for r in self.table_rows("margin_flow_partial", day)}
        rows.update({r["scope_id"]: r for r in self.table_rows("margin_flow_daily", day)})
        for scope in EXCHANGE_SCOPE:
            for metric in ("buy_minor", "repay_minor", "net_minor"):
                if self.session(scope, day) not in OPEN or scope == "BSE" and day < BSE_MARGIN_START:
                    yield self.row("margin_flow", day, scope, metric, "not_applicable", detail="市场未开市或未开展融资融券")
                else:
                    yield self.check_sql("margin_flow", day, scope, metric, rows.get(scope))

    def _fact(self, day: str, kind: str) -> dict[str, Any] | None:
        if "vra_review_close" not in self.tables:
            return None
        stored = self.db.execute("SELECT payload FROM vra_review_close WHERE trade_date=? AND kind=?",
                                 (day, kind)).fetchone()
        if stored is None:
            return None
        try:
            text = decode_payload_text(stored[0])
            return json_object(text) if text is not None else {}
        except (ValueError, TypeError):
            return {}

    def _margin_or_valuation_original(self, path: str, digest: str, source: str) -> dict[str, Any]:
        if err := self.checked_archive(path, digest, True):
            raise ValueError(err)
        if source == "eastmoney":
            raw = self.parsed_archive(path, True)
            rows = raw["result"]["data"]
            if raw.get("code") != 0 or not rows:
                raise ValueError("历史两融响应不完整")
            original = {r["DIM_DATE"][:10]: r for r in rows}
            if len(original) != len(rows):
                raise ValueError("两融原表日期重复")
            return original
        body = self.archive_bytes(path, capture=True)
        if source == "csindex":
            import pandas as pd

            columns = dict(zip(
                ("市盈率1（总股本）P/E1", "市盈率2（计算用股本）P/E2",
                 "股息率1（总股本）D/P1", "股息率2（计算用股本）D/P2"), VALUATION_KEYS[:-1]))
            with catch_warnings():
                filterwarnings("ignore", "The xlrd engine is deprecated")
                frame = pd.read_excel(BytesIO(body), dtype=str)
            frame.columns = [re.sub(r"\s+", "", str(c)) for c in frame.columns]
            rows = frame.to_dict("records")
            def parse_date(value: str) -> str:
                value = value.strip()
                if re.fullmatch(r"[0-9]{8}", value):
                    return datetime.strptime(value, "%Y%m%d").date().isoformat()
                if " " in value:
                    parsed = datetime.fromisoformat(value)
                    if parsed.time() != time():
                        raise ValueError("估值日期含非零时分秒")
                    return parsed.date().isoformat()
                return day_value(value).isoformat()

            original = {
                parse_date(r["日期Date"]): {metric: r[col] for col, metric in columns.items()}
                for r in rows if r["指数代码IndexCode"].zfill(6) == "000300"
            }
            if len(original) != len(rows):
                raise ValueError("估值原表日期重复或指数代码不符")
            return original
        from bs4 import BeautifulSoup

        tables = BeautifulSoup(body, "html.parser").find_all("table")
        rows = [[cell.get_text(strip=True) for cell in row.find_all(("td", "th"))]
                for row in tables[-1].find_all("tr")]
        header = ["曲线名称", "日期", "3月", "6月", "1年", "3年", "5年", "7年", "10年", "30年"]
        if not rows or rows[0] != header:
            raise ValueError("中债期限口径异常")
        original = {row[1]: row[8] for row in rows[1:] if len(row) == len(header) and row[0] == "中债国债收益率曲线"}
        if len(original) != len(rows) - 1:
            raise ValueError("国债曲线记录、范围或日期不符")
        return original

    def fact_evidence(self, day: str, group: str, key: str, payload: dict[str, Any], value: Any) -> tuple[str, str, str]:
        stored = payload.get("metrics") or {}
        if not isinstance(stored, dict):
            return "invalid_evidence", "逐字段来源结构异常", ""
        item = stored.get(key) or {}
        states = payload.get("metric_states") or {}
        if not isinstance(item, dict) or not isinstance(states, dict):
            return "invalid_evidence", "逐字段状态结构异常", ""
        state = states.get(key, item.get("state", "observed"))
        expected = "eastmoney" if group == "margin_balance" else "chinabond" if key == "treasury_10y_percent" else "csindex"
        source = item.get("source") or expected
        if source != expected or state not in ("observed", "retained") or item and item.get("value") != value:
            return "invalid_evidence", "来源、状态或逐指标镜像值不符", source
        try:
            stamp = sh_stamp(item.get("observed_at") or payload.get("fetched_at"))
        except (TypeError, ValueError):
            return "invalid_evidence", "逐字段采集时间无法验证", source
        if stamp.date().isoformat() < day:
            return "invalid_evidence", "采集时间早于业务日", source
        if stamp > self.as_of:
            return "after_cutoff", "该字段版本晚于检查时点", source
        if expected == "chinabond" and payload.get("treasury_10y_date") != day:
            return "invalid_evidence", "国债实际日期与期望日期不符", source
        columns = dict(zip(MARGIN_KEYS, ("RZRQYE", "RZYE", "RQYE", "RZMRE", "RZJME", "RZYEZB")))
        refs = item.get("source_refs") or payload.get("source_refs") or []
        if not isinstance(refs, list):
            return "invalid_evidence", "原件引用列表异常", source
        checked = []
        for ref in refs:
            if not isinstance(ref, dict):
                continue
            path, digest, url = ref.get("raw_ref"), ref.get("sha256"), str(ref.get("url") or "")
            if not isinstance(path, str) or not isinstance(digest, str) or expected not in path + url:
                continue
            try:
                original = self.margin_or_valuation_original(path, digest, expected)
                actual = original[day]
                if expected != "chinabond":
                    actual = actual[columns[key] if expected == "eastmoney" else key]
                if float(actual) != value:
                    checked.append("同日原件实值不符")
                else:
                    checked.append("")
            except (OSError, KeyError, IndexError, TypeError, ValueError, ImportError, AttributeError):
                checked.append("无法从原件核对同日记录")
        if not checked or all(checked):
            return "invalid_evidence", next(iter(checked), "缺少该字段可校验原件"), source
        if "同日原件实值不符" in checked:
            return "source_conflict", "同一字段多份原件实值不一致", source
        return "valid", "同日保留的已验证值" if state == "retained" else "", source

    def json_facts(self, day: str, group: str) -> Iterator[QualityRow]:
        keys = MARGIN_KEYS if group == "margin_balance" else VALUATION_KEYS if group == "index_valuation" else SHORTLINE_EVIDENCE
        payload = self.fact(day, group)
        for key in keys:
            args = (group, day, "ALL_A", key)
            if payload is None:
                yield self.row(*args, "missing_row")
                continue
            if payload.get("date") != day or group != "shortline_facts" and payload.get("kind") != group:
                yield self.row(*args, "invalid_evidence", detail="JSON 日期、种类或结构不符")
                continue
            if group == "margin_balance" and (payload.get("unit"), payload.get("market")) != ("CNY", "CN"):
                yield self.row(*args, "invalid_evidence", detail="两融单位或市场不符")
                continue
            if group == "index_valuation" and (
                payload.get("index_code") != "000300" or payload.get("unit_yield") != "%" or payload.get("unit_pe") != "倍"
            ):
                yield self.row(*args, "invalid_evidence", detail="估值指数标识或单位不符")
                continue
            value = payload.get(key)
            if missing(value):
                if group == "shortline_facts" and self.shortline_undefined(day, key, payload):
                    yield self.row(*args, "not_applicable", detail="经原件确认的零分母")
                else:
                    yield self.row(*args, "missing_value", detail="JSON 键缺失" if key not in payload else "JSON 字段空值或占位符")
                continue
            if group == "shortline_facts":
                status, detail, source = self.shortline_evidence(day, key, payload, value)
            elif not number(value):
                status, detail, source = "invalid_value", "JSON 指标应为有限数值", ""
            elif key == "balance" and all(number(payload.get(k)) for k in ("financing_balance", "securities_balance")) and abs(
                value - payload["financing_balance"] - payload["securities_balance"]
            ) > 1:
                status, detail, source = "invalid_value", "两融余额不等于融资余额加融券余额", ""
            else:
                status, detail, source = self.fact_evidence(day, group, key, payload, value)
            yield self.row(*args, status, detail=detail, source=source, value=value)

    def shortline_undefined(self, day: str, key: str, payload: dict[str, Any]) -> bool:
        denominators = {
            "broken_rate": ("limit_up", "broken"), "seal_rate": ("limit_up", "broken"),
            "promotion_rate": ("promotion_base",),
            "money_effect_avg_ret": ("money_effect_sample",),
            "money_effect_median_ret": ("money_effect_sample",),
        }
        checks = denominators.get(key, ())
        return bool(checks) and all(
            type(payload.get(k)) is int and payload[k] == 0
            and self.shortline_evidence(day, k, payload, 0)[0] == "valid" for k in checks
        )

    def _dragon_batches(self, year: str) -> list[dict[str, list[tuple[str, str]]]]:
        from .dragon_history import verify

        directory = self.path.parent / "raw" / "dragon-history"
        batches = []
        for manifest in sorted(directory.glob(f"{year}-??-??_{year}-??-??.json")):
            first, last = manifest.stem.split("_")
            raw = json.loads(self.archive_bytes(str(manifest), capture=True))
            if not isinstance(raw, list):
                raise ValueError("龙虎榜分页索引无效")
            pages = []
            for digest, _, _ in raw:
                if not re.fullmatch(r"[0-9a-f]{64}", digest):
                    raise ValueError("龙虎榜分页摘要格式无效")
                ref = f"raw/dragon-history/{digest}.json"
                if err := self.checked_archive(ref, digest, True):
                    raise ValueError(err)
                pages.append((ref, self.parsed_archive(ref, True)))
            batches.append(verify(pages, first, last))
        return batches

    def _shortline_envelope(self, day: str, source: str, entry_refs: tuple[str, ...],
                            snapshot: str | None) -> dict[str, Any]:
        if snapshot:
            wrapped = self.parsed_archive(snapshot, True)
            return wrapped.get("payload", {}).get("envelope") or wrapped
        if self.shortline_root:
            package = json_object(checked_path(self.shortline_root, "shortline/review-close.json").read_bytes())
            if package.get("version") == 1 and package.get("day") == day:
                for block in package["page"]["blocks"]:
                    env = block.get("envelope") or {}
                    refs = {e.get("raw_ref") for e in env.get("evidence", []) if e.get("raw_ref")}
                    if env.get("script") == source and refs == set(entry_refs):
                        return env
        return {}

    def shortline_evidence(self, day: str, key: str, payload: dict[str, Any], value: Any) -> tuple[str, str, str]:
        from .review_facts import _day, _fields, _periods_ok

        sources = payload.get("sources")
        if not isinstance(sources, list):
            return "invalid_evidence", "短线归档缺少来源记录", ""
        if key == "boards":
            if not isinstance(value, dict) or any(not str(k).isdigit() or int(k) < 1 or type(v) is not int or v <= 0
                                                  for k, v in value.items()) or sum(value.values()) != payload.get("limit_up"):
                return "partial_coverage", "连板数或分档合计与涨停总数不符", ""
        elif key == "dragon_detail_pointer":
            if not isinstance(value, str):
                return "invalid_value", "龙虎榜明细指针格式异常", ""
        elif key == "dragon_detail_available":
            if type(value) is not bool:
                return "invalid_value", "龙虎榜明细标记格式异常", ""
        elif not number(value):
            return "invalid_value", "短线读数须为有限数值", ""
        elif key.endswith("_rate") and not 0 <= value <= 1:
            return "invalid_value", "比率须为 0–1 小数", ""
        elif key not in ("money_effect_avg_ret", "money_effect_median_ret") and not key.endswith("_rate") and (
            type(value) is not int or value < 0
        ):
            return "invalid_value", "计数须为非负整数", ""
        if key in ("broken_rate", "seal_rate"):
            up, broken = payload.get("limit_up"), payload.get("broken")
            # The earliest archive stored the fraction to three decimal places.
            if number(up) and number(broken) and (not (up + broken) or abs(value - (broken if key == "broken_rate" else up) / (up + broken)) > 0.000501):
                return "invalid_value", "封板率或炸板率与池计数不符", ""
        if key == "dragon_stocks" and number(payload.get("dragon_rows")) and value > payload["dragon_rows"]:
            return "invalid_value", "去重上榜数超过明细条数", ""
        detail = "无法验证短线来源的日期或完整性"
        late = False
        for entry in sources:
            if not isinstance(entry, dict) or entry.get("kind") not in SHORTLINE_EVIDENCE[key]:
                continue
            source = str(entry.get("endpoint") or "")
            try:
                stamp = sh_stamp(entry.get("fetched_at"))
                if stamp.date().isoformat() < day:
                    continue
                if stamp > self.as_of:
                    late = True
                    continue
                raw_refs = entry.get("raw_refs")
                if not isinstance(raw_refs, list) or not raw_refs:
                    continue
                # The original dragon pages include an authoritative count and total page count.
                if key.startswith("dragon_"):
                    if all(ref.startswith("raw/dragon-history/") for ref in raw_refs):
                        candidate = next((batch[day] for batch in self.dragon_batches(day[:4])
                                          if day in batch and {ref for _, ref in batch[day]} == set(raw_refs)), None)
                        if candidate is None:
                            detail = "龙虎榜日明细无法关联到已验全的历史分页"
                            continue
                        count, codes = len(candidate), {code for code, _ in candidate}
                    else:
                        pages = [self.parsed_archive(ref, True)["result"] for ref in raw_refs]
                        rows = [r for page in pages for r in page["data"]]
                        totals = {(page["count"], page["pages"]) for page in pages}
                        unique = {r["TRADE_ID"] for r in rows if r["TRADE_ID"]}
                        if (totals != {(len(rows), len(pages))} or len(unique) != len(rows)
                                or any(r["TRADE_DATE"][:10] != day for r in rows)
                                or any(not re.fullmatch(r"[0-9]{6}", str(r["SECURITY_CODE"])) for r in rows)):
                            detail = "龙虎榜日期、唯一键、总页数或条数未对齐"
                            continue
                        count, codes = len(rows), {r["SECURITY_CODE"] for r in rows}
                    if (payload.get("dragon_rows"), payload.get("dragon_stocks")) != (count, len(codes)):
                        detail = "龙虎榜明细和去重数与原件不一致"
                        continue
                    if key == "dragon_detail_pointer" and value not in raw_refs or key == "dragon_detail_available" and value is not True:
                        detail = "龙虎榜指针或明细标记未与原件对齐"
                        continue
                    return "valid", "", source
                for ref in raw_refs:
                    self.archive_bytes(ref, capture=True)
                snapshot = entry.get("snapshot")
                env = self.shortline_envelope(day, source, tuple(raw_refs), snapshot if isinstance(snapshot, str) else None)
                extra = env.get("extra") or {}
                observed = _fields(env)
                if _day(env) != day or not _periods_ok(env, day) or env.get("script") != source:
                    continue
                complete_pool = extra.get("rows_total") in (observed.get("limit_up_pool_count"),
                                                            observed.get("yesterday_limit_up_pool_count"))
                if env.get("status") != "ok" and not (
                    env.get("status") == "partial" and (extra.get("settled") is True or complete_pool and isinstance(extra.get("rows_total"), int))
                ):
                    continue
                direct = {
                    "limit_up": ("limit_up_count", "limit_up_pool_count"),
                    "limit_down": ("limit_down_count",), "broken": ("break_board_count",),
                    "highest_board": ("ladder_highest",), "promotion_base": ("promotion_base",),
                    "promotion_promoted": ("promotion_promoted",), "promotion_rate": ("promotion_rate",),
                    "money_effect_sample": ("money_effect_sample", "yesterday_limit_up_pool_count"),
                    "money_effect_median_ret": ("money_effect_median_ret",), "deep_loss5": ("loss_deep5_count",),
                }.get(key, ())
                seen = [observed[field] for field in direct if field in observed]
                if seen and not any(number(raw) and abs(raw - value) <= 0.000001 for raw in seen):
                    detail = "短线事实与归档观测值不符"
                    continue
                if not seen and key not in ("boards", "highest_board", "money_effect_avg_ret",
                                            "money_effect_median_ret", "broken_rate", "seal_rate"):
                    continue
                if key == "boards" or key == "highest_board" and not seen:
                    from .review_facts import _boards

                    ladder = _boards(env)
                    if key == "boards" and value != ladder or key == "highest_board" and value != max(
                        (int(k) for k in ladder), default=0
                    ):
                        continue
                if key in ("money_effect_avg_ret", "money_effect_median_ret") and not seen:
                    from .review_facts import _mean, _median, _pool_changes

                    changes = _pool_changes(env)
                    computed = _mean(changes) if key == "money_effect_avg_ret" else _median(changes)
                    if len(changes) != payload.get("money_effect_sample") or computed is None or abs(computed - value) > 0.000001:
                        continue
                return "valid", "", source
            except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
                continue
        return ("after_cutoff", "短线证据晚于检查时点", "") if late else ("invalid_evidence", detail, "")

    def _stock_session(self, day: str) -> tuple[dict[str, dict[str, sqlite3.Row]], dict[str, set[str]], set[str], str]:
        rows = defaultdict(dict)
        for row in self.table_rows("stock_money_flow_daily", day):
            rows[row["scope_id"]][row["symbol"]] = row
        try:
            breadth = self.archive_root / "data" / "raw" / "daily-breadth" / f"{day}.json"
            dated = self.archive_root / "data" / "raw" / "Sina-moneyflow" / f"{day}-universe.json"
            if breadth.is_file():
                manifest = self.parsed_archive(str(breadth), False)
                if manifest.get("trade_date") != day:
                    raise ValueError("名册业务日不符")
                reference = manifest["sources"]["valuations"]
                excluded = set(manifest["suspended"]) | set(manifest.get("first_listings", ()))
            elif dated.is_file():
                refs = self.parsed_archive(str(dated), False)
                reference = refs["valuations"]
                excluded = set()
                # The check uses the date-bearing source rows for these exclusions.
                from .national_breadth_source import full_day_suspensions

                for key in ("ipos", "suspensions"):
                    ref = refs[key]
                    if self.checked_archive(ref["path"], ref["digest"], False):
                        raise ValueError(f"{key} 原件不可核验")
                    original = self.parsed_archive(ref["path"], False)
                    data = original.get("result")
                    if original.get("code") == 9201 and data is None:
                        continue
                    if not original.get("success") or data.get("pages") != 1 or data.get("count") != len(data["data"]):
                        raise ValueError(f"{key} 原件不完整")
                    if key == "ipos":
                        if any(row["LISTING_DATE"][:10] != day for row in data["data"]):
                            raise ValueError("上市日期不符")
                        excluded.update(row["SECUCODE"] for row in data["data"])
                    else:
                        excluded.update(full_day_suspensions(original, day))
            else:
                raise ValueError("缺少同日独立名册，不能以已写入行数为分母")
            if self.checked_archive(reference["path"], reference["digest"], False):
                raise ValueError("独立名册原件不可核验")
            data = self.parsed_archive(reference["path"], False)["result"]
            if data.get("pages") != 1 or data.get("count") != len(data["data"]):
                raise ValueError("独立名册分页数或条数未核全")
            if reference.get("fetched") and sh_stamp(reference["fetched"]) > self.as_of:
                raise ValueError("独立名册晚于检查时点")
            expected = defaultdict(set)
            for item in data["data"]:
                raw = item["SECUCODE"]
                match = re.fullmatch(r"(\d{6})\.(SH|SZ|BJ)", raw)
                if not match or item["TRADE_DATE"][:10] != day:
                    raise ValueError("独立名册股票代码或业务日不符")
                symbol = match[2].lower() + match[1]
                scope = {"SH": "SSE_A", "SZ": "SZSE_A", "BJ": "BSE_TOTAL"}[match[2]]
                if symbol in expected[scope]:
                    raise ValueError("独立名册有重复股票")
                expected[scope].add(symbol)
            exclusions = {val[-2:].lower() + val[:6] for val in excluded}
            verified = self.archive_root / "data" / "raw" / "Sina-moneyflow" / f"{day}-verified-halts.json"
            if verified.is_file():
                supplement = self.parsed_archive(str(verified), False)
                bao = supplement["bao"]
                bse = supplement["bse"]
                if (supplement["day"] != day or self.pit_path is None
                        or self.checked_archive(bao["path"], bao["digest"], False)
                        or sh_stamp(bao["fetched"]) > self.as_of
                        or bse and self.checked_archive(bse[0], bse[1], False)):
                    raise ValueError("补充停牌记录日期或原件不符")
                from .breadth import RELEASE_SHA

                if supplement["pit_sha256"] != RELEASE_SHA:
                    raise ValueError("补充停牌记录的 PIT 版本不符")
                confirmed = set(supplement["halted"])
                if len(confirmed) != len(supplement["halted"]):
                    raise ValueError("补充停牌记录重复")
                exclusions.update(confirmed)
            if not exclusions <= set().union(*expected.values()):
                raise ValueError("首日或停牌股票超出独立名册")
            listed = {r["scope_id"]: r["value"] for r in self.table_rows("market_daily", day)
                      if r["metric"] == "listed_count"}
            for exchange, scope in EXCHANGE_SCOPE.items():
                if self.session(exchange, day) in OPEN and (
                    listed.get(scope) is None or len(expected[scope]) != listed[scope]
                ):
                    raise ValueError("独立名册与交易所当天挂牌家数不符")
            return rows, expected, exclusions, ""
        except (OSError, ValueError, AttributeError, KeyError, TypeError) as e:
            error = str(e) if type(e) is ValueError else "独立名册结构异常"
            try:
                expected, excluded = self.historical_stock_members(day)
                if expected:
                    return rows, expected, excluded, ""
            except (OSError, ValueError, AttributeError, KeyError, TypeError) as fallback:
                error = str(fallback) if type(fallback) is ValueError else "历史补充名册证据异常"
            return rows, {}, set(), error

    def historical_stock_members(self, day: str) -> tuple[dict[str, set[str]], set[str]]:
        from .flow_evidence import PIT_PATH, RELEASE_SHA, SOURCE

        found = self.table_rows("sina_flow_quality", day)
        ids = {r["valuation_snapshot_id"] for r in found if "valuation_snapshot_id" in r.keys()}
        if len(ids) == 1 and (sid := next(iter(ids))) in self.snapshots and (
                self.snapshots[sid]["provider"] == "Sina-history-roster"):
            if self.snapshot(sid, day)[0] != "valid" or self.pit_path is None:
                raise ValueError("历史名册原件无法核对")
            proof = self.parsed_archive(self.snapshots[sid]["raw_path"], False)
            opened = {scope for ex, scope in EXCHANGE_SCOPE.items() if self.session(ex, day) in OPEN}
            if proof["trade_date"] != day or set(proof["roster"]) != opened or not proof["refs"]:
                raise ValueError("历史名册交易日或交易所不符")
            for path, digest in proof["refs"]:
                if (digest != RELEASE_SHA if path == PIT_PATH else self.checked_archive(path, digest, False)):
                    raise ValueError("历史名册原始行情校验失败")
            result = {}
            halts, first = set(proof["halted"]), set(proof["first"])
            for ex, scope in EXCHANGE_SCOPE.items():
                if scope not in opened:
                    continue
                values = proof["roster"][scope]
                members = set(values)
                prefix = {"SSE": "sh", "SZSE": "sz", "BSE": "bj"}[ex]
                if (len(members) != len(values) or len(members) != self.daily_metrics(day).get((scope,"listed_count"))
                        or len(members - halts) != proof["traded"][scope]
                        or any(not re.fullmatch(prefix + r"[0-9]{6}", v) for v in members)):
                    raise ValueError("历史分所名册与挂牌或成交证据不符")
                result[scope] = members
            if halts & first or not (halts | first) <= set().union(*result.values()):
                raise ValueError("历史停牌或上市范围不符")
            return result, halts | first
        refs = [self.snapshots[sid] for sid in ids if sid in self.snapshots and self.snapshots[sid]["provider"] == SOURCE]
        if len(refs) != 1:
            return {}, set()
        source, = refs
        if self.snapshot(source["snapshot_id"], day)[0] != "valid" or self.pit_path is None:
            raise ValueError("历史名册的独立原件或 PIT 快照不符")
        proof = self.parsed_archive(source["raw_path"], False)
        if proof.get("trade_date") != day or proof.get("pit") != {"path": PIT_PATH, "sha256": RELEASE_SHA, "adjustflag": "3"}:
            raise ValueError("历史名册的业务日或行情口径不符")
        bse = proof["bse_reconciliation"]
        if not bse or self.checked_archive(bse[0], bse[1], False):
            raise ValueError("历史名册缺少北交所对账原件")
        sources = {}
        for family in ("eastmoney", "ipo"):
            ref = proof[family]
            if self.checked_archive(ref["path"], ref["digest"], False) or sh_stamp(ref["fetched"]) > self.as_of:
                raise ValueError("历史名册的估值或 IPO 原件不符")
            raw = self.parsed_archive(ref["path"], False)
            if family == "ipo" and raw.get("code") == 9201 and raw.get("result") is None:
                sources[family] = []
                continue
            result = raw["result"]
            if result["pages"] != 1 or result["count"] != len(result["data"]):
                raise ValueError("历史名册原件不完整")
            sources[family] = result["data"]
        east = {record["SECUCODE"] for record in sources["eastmoney"] if record["TRADE_DATE"][:10] == day}
        if len(east) != len(sources["eastmoney"]):
            raise ValueError("历史名册原件有重复或跨日")
        if "302132.SZ" in east and day < "2025-02-17":
            if "300114.SZ" in east:
                raise ValueError("历史名册原件使用了两个重复代码")
            east.remove("302132.SZ")
            east.add("300114.SZ")
        pit_only, bse_only = proof["pit_only_quotes"], proof.get("bse_only_quotes", {})
        extras = pit_only.keys() | bse_only.keys()
        if east & extras or pit_only.keys() & bse_only.keys() or len(east | extras) != proof["expected"]:
            raise ValueError("历史补充名册与独立原件的证券集合不符")
        expected = defaultdict(set)
        for code in east | extras:
            match = re.fullmatch(r"([0-9]{6})\.(SH|SZ|BJ)", code)
            if not match:
                raise ValueError("历史名册证券代码异常")
            scope = {"SH": "SSE_A", "SZ": "SZSE_A", "BJ": "BSE_TOTAL"}[match[2]]
            expected[scope].add(match[2].lower() + match[1])
        daily = self.daily_metrics(day)
        counts = {scope: daily.get((scope, "listed_count")) for scope in EXCHANGE_SCOPE.values()}
        if "delisting_notice" in proof:
            from .delisting_evidence import reconcile
            correction = reconcile(self.archive_root, self.db, day, expected["SSE_A"], counts["SSE_A"])
            if not correction or proof["delisting_notice"] != correction:
                raise ValueError("摘牌日交易范围证据不符")
            counts["SSE_A"] = correction["eligible"]
        if any(len(expected[scope]) != counts[scope] for scope in EXCHANGE_SCOPE.values()):
            raise ValueError("历史名册分所挂牌家数与交易所不符")
        halts = set(proof["halted"])
        if any(item["LISTING_DATE"][:10] != day for item in sources["ipo"]):
            raise ValueError("历史名册 IPO 证据日期异常")
        ipo = {r["SECUCODE"][-2:].lower() + r["SECUCODE"][:6] for r in sources["ipo"]}
        if not halts | ipo <= set().union(*expected.values()) or len(halts) != len(proof["halted"]):
            raise ValueError("历史名册的停牌或 IPO 集合不符")
        return expected, halts | ipo

    def _is_compact_flow_day(self, day: str, scope: str, audit_rows: dict[str, sqlite3.Row]) -> bool:
        """True when cold per-stock rows were pruned after all compact summaries/caches completed."""
        if scope not in audit_rows:
            return False
        if not {"market_money_flow_daily", "sector_daily_stats", "vra_review_close"} <= self.tables:
            return False
        has_mkt = self.db.execute(
            "SELECT 1 FROM market_money_flow_daily WHERE trade_date=? AND scope_id IN (?,'ALL_A') LIMIT 1",
            (day, scope),
        ).fetchone() is not None
        if not has_mkt:
            return False
        sec_cols = {str(r[1]) for r in self.db.execute("PRAGMA table_info(sector_daily_stats)").fetchall()}
        if "sector_id" in sec_cols:
            scope_id = MARKET_SCOPE_TO_ID.get(scope, 0)
            has_sec = self.db.execute(
                "SELECT 1 FROM sector_daily_stats WHERE trade_date=? AND market_scope_id IN (?, 0) LIMIT 1",
                (day, scope_id),
            ).fetchone() is not None
        else:
            has_sec = self.db.execute(
                "SELECT 1 FROM sector_daily_stats WHERE trade_date=? AND market_scope IN (?,'ALL_A') LIMIT 1",
                (day, scope),
            ).fetchone() is not None
        if not has_sec:
            return False
        kinds = {
            r[0] for r in self.db.execute(
                "SELECT kind FROM vra_review_close WHERE trade_date=? AND kind IN ('flow_day','history_flow_day')",
                (day,),
            ).fetchall()
        }
        return kinds == {"flow_day", "history_flow_day"}

    def stock_flow(self, day: str) -> Iterator[QualityRow]:
        stores, expected, excluded, error = self.stock_session(day)
        audit_rows = {r["scope_id"]: r for r in self.table_rows("sina_flow_quality", day)}
        public = {r["scope_id"]:r for r in self.table_rows("free_flow_coverage",day)}
        for exchange, scope in EXCHANGE_SCOPE.items():
            if self.session(exchange, day) not in OPEN:
                yield self.row("stock_flow", day, scope, "membership", "not_applicable", detail="市场未开市")
                continue
            rows = stores.get(scope, {})
            compact_day = (not rows) and self._is_compact_flow_day(day, scope, audit_rows)
            if compact_day:
                traded = audit_rows[scope]["traded_count"] if "traded_count" in audit_rows[scope].keys() else None
                detail = "compact 精简模式：逐股冷明细已按策略裁剪，汇总/行业日统计/质量审计与收盘事实齐全"
                yield self.row("stock_flow", day, scope, "membership", "valid", detail=detail, value=traded)
                for metric in STOCK_FIELDS:
                    yield self.row("stock_flow", day, scope, metric, "valid", detail=detail, value=traded)
            else:
                roster = expected.get(scope, set())
                absent = roster - rows.keys()
                extra = rows.keys() - roster if not error else set()
                mark = "unverified_denominator" if error else "partial_coverage" if absent or extra else "valid"
                if scope in public and not rows:
                    info = public[scope]
                    error_detail = (f"免费来源成交候选 {info['active']}，价格吻合 {info['matched']}，"
                                    f"缺行 {info['absent']}，价格差异 {info['price_differences']}，"
                                    f"空成交 {info['empty_trades']}，名册 {info['verification']}，未发布全市场数据")
                else:
                    error_detail = error
                yield self.row("stock_flow", day, scope, "membership", mark,
                               detail=error_detail or f"名册 {len(roster)}，缺 {len(absent)}，多 {len(extra)}", value=len(rows))
                for symbols, status in ((absent, "missing_row"), (extra, "unexpected_entity")):
                    for symbol in sorted(symbols):
                        yield self.row("stock_flow", day, scope, "membership", status, entity=symbol)
                for metric in STOCK_FIELDS:
                    # Suspended securities have valid zero amount facts, but no return;
                    # first listings are also excluded from comparable returns.
                    members = roster - excluded if metric == "return_pct" else roster
                    sample = (rows[s] for s in members & rows.keys()) if not error else rows.values()
                    present = zero = invalid = 0
                    for r in sample:
                        val = r[metric] if metric in r.keys() else None
                        if missing(val):
                            continue
                        if metric == "industry" and isinstance(val, str) or metric != "industry" and number(val):
                            present += 1
                            zero += int(type(val) in (int, float) and val == 0)
                        else:
                            invalid += 1
                    status = ("missing_row" if not rows else "invalid_value" if invalid else "missing_value" if not present
                              else "unverified_denominator" if error else "partial_coverage" if present < len(members)
                              else "valid")
                    if not error and not members:
                        status = "not_applicable"
                    detail = f"有值 {present}，实值为零 {zero}，已入库 {len(rows)}，名册分母 {len(members) if not error else '待核'}"
                    yield self.row("stock_flow", day, scope, metric, status, detail=detail, value=present)
            quality = audit_rows.get(scope)
            for metric in FLOW_QUALITY:
                if quality is not None and (
                    metric == "tencent_differences" and quality["tencent_compared"] == 0
                    or metric == "side_amount_differences" and quality["same_day_sides"] == 0
                ):
                    yield self.row("stock_flow", day, scope, metric, "not_applicable",
                                   definition="sina_flow_quality", detail="没有独立对照样本")
                else:
                    row = self.check_sql("stock_flow", day, scope, metric, quality,
                                         sid_field="valuation_snapshot_id", definition="sina_flow_quality")
                    if row.status == "valid" and quality is not None and "source_through" in quality.keys():
                        try:
                            if sh_stamp(quality["source_through"]) > self.as_of:
                                row = self.row("stock_flow", day, scope, metric, "after_cutoff", value=row.value,
                                               definition="sina_flow_quality", detail="逐股核对版本晚于检查时点")
                        except (TypeError, ValueError):
                            row = self.row("stock_flow", day, scope, metric, "invalid_evidence", value=row.value,
                                           definition="sina_flow_quality", detail="逐股核对时间格式异常")
                    yield row

    def market_flow(self, day: str) -> Iterator[QualityRow]:
        published = {(r["dimension"], r["scope_id"]): r for r in self.table_rows("market_money_flow_daily", day)}
        for scope in ("ALL_A", *EXCHANGE_SCOPE.values()):
            if scope in EXCHANGE_SCOPE.values() and not any(
                s == scope and self.session(e, day) in OPEN for e, s in EXCHANGE_SCOPE.items()
            ):
                continue
            dimension = "national" if scope == "ALL_A" else "market"
            row = published.get((dimension, scope))
            for metric in ("stock_count", "traded_count", *FLOW_NET, *FLOW_TOTAL, *FLOW_SIDES, "gross_in_minor", "gross_out_minor"):
                yield self.check_sql("market_flow", day, scope, metric, row, sid_field=None, definition=dimension)

    def _daily_metrics(self, day: str) -> dict[tuple[str, str], float]:
        return {(r["scope_id"], r["metric"]): r["value"] for r in self.table_rows("market_daily", day)}

    def derived(self, day: str) -> Iterator[QualityRow]:
        i = self.archive_trade_days.index(day)
        active = [scope for exchange, scope in EXCHANGE_SCOPE.items() if self.session(exchange, day) in OPEN]
        yield from self.distribution_and_style(day)
        for scope in ("ALL_A", *active):
            venues = active if scope == "ALL_A" else [scope]
            for key, width, fields_required in (
                ("turnover_change", 2, ("turnover",)), ("turnover_average20", 21, ("turnover",)),
                ("turnover_rate", 1, ("turnover", "float_cap")),
            ):
                window = self.archive_trade_days[max(0, i - width + 1):i + 1]
                gaps = []
                if len(window) < width:
                    gaps.append("缺前序交易日")
                elif any(self.session("SSE", (day_value(window[0]) + timedelta(days=n)).isoformat()) is None
                         for n in range((day_value(day) - day_value(window[0])).days + 1)):
                    gaps.append("窗口日历缺档")
                data_window = window[:-1] if key == "turnover_average20" else window
                totals = []
                for d in data_window:
                    expected = [s for e, s in EXCHANGE_SCOPE.items() if self.session(e, d) in OPEN] if scope == "ALL_A" else venues
                    if scope == "BSE_TOTAL" and d < BSE_START:
                        gaps.append(f"{d}:BSE 未开市")
                        continue
                    from_day = self.daily_metrics(d)
                    missing_keys = [(s, k) for s in expected for k in fields_required if not number(from_day.get((s, k)))]
                    if missing_keys:
                        gaps.extend(f"{d}:{s}:{k}" for s, k in missing_keys)
                    else:
                        totals.append([sum(from_day[s, k] for s in expected) for k in fields_required])
                value = None
                status = "dependency_missing" if gaps else "valid"
                if not gaps:
                    if key == "turnover_average20":
                        value = sum(r[0] for r in totals) / 20
                    elif key == "turnover_change":
                        value = totals[-1][0] - totals[0][0]
                    elif totals[0][1] == 0:
                        status = "not_applicable"
                    else:
                        value = 100 * totals[0][0] / totals[0][1]
                yield self.row("derived", day, scope, key, status, value=value,
                               detail="缺前置值 " + ", ".join(gaps) if gaps else "交易所日报窗口齐全")
        current = self.fact(day, "index_valuation") or {}
        for key, deps in (("earnings_yield", ("pe_total",)),
                          ("earnings_yield_spread", ("pe_total", "treasury_10y_percent")),
                          ("dividend_yield_spread", ("dividend_yield_total_percent", "treasury_10y_percent"))):
            gap = [k for k in deps if current.get("date") != day or not number(current.get(k)) or
                   self.fact_evidence(day, "index_valuation", k, current, current[k])[0] != "valid"]
            undefined = not gap and "pe_total" in deps and current["pe_total"] <= 0
            status = "dependency_missing" if gap else "not_applicable" if undefined else "valid"
            value = None
            if status == "valid":
                base = current["dividend_yield_total_percent"] if key == "dividend_yield_spread" else round(100 / current["pe_total"], 2)
                value = round(base - current["treasury_10y_percent"], 2) if key.endswith("_spread") else base
            yield self.row("derived", day, "ALL_A", key, status, detail=", ".join(gap), value=value)
        margin_facts = {
            key: self.fact(self.archive_trade_days[i - n], "margin_balance") or {}
            for key, n in (("balance_change_5", 5), ("balance_change_20", 20)) if i >= n
        }
        today = self.fact(day, "margin_balance") or {}
        for metric in ("balance_change_5", "balance_change_20"):
            candidates = (today, margin_facts.get(metric, {}))
            gap = [str(p.get("date") or "缺前序交易日") for p in candidates if not number(p.get("balance"))]
            yield self.row("derived", day, "ALL_A", metric, "dependency_missing" if gap else "valid", detail=", ".join(gap))

    def events(self, day: str) -> Iterator[QualityRow]:
        for table, date_field, scope in (
            ("market_event", "published_local_date", "published"),
            ("event_market", "reaction_date", "reaction"),
            ("event_calendar_entry", "calendar_date", "calendar"),
        ):
            rows = self.table_rows(table, day, day_field=date_field)
            yield self.row("events", day, scope, "source_coverage", "unverified_denominator",
                           definition=table, value=len(rows), detail="已存条数，源覆盖和合法空集需要独立证明")
            if table == "market_event":
                for row in sorted(rows, key=lambda r: r["event_id"]):
                    sid = row["snapshot_id"]
                    status, detail, source = self.snapshot(sid, day)
                    if any(missing(row[k]) for k in ("title", "issuer", "published_timezone", "summary")):
                        status, detail = "missing_value", "已存公告缺标题、发布者、时区或正文摘要"
                    yield self.row("events", day, scope, "archived_event", status, definition=table,
                                   value=row["category"], entity=str(row["event_id"]), snapshot_id=sid,
                                   detail=detail, source=source)

    def run(self, groups: tuple[str, ...]) -> Iterator[QualityRow]:
        if not self.trade_days and not any(self.session("SSE", day) is None for day in self.days):
            raise ValueError("指定范围没有已知交易日，无法建立应有交易日键")
        # A group filter still requires the calendars that define its key universe.
        calendars = SESSIONS if "calendar" in groups or "connect" in groups else tuple(EXCHANGE_SCOPE)
        handlers = {
            "market_daily": lambda d: self.market(d, "market_daily"),
            "breadth": lambda d: self.market(d, "breadth"),
            "margin_balance": lambda d: self.json_facts(d, "margin_balance"),
            "index_valuation": lambda d: self.json_facts(d, "index_valuation"),
            "shortline_facts": lambda d: self.json_facts(d, "shortline_facts"),
            "index": self.index, "connect": self.connect, "margin_flow": self.margin_flow,
            "stock_flow": self.stock_flow, "market_flow": self.market_flow,
            "derived": self.derived, "events": self.events,
        }
        for day in self.days:
            yield from (row for row in self.calendar_rows(day, calendars)
                        if row.status != "valid" or "calendar" in groups)
            if self.session("SSE", day) in OPEN:
                for group in groups:
                    if group != "calendar":
                        yield from handlers[group](day)


def audit(db: Path, start: str, end: str, *, as_of: datetime | None = None,
          groups: Iterable[str] | None = None, shortline_root: Path | None = None) -> Iterator[QualityRow]:
    """Yield a consistent SQLite snapshot of the requested dates."""
    start_date, end_date = day_value(start), day_value(end)
    cutoff = datetime.now(TZ) if as_of is None else sh_stamp(as_of.isoformat())
    if start_date > end_date or end_date > cutoff.date() or start < START:
        raise ValueError(f"日期范围须从 {START} 起，起始日不晚于结束日，结束日不晚于检查时点")
    selected = available_groups(groups)
    path = db.resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        yield from ReviewAudit(connection, path, start, end, cutoff, shortline_root).run(selected)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--as-of", type=sh_stamp, default=None)
    parser.add_argument("--groups", help="逗号分隔 " + ",".join(GROUPS))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--gaps-only", action="store_true", help="CSV 仅保留未齐或待披露键")
    parser.add_argument("--baseline", type=Path, help="同规则、时点、范围的完整历史输出目录")
    parser.add_argument("--shortline-root", type=Path, help="可选的本机短线快照根目录")
    args = parser.parse_args(argv)
    cutoff = args.as_of or datetime.now(TZ)
    try:
        selected = available_groups(args.groups.split(",") if args.groups is not None else None)
        args.out.mkdir(parents=True, exist_ok=True)
        keys = args.out / "keys.csv"
        summary_path = args.out / "summary.json"
        diff_path = args.out / "difference.csv"
        if any(p.is_symlink() or p.resolve() == args.db.resolve() for p in (keys, summary_path, diff_path)):
            raise ValueError("输出不能是链接或覆盖市场库")
        if args.baseline and (args.gaps_only or args.baseline.resolve() == args.out.resolve()):
            raise ValueError("基线比对需要独立目录和完整键输出")
        with TemporaryDirectory(prefix=".review-quality-", dir=args.out) as scratch:
            scratch = Path(scratch)
            result = collect(args.db, args.start, args.end, cutoff, selected, args.gaps_only,
                             scratch / "keys.csv", args.shortline_root)
            if args.baseline:
                result["comparison"] = compare(args.baseline, scratch / "keys.csv", scratch / "difference.csv", result)
            (scratch / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            (scratch / "keys.csv").replace(keys)
            if args.baseline:
                (scratch / "difference.csv").replace(diff_path)
            (scratch / "summary.json").replace(summary_path)
        print(f"到期 {result['expected_due']}，已核 {result['valid']}，未解决 {result['unresolved']}，待披露 {result['counts']['not_due']}")
        comparison = result.get("comparison", {})
        return int(bool(result["unresolved"] or comparison.get("degraded") or comparison.get("value_changed")))
    except (sqlite3.Error, ValueError, OSError) as exc:
        print(f"检查失败：{exc}", file=sys.stderr)
        return 2


def collect(db: Path, start: str, end: str, cutoff: datetime, selected: tuple[str, ...],
            gaps_only: bool, keys: Path, shortline_root: Path | None = None) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    by_group: dict[str, Counter[str]] = defaultdict(Counter)
    earliest = None
    zeros = 0
    with keys.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=[f.name for f in fields(QualityRow)])
        writer.writeheader()
        for row in audit(db, start, end, as_of=cutoff, groups=selected, shortline_root=shortline_root):
            counts[row.status] += 1
            by_group[row.group][row.status] += 1
            if row.status == "valid" and type(row.value) in (int, float) and row.value == 0:
                zeros += 1
            if row.status not in NON_GAPS:
                earliest = row.trade_date if earliest is None else min(earliest, row.trade_date)
            if not gaps_only or row.status not in ("valid", "not_applicable"):
                value = row.value if not isinstance(row.value, float) or isfinite(row.value) else str(row.value)
                writer.writerow({**asdict(row), "value": json.dumps(value, ensure_ascii=False, allow_nan=False)})
    due = sum(count for state, count in counts.items() if state not in ("not_due", "not_applicable"))
    unresolved = due - counts["valid"]
    return {
        "rule_version": RULE_VERSION, "start": start, "end": end, "as_of": cutoff.isoformat(),
        "groups": selected, "counts": dict(counts) | {"not_due": counts["not_due"]},
        "by_group": by_group, "earliest_unresolved": earliest,
        "expected_due": due, "valid": counts["valid"], "unresolved": unresolved,
        "proved_unavailable": 0, "coverage": counts["valid"] / due if due else None,
        "valid_zero": zeros, "gaps_only": gaps_only, "not_checked": NOT_CHECKED,
        "shortline_archive_included": shortline_root is not None,
    }


KEY_FIELDS = ("trade_date", "scope", "entity", "metric", "definition")


def by_day(stream: Any) -> Iterator[tuple[str, dict[tuple[str, ...], dict[str, str]]]]:
    reader = csv.DictReader(stream)
    previous = ""
    for day, items in groupby(reader, key=lambda row: row["trade_date"]):
        if day <= previous:
            raise ValueError("基线或本次逐键输出未按日期顺序排列")
        previous = day
        rows = {}
        for row in items:
            key = tuple(row[k] for k in KEY_FIELDS)
            if key in rows:
                raise ValueError(f"重复的业务键 {key}")
            rows[key] = row
        yield day, rows


def compare(baseline: Path, current: Path, difference: Path, summary: dict[str, Any]) -> Counter[str]:
    before = json_object((baseline / "summary.json").read_text())
    for key in ("rule_version", "start", "end", "as_of", "groups", "gaps_only", "shortline_archive_included"):
        expected = list(summary[key]) if key == "groups" else summary[key]
        if before.get(key) != expected:
            raise ValueError(f"基线参数有变化 {key}")
    counts: Counter[str] = Counter()
    with ((baseline / "keys.csv").open(encoding="utf-8", newline="") as old_file,
          current.open(encoding="utf-8", newline="") as new_file,
          difference.open("w", encoding="utf-8", newline="") as out):
        writer = csv.writer(out)
        writer.writerow((*KEY_FIELDS, "change", "before_status", "after_status", "before_value", "after_value"))
        old_days, new_days = by_day(old_file), by_day(new_file)
        old, new = next(old_days, None), next(new_days, None)
        while old is not None or new is not None:
            day = min(part[0] for part in (old, new) if part is not None)
            old_rows = old[1] if old and old[0] == day else {}
            new_rows = new[1] if new and new[0] == day else {}
            for key in sorted(old_rows.keys() | new_rows.keys()):
                left, right = old_rows.get(key, {}), new_rows.get(key, {})
                a, b = left.get("status", ""), right.get("status", "")
                av, bv = left.get("value", ""), right.get("value", "")
                if a == b == "valid":
                    change = "value_changed" if json.loads(av) != json.loads(bv) else "unchanged"
                elif a == "valid":
                    change = "degraded"
                elif b == "valid":
                    change = "recovered"
                elif a == b:
                    change = "unchanged"
                else:
                    change = "status_changed"
                counts[change] += 1
                if change != "unchanged":
                    writer.writerow((*key, change, a, b, av, bv))
            if old is not None and old[0] == day:
                old = next(old_days, None)
            if new is not None and new[0] == day:
                new = next(new_days, None)
    return counts


if __name__ == "__main__":
    raise SystemExit(main())

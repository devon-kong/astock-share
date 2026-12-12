"""Recover missing dated flow-price evidence from the verified unadjusted PIT release."""
from collections import Counter
from contextlib import closing
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import lru_cache
from hashlib import sha256
import json

import duckdb
import requests

from .daily_breadth import API, official_anchors, prices, report_rows
from .objects import lookup, write_capture
from .pit_snapshot import RELEASE_BYTES, RELEASE_SHA, verify
from .sources import Snapshot
from .breadth import BREADTH_RELEASE

PIT_PATH = "data/raw/breadth/ashare_pit.duckdb"
STOCK_MARKETS = {"SSE": ("SH", "SSE_A"), "SZSE": ("SZ", "SZSE_A")}
CODE_CHANGE = "2025-02-17"
RATE_PRECISION = Decimal("0.0001")
SOURCE = "Sina-flow-evidence"


@lru_cache(maxsize=2)
def _checked_pit(path, mtime_ns):
    verify(path, RELEASE_BYTES, RELEASE_SHA)


def _eastmoney_ref(root, day):
    params = dict(reportName="RPT_VALUEANALYSIS_DET", columns="ALL", filter=f"(TRADE_DATE='{day}')",
                  pageSize=6000, pageNumber=1, sortColumns="SECUCODE", sortTypes=1)
    url = requests.Request("GET", API, params=params).prepare().url
    key = sha256(url.encode()).hexdigest()
    ref = json.loads(lookup(root, f"data/raw/national-breadth-valuations/{key}.ref"))
    if ref.get("url") != url or ref.get("provider") != "national-breadth-valuations":
        raise ValueError(f"{day} 东财原件查询地址不符")
    return ref


def _pit_rows(pit, day):
    _checked_pit(pit, pit.stat().st_mtime_ns)
    with closing(duckdb.connect(str(pit), read_only=True)) as source:
        return source.execute("""
            SELECT exchange,symbol,cast(list_date as varchar),cast(delist_date as varchar),
                   close,preclose,volume,amount,tradestatus,pctChg
            FROM bars JOIN security_master USING(security_id)
            WHERE trade_date=? AND adjustflag='3'
              AND ((exchange='SSE' AND starts_with(symbol,'6')) OR
                   (exchange='SZSE' AND (starts_with(symbol,'0') OR starts_with(symbol,'3'))))
              AND (list_date IS NULL OR trade_date>=list_date)
              AND (delist_date IS NULL OR trade_date<delist_date)
              AND NOT (exchange='SZSE' AND symbol='302132' AND trade_date<DATE '2025-02-17')
              AND NOT (exchange='SZSE' AND symbol='300114' AND trade_date>=DATE '2025-02-17')
            ORDER BY exchange,symbol
        """, (day,)).fetchall()


def _decimal(value, label):
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"{label} 不是有效数") from exc
    if not number.is_finite():
        raise ValueError(f"{label} 不是有限数")
    return number


def _validated_hs(day, eastmoney, pit_rows, official):
    # The vendor retrospectively relabels this known SZSE code change. Keep the
    # historical effective business key and compare its actual quote to the PIT row.
    east = {key: row for key, row in eastmoney.items() if not key.endswith(".BJ")}
    if day < CODE_CHANGE and "302132.SZ" in east:
        if "300114.SZ" in east:
            raise ValueError(f"{day} 东财同一证券在历史日出现两个代码")
        east["300114.SZ"] = east.pop("302132.SZ")
    expected, quotes, missing = {}, {}, {}
    listed, halts = Counter(), Counter()
    for exchange, symbol, first, last, close, previous, volume, amount, status, pct in pit_rows:
        suffix, scope = STOCK_MARKETS[exchange]
        code = f"{symbol}.{suffix}"
        if code in quotes or first is None or first > day or (last is not None and day >= last):
            raise ValueError(f"{day} {code} PIT 挂牌期或唯一键异常")
        listed[scope] += 1
        stock = f"{suffix.lower()}{symbol}"
        close = _decimal(close, f"{day} {code} 收盘")
        if close <= 0 or status not in (0, 1):
            raise ValueError(f"{day} {code} PIT 收盘或停牌标志异常")
        if status == 0:
            if volume not in (None, 0) or amount not in (None, 0):
                raise ValueError(f"{day} {code} PIT 停牌记录有成交")
            halts[scope] += 1
        elif not volume or volume < 0 or amount is None or _decimal(amount, f"{day} {code} 成交额") <= 0:
            raise ValueError(f"{day} {code} PIT 成交记录缺成交量或金额")
        rate = None
        if status == 1 and first != day:
            prev = _decimal(previous, f"{day} {code} 前收")
            rate = _decimal(pct, f"{day} {code} 涨跌幅")
            if prev <= 0 or ((close - prev) * 100 / prev).quantize(RATE_PRECISION, rounding=ROUND_HALF_UP) != rate:
                raise ValueError(f"{day} {code} PIT 涨跌幅与当日收盘及除权参考前收不符")
        report = east.get(code)
        if report is not None:
            if _decimal(report["CLOSE_PRICE"], f"{day} {code} 东财收盘") != close:
                raise ValueError(f"{day} {code} PIT 与东财同日未复权收盘不符")
            if rate is not None and report.get("CHANGE_RATE") is not None:
                source_rate = _decimal(report["CHANGE_RATE"], f"{day} {code} 东财涨跌幅")
                if source_rate.quantize(RATE_PRECISION, rounding=ROUND_HALF_UP) != rate:
                    raise ValueError(f"{day} {code} PIT 与东财同日涨跌幅不符")
                rate = source_rate
            quote = {**report, "SECUCODE": code, "CHANGE_RATE": rate}
        else:
            quote = {"SECUCODE": code, "TRADE_DATE": day, "CLOSE_PRICE": close, "CHANGE_RATE": rate}
            missing[code] = {"close": str(close), "return": str(rate) if rate is not None else None,
                             "status": status}
        quotes[code] = quote
        expected[stock] = (status == 1, rate)
    if east.keys() - quotes.keys():
        raise ValueError(f"{day} 东财证券未在 PIT 当日上市范围中: {sorted(east.keys()-quotes.keys())[:8]}")
    for _, scope in STOCK_MARKETS.values():
        if listed[scope] != official[scope]["listed_count"]["value"]:
            raise ValueError(f"{day} {scope} PIT 挂牌家数与交易所不符")
        halt_info = official[scope].get("suspended_count")
        if halt_info and halt_info["value"] is not None and halts[scope] != halt_info["value"]:
            raise ValueError(f"{day} {scope} PIT 停牌家数与交易所不符")
    if not east or not expected:
        raise ValueError(f"{day} 缺少沪深 PIT/东财重叠行情")
    return expected, quotes, missing


@lru_cache(maxsize=2)
def _bse_manifest(path, digest):
    from .bse_breadth_source import checked_file

    return json.loads(checked_file(path, digest))


def _complete_bse(day, observed, manifest, official_count):
    from bs4 import BeautifulSoup
    from .bse_breadth_source import checked_file, jsonp

    _, path, digest = manifest["exchange_daily"][day]
    report, = [row for row in jsonp(checked_file(path, digest))
               if row["rq"] == day.replace("-", "") and row["xxzrlx"] == "2"]
    if report["gpgsjs"] != official_count:
        raise ValueError(f"{day} 北交所两份官方日报挂牌数不符")
    # The 2025 cross section omits some stocks now delisted. Only archived
    # membership with a dated delisting may supply a missing code.
    if len(observed) == official_count:
        return observed, {}
    retired = manifest["rosters"][-1]
    html = BeautifulSoup(checked_file(retired["path"], retired["digest"]), "html.parser")
    quotes = dict(observed)
    proof = {}
    for table in html.select("table"):
        rows = table.select("tr")
        titles = [cell.get_text(strip=True) for cell in rows[0].select("th,td")] if rows else []
        if "北交所上市日" not in titles or not {"北交所终止上市日", "退市日"}.intersection(titles):
            continue
        for row in rows[1:]:
            fields = dict(zip(titles, [cell.get_text(strip=True) for cell in row.select("th,td")]))
            code = fields.get("股票代码", "")
            if not code.isdigit():
                continue
            ended = fields.get("退市日") or fields["北交所终止上市日"]
            if not fields["北交所上市日"][:10] <= day < ended[:10] or code + ".BJ" in quotes:
                continue
            url, source_path, source_digest = manifest["bars"][code]
            raw = json.loads(checked_file(source_path, source_digest))["data"]
            if raw.get("code") != code:
                raise ValueError(f"{day} 北交所历史行情的证券代码不符")
            dated = [line.split(",") for line in raw["klines"] if line.startswith(day + ",")]
            if len(dated) > 1:
                raise ValueError(f"{day} 北交所日线出现重复记录")
            close = rate = None
            if dated:
                _, _, raw_close, _, _, volume, amount, _, pct, move, *_ = dated[0]
                close = _decimal(raw_close, f"{day} {code} 收盘")
                move = _decimal(move, f"{day} {code} 涨跌额")
                if int(volume) <= 0 or Decimal(amount) <= 0 or close <= 0 or close - move <= 0:
                    raise ValueError(f"{day} {code} 北交所日线成交量或参考价异常")
                rate = (move * 100 / (close - move)).quantize(RATE_PRECISION, rounding=ROUND_HALF_UP)
                if rate.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) != Decimal(pct):
                    raise ValueError(f"{day} {code} 北交所日线涨跌幅无法按涨跌额复算")
                for return_url, return_path, return_digest in manifest["comparable_returns"].get(code, []):
                    if not return_url.startswith("https://q.stock.sohu.com/"):
                        continue
                    comparison, = json.loads(checked_file(return_path, return_digest))
                    if comparison.get("code") != "cn_" + code:
                        raise ValueError(f"{day} {code} 北交所历史收益备源代码不符")
                    reference = [r for r in comparison.get("hq", []) if r[0] == day]
                    if reference:
                        (_, _, check_close, check_move, check_rate, *_), = reference
                        if (Decimal(check_close), Decimal(check_move), Decimal(check_rate.removesuffix("%"))) != (
                            close, move, Decimal(pct)
                        ):
                            raise ValueError(f"{day} {code} 北交所历史日线与搜狐原件不符")
            key = code + ".BJ"
            quotes[key] = {"SECUCODE": key, "TRADE_DATE": day, "CLOSE_PRICE": close, "CHANGE_RATE": rate}
            proof[key] = {"close": str(close) if close is not None else None,
                          "return": str(rate) if rate is not None else None, "status": int(bool(dated)),
                          "raw": [url, source_path, source_digest]}
    if len(quotes) != official_count:
        raise ValueError(f"{day} 补证后北交所挂牌家数仍与官方日报不符")
    return quotes, proof


def fallback_evidence(db, raw, day, *, bse_halts, persist=True):
    """Return the normal expected/quotes/refs tuple, or fail closed on an unproven date."""
    if not "2025-01-02" <= day <= "2026-09-24" or date.fromisoformat(day).isoformat() != day:
        raise ValueError(f"{day} 超出本地未复权 PIT 可验范围")
    root = raw.parent.parent
    east_ref = _eastmoney_ref(root, day)
    east = prices(east_ref, day)
    official = official_anchors(db, day)
    for scope, halted in db.execute("""SELECT scope_id,value
        FROM market_daily JOIN source_snapshot USING(snapshot_id) WHERE trade_date=?
        AND metric='suspended_count' AND value IS NOT NULL AND scope_id IN ('SSE_A','SZSE_A')
        AND provider IN ('SSE','SZSE','SZSE-security-daily','daily-breadth')""", (day,)):
        official[scope]["suspended_count"] = {"value": halted}
    pit_rows = _pit_rows(root / PIT_PATH, day)
    from .delisting_evidence import reconcile
    notice = reconcile(root, db, day, {"sh"+r[1] for r in pit_rows if r[0]=="SSE"},
                       official["SSE_A"]["listed_count"]["value"])
    eligible = dict(official)
    if notice:
        eligible["SSE_A"] = {**official["SSE_A"], "listed_count": {"value": notice["eligible"]}}
    expected, quotes, missing = _validated_hs(day, east, pit_rows, eligible)
    beijing = {code: row for code, row in east.items() if code.endswith(".BJ")}
    bse_count = official["BSE_TOTAL"]["listed_count"]["value"]
    bj_proof = {}
    if len(beijing) != bse_count:
        bse_snapshot = db.execute("""SELECT raw_path,sha256 FROM market_daily JOIN source_snapshot USING(snapshot_id)
            WHERE scope_id='BSE_TOTAL' AND trade_date=? AND metric='up_count'
              AND provider='BSE-breadth-reconciliation'""", (day,)).fetchone()
        if not bse_snapshot:
            raise ValueError(f"{day} 北交所东财挂牌短缺且无已核验日线归档")
        beijing, bj_proof = _complete_bse(day, beijing, _bse_manifest(*bse_snapshot), bse_count)
    halt_keys, bse_ref = bse_halts(db, day, {"bj" + code[:6]: None for code in beijing})
    if not bse_ref:
        raise ValueError(f"{day} 缺少可核对北交所停牌范围的日线归档")
    if not halt_keys <= {"bj" + code[:6] for code in beijing}:
        raise ValueError(f"{day} 北交所停牌代码超出挂牌范围")
    for code, row in beijing.items():
        symbol = "bj" + code[:6]
        halted = symbol in halt_keys
        rate = row.get("CHANGE_RATE")
        if not halted and rate is None:
            raise ValueError(f"{day} {code} 北交所成交股缺东财涨跌幅")
        expected[symbol] = (not halted, None if halted else rate)
        quotes[code] = row
    # IPO rows are separate evidence. A listing-day move lacks a comparable
    # previous close under the existing daily review definition.
    ipo_url = requests.Request("GET", API, params=dict(reportName="RPTA_APP_IPOAPPLY", columns="ALL",
                              filter=f"(LISTING_DATE='{day}')", pageSize=500)).prepare().url
    ipo_key = sha256(ipo_url.encode()).hexdigest()
    ipo_ref = json.loads(lookup(root, f"data/raw/national-breadth-ipo/{ipo_key}.ref"))
    if ipo_ref.get("url") != ipo_url or ipo_ref.get("provider") != "national-breadth-ipo":
        raise ValueError(f"{day} 东财 IPO 原件查询地址不符")
    for row in report_rows(ipo_ref, allow_empty=True):
        code = row["SECUCODE"]
        symbol = code[-2:].lower() + code[:6]
        if row["LISTING_DATE"][:10] != day or symbol not in expected:
            raise ValueError(f"{day} IPO 原件和当日证券范围不符")
        expected[symbol] = (expected[symbol][0], None)
    evidence = {"trade_date": day, "pit": {"path": PIT_PATH, "sha256": RELEASE_SHA, "adjustflag": "3"},
                "eastmoney": east_ref, "ipo": ipo_ref, "bse_reconciliation": bse_ref,
                "pit_only_quotes": missing, "bse_only_quotes": bj_proof, "expected": len(expected),
                "listed_by_scope": {key: item["listed_count"]["value"] for key, item in official.items()},
                "halted": sorted(s for s, (active, _) in expected.items() if not active)}
    if notice:
        evidence["delisting_notice"] = notice
    body = json.dumps(evidence, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    digest = sha256(body).hexdigest()
    path = f"data/raw/{SOURCE}/{digest}.raw"
    if persist:
        write_capture(root, root / path, body, None, b"")
    ref = Snapshot(SOURCE, f"{BREADTH_RELEASE}#trade_date={day}", path, digest,
                   max(east_ref["fetched"], ipo_ref["fetched"]))
    return expected, quotes, {"valuations": vars(ref), "ipos": ipo_ref}

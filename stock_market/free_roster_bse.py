"""Verify dated BSE membership and unadjusted daily bars from archived public originals."""

from collections import Counter
from datetime import date
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit
import json
import re

from bs4 import BeautifulSoup

from .bse_breadth_source import MAPPING, jsonp, reconcile
from .sources import BSE_START, from_cny


PILOT_CODES = {"833819", "830799", "831445", "430489", "839167", "834682"}
PILOT_ANNOUNCEMENT = "https://www.cgws.com/cczq/fhbnqgg/202505/t20250506_320027.html"


def code_change(old, new):
    switch = ("2025-05-06", PILOT_ANNOUNCEMENT) if old in PILOT_CODES else ("2025-10-09", MAPPING)
    return ("bj" + old, "bj" + new, *switch)


def membership(manifest, open_file):
    members, aliases, page_numbers, snapshots = {}, {}, set(), set()
    pages = total = None
    for ref in manifest["rosters"]:
        body = open_file(ref["path"], ref["digest"])
        if ref["url"] == MAPPING:
            soup = BeautifulSoup(body, "html.parser")
            for row in soup.select("tr"):
                cells = [item.get_text(strip=True) for item in row.select("td")]
                if len(cells) != 5 or not re.fullmatch(r"920[0-9]{3}", cells[-1]):
                    continue
                _, _, first, old_code, new_code = cells
                published_listing = date(*map(int, first.split("/"))).isoformat()
                if new_code in aliases or not re.fullmatch(r"[48][0-9]{5}", old_code):
                    raise ValueError(f"Duplicate or invalid BSE code change {old_code}/{new_code}")
                aliases[new_code] = (old_code, published_listing)
        elif ref["provider"] == "BSE-list":
            for table in BeautifulSoup(body, "html.parser").select("table"):
                rows = table.select("tr")
                if not rows:
                    continue
                titles = [item.get_text(strip=True) for item in rows[0].select("th,td")]
                if "北交所上市日" not in titles or not {"北交所终止上市日", "退市日"}.intersection(titles):
                    continue
                for row in rows[1:]:
                    values = dict(zip(titles, [item.get_text(strip=True) for item in row.select("td")]))
                    code = values.get("股票代码", "")
                    if not re.fullmatch(r"[0-9]{6}", code):
                        continue
                    first = values["新三板精选层挂牌日"]
                    if first == "不適用":
                        first = values["北交所上市日"]
                    last = values.get("退市日") or values["北交所终止上市日"]
                    if code in members:
                        raise ValueError(f"Duplicate BSE retired code {code}")
                    members[code] = (date.fromisoformat(first[:10]).isoformat(),
                                     date.fromisoformat(last[:10]).isoformat())
        else:
            page, = jsonp(body)
            number = page["number"]
            expected = parse_qs(urlsplit(ref["url"]).query).get("page")
            if ([str(number)] != expected or number in page_numbers
                    or len(page["content"]) != page["numberOfElements"]
                    or pages not in (None, page["totalPages"])
                    or total not in (None, page["totalElements"])):
                raise ValueError(f"BSE listing page mismatch: {ref['url']}")
            pages, total = page["totalPages"], page["totalElements"]
            page_numbers.add(number)
            for row in page["content"]:
                code = row["xxzqdm"]
                if code in members or row["xxfcbj"] != "2" or not re.fullmatch(r"[0-9]{6}", code):
                    raise ValueError(f"Duplicate or invalid BSE listed code {code}")
                members[code] = (date.fromisoformat(row["fxssrq"]).isoformat(), None)
                snapshots.add(date.fromisoformat(row["xxjsrq"]).isoformat())
    if (pages is None or page_numbers != set(range(pages)) or len(snapshots) != 1
            or sum(last is None for _, last in members.values()) != total or not aliases):
        raise ValueError("Incomplete BSE listing or code map")
    for code, (_, first) in aliases.items():
        if code not in members or members[code][0] != first:
            raise ValueError(f"BSE listing dates disagree across originals: {code}")
    if len(set(old for old, _ in aliases.values())) != len(aliases):
        raise ValueError("BSE code map reuses old codes")
    return members, aliases, snapshots.pop()


def daily_returns(code, captures, open_file):
    returns = {}
    for _, path, digest in captures:
        payload = json.loads(open_file(path, digest), parse_float=Decimal)
        if isinstance(payload, list):
            row, = payload
            if row.get("status") != 0 or row.get("code") != "cn_" + code:
                raise ValueError(f"BSE Sohu quote identity problem: {code}")
            for day, _, close, change, percent, *_ in row["hq"]:
                movement, rate = Decimal(change), Decimal(percent.removesuffix("%"))
                if (movement > 0, movement < 0) != (rate > 0, rate < 0):
                    raise ValueError(f"BSE Sohu quote has inconsistent return: {day} {code}")
                returns.setdefault(day, (Decimal(close), rate))
            continue
        result = payload["result"]
        if result is None and payload.get("code") == 9201:
            continue
        if not payload.get("success") or result["pages"] != 1 or result["count"] != len(result["data"]):
            raise ValueError(f"Incomplete BSE valuation archive: {code}")
        for row in result["data"]:
            day = row["TRADE_DATE"][:10]
            if row["SECUCODE"] != code + ".BJ" or row["TRADE_MARKET"] != "069001017" or day in returns:
                raise ValueError(f"BSE valuation identity problem: {day} {code}")
            if row["CHANGE_RATE"] is not None:
                returns[day] = (Decimal(row["CLOSE_PRICE"]), Decimal(row["CHANGE_RATE"]))
    return returns


def daily_bars(code, refs, captures, first, last, days, open_file):
    _, path, digest = refs
    data = json.loads(open_file(path, digest))["data"]
    if data is None:
        return {}
    if data["code"] != code:
        raise ValueError(f"BSE bar alias is incorrect: {code}")
    returns = daily_returns(code, captures, open_file)
    bars = {}
    for line in data["klines"]:
        day, _, raw_close, _, _, volume, raw_amount, *tail = line.split(",")
        if day not in days or day < first or (last and day >= last):
            continue
        if day in bars:
            raise ValueError(f"Duplicate BSE market session: {day} {code}")
        close, amount = Decimal(raw_close), Decimal(raw_amount)
        if int(volume) <= 0 or close <= 0 or amount <= 0:
            raise ValueError(f"BSE archived bar has invalid turnover: {day} {code}")
        checked, change = returns.get(day, (None, None))
        if checked != close:
            raise ValueError(f"BSE closing price unverified: {day} {code}")
        prior = close - Decimal(tail[2])
        bars[day] = (float(change) if day != first else None, from_cny(close), from_cny(amount),
                     from_cny(prior) if prior > 0 else None)
    return bars


def collect(manifest, days, open_file):
    members, aliases, stamp = membership(manifest, open_file)
    if days and max(days) > stamp:
        raise ValueError("BSE archive ends before requested market dates")
    bars = {}
    for code, (first, last) in members.items():
        if first > max(days):
            continue
        refs = manifest["bars"].get(code)
        if refs is None:
            raise ValueError(f"BSE individual quote file not indexed: {code}")
        bars[code] = daily_bars(code, refs, manifest["comparable_returns"][code],
                                first, last, days, open_file)
    return members, aliases, bars


def checked_day(day, listed, turnover, report, members, bars):
    payload = jsonp(report)
    book = {entry["xxzrlx"]: entry for entry in payload if entry["rq"] == day.replace("-", "")}
    if "2" not in book:
        raise ValueError(f"No dated BSE total for {day}")
    official = book["2"]
    traded = official.get("hqcjzs") if official.get("hqcjzs") is not None else book["B"]["hqcjzs"]
    available = {code: (values[day][2], direction(values[day][0]))
                 for code, values in bars.items() if day in values}
    counts, _ = reconcile(day, listed, turnover, payload, members, available)
    return traded, Counter(counts)


def direction(value):
    if value is None:
        return "unclassified_count"
    return "up_count" if value > 0 else "down_count" if value < 0 else "flat_count"


def rows(day, members, aliases, bars, verified):
    for code, (first, last) in members.items():
        if first > day or (last and last <= day):
            continue
        dated_code = code
        if code in aliases:
            old, _ = aliases[code]
            _, _, effective, _ = code_change(old, code)
            if day < effective:
                dated_code = old
        bar = bars[code].get(day)
        if bar is not None:
            change, close, amount, prior = bar
            traded = 1
        else:
            change = close = amount = prior = None
            traded = 0 if verified else None
        yield (day, "bj" + dated_code, "BSE_TOTAL", None, change, traded, close, amount,
               prior, None, max(first, BSE_START), None, "bj" + code, None)

"""Extract dated public 打板客 close tables and verify their published totals."""
from __future__ import annotations

from decimal import Decimal
import re
from typing import Any

from bs4 import BeautifulSoup, Tag

SHORTLINE_SCOPE = "打板客沪深京短线池，排除 ST；晋级分母排除停牌"
DOWN_SCOPE = "打板客市场涨跌分布，沪深京 A 股，含 ST"


def required(node: Tag, selector: str) -> Tag:
    match = node.select_one(selector)
    if match is None:
        raise ValueError(f"Missing public page section {selector}")
    return match


def integers(text: str, pattern: str) -> tuple[int, ...]:
    match = re.fullmatch(pattern, text)
    if not match:
        raise ValueError(f"Unexpected count declaration: {text}")
    return tuple(int(value) for value in match.groups())


def fraction(root: Tag, selector: str) -> tuple[int, int]:
    accepted, total = integers(required(root, selector).get_text(strip=True), r"(\d+)/(\d+)只")
    if accepted > total:
        raise ValueError(f"Accepted exceeds population: {selector}")
    return accepted, total


def parse_close(body: bytes, day: str) -> dict[str, Any]:
    page = BeautifulSoup(body, "html.parser", from_encoding="utf-8")
    title = required(page, "h1#page-title").get_text(" ", strip=True)
    if title != f"{day} 连板梯队":
        raise ValueError(f"Page identity differs from requested date: {title}")
    overview = required(page, ".home-market-overview header")
    if not re.search(rf"(?<!\d){day}\s+收盘(?!\S)", overview.get_text(" ", strip=True)):
        raise ValueError("Missing dated close marker")
    ecology = required(page, ".home-limit-up-ecosystem")
    if required(ecology, "header span").get_text(" ", strip=True) != f"{day} · 短线池不含 ST":
        raise ValueError("Dated non-ST shortline scope is absent")
    up, touched = fraction(ecology, ".is-sealed strong")
    first_up, first_touched = fraction(ecology, ".is-first-board strong")
    promoted, denominator = fraction(ecology, ".is-promotion strong")
    one_up, one_base = fraction(ecology, ".is-one-to-two strong")
    higher_up, higher_base = fraction(ecology, ".is-higher strong")
    highest, = integers(required(ecology, ".is-height strong").get_text(strip=True), r"(\d+)板")
    market = required(page, "section.home-market-distribution")
    marker = required(market, ".home-market-meta").get_text(" ", strip=True)
    if day not in marker or "沪深京 A 股 · 含 ST" not in marker or "收盘数据" not in marker:
        raise ValueError("Dated all-market close scope is absent")
    down_row = next((node.parent for node in market.select(".short-pool-bar-label")
                     if node.get_text(strip=True) == "跌停"), None)
    if not isinstance(down_row, Tag):
        raise ValueError("Closing all-market limit-down subtotal is missing")
    down, = integers(down_row.get_text("", strip=True).replace(",", ""), r"跌停(\d+)")
    members: list[dict[str, Any]] = []
    seen: set[str] = set()
    for tier in page.select("section.ladder-view-tier"):
        label = required(tier, "h3").get_text(strip=True)
        if label == "首板":
            board = 1
        else:
            yesterday, board = integers(label, r"(\d+)进(\d+)")
            if yesterday != board - 1:
                raise ValueError(f"Nonconsecutive board pair: {label}")
        accepted, base = integers(required(tier, "header p").get_text(" ", strip=True),
                                  r"(?:晋级|封住)\s*(\d+)\s*/\s*(\d+)\s*只")
        candidates = tier.select(".stock-line[data-symbol]")
        matching_success, matching_base = 0, 0
        for node in candidates:
            code = node.get("data-symbol")
            classes = node.get("class", [])
            status = next((str(flag).removeprefix("status-") for flag in classes
                           if str(flag).startswith("status-")), "")
            if (not isinstance(code, str) or not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", code)
                    or code in seen or status not in {"success", "failed", "opened", "suspended"}):
                raise ValueError(f"Invalid or duplicated member: {code}, {status}")
            seen.add(code)
            matching_success += status == "success"
            matching_base += status != "suspended"
            change = node.select_one(".stock-change")
            raw = change.get_text("", strip=True) if change is not None else ""
            return_pct = str(Decimal(raw.removesuffix("%"))) if re.fullmatch(r"[+-]?\d+(?:\.\d+)?%", raw) else None
            members.append(dict(code=code, board=board, status=status, return_pct=return_pct))
        if (matching_success, matching_base) != (accepted, base):
            raise ValueError(f"Published tier totals and visible unique members differ: {label}")
    first = [row for row in members if row["board"] == 1]
    prior = [row for row in members if row["board"] > 1]
    cohort = [row for row in prior if row["status"] != "suspended"]
    successes = [row for row in members if row["status"] == "success"]
    first_success = [row for row in first if row["status"] == "success"]
    one_success = [row for row in cohort if row["board"] == 2 and row["status"] == "success"]
    # First-board rows are all stocks that touched the limit. Their historical
    # markup labels failed attempts differently from higher-board opened rows.
    open_failures = len(first) - len(first_success) + sum(row["status"] == "opened" for row in prior)
    counted = (
        len(successes), len(successes) + open_failures, len(first_success), len(first),
        len(successes) - len(first_success), len(cohort),
        len(one_success), sum(row["board"] == 2 for row in cohort),
        len(successes) - len(first_success) - len(one_success),
        sum(row["board"] > 2 for row in cohort),
        max((row["board"] for row in successes), default=0),
    )
    reported = (up, touched, first_up, first_touched, promoted, denominator,
                one_up, one_base, higher_up, higher_base, highest)
    if counted != reported:
        raise ValueError(f"Close summary counters disagree with the daily evidence: {counted} vs {reported}")
    returns = [Decimal(row["return_pct"]) for row in cohort if row["return_pct"] is not None]
    return dict(day=day, limit_up_non_st=up, touched_non_st=touched, broken_non_st=open_failures,
                broken_rate_non_st=open_failures / touched if touched else None,
                limit_down_all_with_st=down, highest_board=highest, promotion_base=denominator,
                promotion_promoted=promoted, promotion_rate=promoted / denominator if denominator else None,
                promotion_first_base=one_base, promotion_first_promoted=one_up,
                promotion_first_rate=one_up / one_base if one_base else None,
                yesterday_members=len(prior), yesterday_returns=len(returns),
                shortline_scope=SHORTLINE_SCOPE, down_scope=DOWN_SCOPE, members=members)

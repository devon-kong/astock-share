"""Lightweight on-demand single-stock / small-batch Sina money-flow fetcher with bounded LRU/TTL cache.

Used when market.sqlite runs in compact mode (stock_money_flow_daily pruned beyond the hot 5-day window)
and a user drills into a historical symbol or small list of symbols. Never writes to market.sqlite.
"""
from __future__ import annotations

import argparse
from collections import OrderedDict
from datetime import date
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from typing import Any, Callable
import urllib.parse
import urllib.request


SINA_FLOW_URL = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssl_qsfx_lscjfb"
SYMBOL_RE = re.compile(r"^(sh|sz|bj)\d{6}$")
UNQUOTED_KEY_RE = re.compile(r'([{\[,]\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*:)')
DEFAULT_TTL_SECONDS = 3600
DEFAULT_MAX_ENTRIES = 256


def _as_float(v: Any) -> float | None:
    if v is None or v == "" or isinstance(v, bool):
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def _parse_sina_json(raw: bytes) -> list[dict[str, Any]]:
    text = raw.decode("gb18030", errors="replace").strip()
    if not text or text == "null":
        return []
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        fixed = UNQUOTED_KEY_RE.sub(r'\1"\2"\3', text)
        parsed = json.loads(fixed)
    if not isinstance(parsed, list):
        return []
    return [r for r in parsed if isinstance(r, dict)]


def _default_http_get(url: str) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; VibeAStock/2.0)",
            "Referer": "https://vip.stock.finance.sina.com.cn/moneyflow/",
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.read()


class BoundedFlowCache:
    """Bounded in-memory + optional disk LRU/TTL cache for on-demand stock flow queries."""

    def __init__(
        self,
        cache_dir: Path | None = None,
        *,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> None:
        self.cache_dir = cache_dir
        self.max_entries = max(1, int(max_entries))
        self.ttl_seconds = max(1, int(ttl_seconds))
        self._mem: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()

    def _disk_path(self, key: str) -> Path | None:
        if self.cache_dir is None:
            return None
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
        return self.cache_dir / f"{digest}.json"

    def get(self, key: str, *, now: float | None = None) -> dict[str, Any] | None:
        ts = time.time() if now is None else now
        hit = self._mem.get(key)
        if hit is not None:
            expires_at, payload = hit
            if ts < expires_at:
                self._mem.move_to_end(key)
                return payload
            self._mem.pop(key, None)

        path = self._disk_path(key)
        if path is not None and path.is_file():
            try:
                wrapper = json.loads(path.read_text(encoding="utf-8"))
                if float(wrapper.get("expires_at", 0)) > ts and isinstance(wrapper.get("payload"), dict):
                    payload = wrapper["payload"]
                    self._put_mem(key, float(wrapper["expires_at"]), payload)
                    return payload
                path.unlink(missing_ok=True)
            except (OSError, ValueError, TypeError):
                pass
        return None

    def _put_mem(self, key: str, expires_at: float, payload: dict[str, Any]) -> None:
        self._mem[key] = (expires_at, payload)
        self._mem.move_to_end(key)
        while len(self._mem) > self.max_entries:
            self._mem.popitem(last=False)

    def put(self, key: str, payload: dict[str, Any], *, now: float | None = None) -> None:
        ts = time.time() if now is None else now
        expires_at = ts + self.ttl_seconds
        self._put_mem(key, expires_at, payload)
        path = self._disk_path(key)
        if path is not None:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps({"expires_at": expires_at, "payload": payload}, ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(tmp, path)
            # Prune oldest disk files if over max_entries
            files = sorted(self.cache_dir.glob("*.json"), key=lambda p: p.stat().st_mtime)
            while len(files) > self.max_entries:
                oldest = files.pop(0)
                oldest.unlink(missing_ok=True)


def normalize_symbol(symbol: str) -> str:
    s = symbol.strip().lower()
    if not SYMBOL_RE.match(s):
        raise ValueError(f"无效股票代码（需 sh/sz/bj + 6 位数字）: {symbol}")
    return s


def _estimate_num(start: str, end: str) -> int:
    span = (date.fromisoformat(end) - date.fromisoformat(start)).days
    if span < 0:
        raise ValueError(f"start 不能晚于 end: {start} > {end}")
    # Also consider distance from today so historical queries fetch enough history
    dist = max(0, (date.today() - date.fromisoformat(start)).days)
    trading_est = int(max(span, dist) * 0.72) + 30
    return max(30, min(trading_est, 3000))


def fetch_stock_flow_ondemand(
    symbol: str,
    start: str,
    end: str,
    *,
    num: int | None = None,
    cache: BoundedFlowCache | None = None,
    http_get: Callable[[str], bytes] | None = None,
) -> dict[str, Any]:
    """Fetch daily money flow for a single stock in [start, end] on demand."""
    sym = normalize_symbol(symbol)
    start_d = date.fromisoformat(start).isoformat()
    end_d = date.fromisoformat(end).isoformat()
    if start_d > end_d:
        raise ValueError(f"start 不能晚于 end: {start_d} > {end_d}")

    cache_key = f"{sym}:{start_d}:{end_d}"
    if cache is not None:
        cached = cache.get(cache_key)
        if cached is not None:
            return {**cached, "cached": True}

    page_num = int(num) if num is not None else _estimate_num(start_d, end_d)
    qs = urllib.parse.urlencode({
        "page": 1,
        "num": max(1, min(page_num, 3000)),
        "sort": "opendate",
        "asc": 0,
        "daima": sym,
    })
    url = f"{SINA_FLOW_URL}?{qs}"
    getter = http_get or _default_http_get
    raw = getter(url)
    digest = hashlib.sha256(raw).hexdigest()
    records = _parse_sina_json(raw)

    rows: list[dict[str, Any]] = []
    for rec in records:
        day = str(rec.get("opendate") or "").strip()[:10]
        if not day or not (start_d <= day <= end_d):
            continue
        r0 = _as_float(rec.get("r0"))
        r1 = _as_float(rec.get("r1"))
        r2 = _as_float(rec.get("r2"))
        r3 = _as_float(rec.get("r3"))
        r0_net = _as_float(rec.get("r0_net"))
        r1_net = _as_float(rec.get("r1_net"))
        r2_net = _as_float(rec.get("r2_net"))
        r3_net = _as_float(rec.get("r3_net"))
        net_amt = _as_float(rec.get("netamount"))
        if net_amt is None and all(v is not None for v in (r0_net, r1_net, r2_net, r3_net)):
            net_amt = r0_net + r1_net + r2_net + r3_net  # type: ignore[operator]
        large_net = (r0_net + r1_net) if (r0_net is not None and r1_net is not None) else None
        total_amt = (r0 + r1 + r2 + r3) if all(v is not None for v in (r0, r1, r2, r3)) else None
        rows.append({
            "trade_date": day,
            "symbol": sym,
            "close": _as_float(rec.get("trade")),
            "change_ratio": _as_float(rec.get("changeratio")),
            "net_amount": net_amt,
            "large_net": large_net,
            "super_net": r0_net,
            "big_net": r1_net,
            "small_net": r2_net,
            "retail_net": r3_net,
            "total_amount": total_amt,
        })
    rows.sort(key=lambda r: r["trade_date"])

    result = {
        "symbol": sym,
        "start": start_d,
        "end": end_d,
        "source": "sina_moneyflow_ondemand",
        "source_url": url,
        "sha256": digest,
        "rows": rows,
        "cached": False,
    }
    if cache is not None:
        cache.put(cache_key, result)
    return result


def fetch_batch_ondemand(
    symbols: list[str],
    start: str,
    end: str,
    *,
    max_symbols: int = 30,
    cache: BoundedFlowCache | None = None,
    http_get: Callable[[str], bytes] | None = None,
) -> dict[str, Any]:
    """Fetch on-demand flow for a small list of symbols (capped at `max_symbols`)."""
    cleaned = [normalize_symbol(s) for s in symbols[:max_symbols]]
    items: list[dict[str, Any]] = []
    errors: dict[str, str] = {}
    for sym in cleaned:
        try:
            items.append(fetch_stock_flow_ondemand(sym, start, end, cache=cache, http_get=http_get))
        except Exception as exc:
            errors[sym] = str(exc) or type(exc).__name__
    return {"symbols": cleaned, "items": items, "errors": errors}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", action="append", required=True, help="股票代码（可多次传入，如 sh600519）")
    parser.add_argument("--start", required=True, help="开始日期 YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="结束日期 YYYY-MM-DD")
    parser.add_argument("--cache-dir", type=Path, help="可选临时缓存目录")
    args = parser.parse_args(argv)
    cache = BoundedFlowCache(args.cache_dir) if args.cache_dir else None
    try:
        if len(args.symbol) == 1:
            out = fetch_stock_flow_ondemand(args.symbol[0], args.start, args.end, cache=cache)
        else:
            out = fetch_batch_ondemand(args.symbol, args.start, args.end, cache=cache)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

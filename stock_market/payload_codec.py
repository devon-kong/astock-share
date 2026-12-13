"""Shared transparent zlib payload codec for SQLite TEXT/BLOB columns."""
from __future__ import annotations

import json
from typing import Any
import zlib


ZLIB_MAGIC: bytes = b"ZLIB\x01"

MARKET_SCOPE_TO_ID: dict[str, int] = {
    "ALL_A": 0,
    "SSE": 1,
    "SSE_A": 1,
    "SZSE": 2,
    "SZSE_A": 2,
    "BSE": 3,
    "BSE_TOTAL": 3,
}

MARKET_ID_TO_SCOPE: dict[int, str] = {
    0: "ALL_A",
    1: "SSE_A",
    2: "SZSE_A",
    3: "BSE_TOTAL",
}


def encode_payload(value: Any, *, threshold: int = 256, level: int = 6) -> str | bytes:
    """Serialize `value` to JSON (if not already `str`) and zlib-compress when smaller.

    Returns `ZLIB_MAGIC + zlib.compress(...)` (stored as SQLite BLOB) if the UTF-8
    payload is at least `threshold` bytes and compression shrinks it; otherwise
    returns the plain `str` (stored as SQLite TEXT).
    """
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    raw = text.encode("utf-8")
    if len(raw) >= threshold:
        comp = zlib.compress(raw, level)
        if len(ZLIB_MAGIC) + len(comp) < len(raw):
            return ZLIB_MAGIC + comp
    return text


def decode_payload_text(raw: Any) -> str | None:
    """Transparently decode a SQLite TEXT or `ZLIB\\x01`-prefixed BLOB payload to `str`."""
    if raw is None:
        return None
    if isinstance(raw, (bytes, bytearray, memoryview)):
        b = bytes(raw)
        if b.startswith(ZLIB_MAGIC):
            return zlib.decompress(b[len(ZLIB_MAGIC):]).decode("utf-8")
        return b.decode("utf-8")
    return str(raw)


def decode_payload_json(raw: Any) -> Any:
    """Transparently decode and JSON-parse a SQLite TEXT or compressed BLOB payload."""
    text = decode_payload_text(raw)
    if not text:
        return None
    return json.loads(text)


def _pack_flow_entry(entry: dict[str, Any]) -> list[Any]:
    ret = entry.get("return_pct")
    return [
        entry.get("symbol"),
        entry.get("large_net"),
        round(float(ret), 4) if ret is not None else None,
        entry.get("amount"),
    ]


def _unpack_flow_entry(item: Any) -> dict[str, Any]:
    if isinstance(item, (list, tuple)) and len(item) >= 4:
        return {
            "symbol": str(item[0]) if item[0] is not None else "",
            "large_net": item[1],
            "return_pct": item[2],
            "amount": item[3],
        }
    if isinstance(item, dict):
        return {
            "symbol": str(item.get("symbol", "")),
            "large_net": item.get("large_net"),
            "return_pct": item.get("return_pct"),
            "amount": item.get("amount"),
        }
    return {"symbol": "", "large_net": None, "return_pct": None, "amount": None}


def encode_top_flows(
    top_buy: list[dict[str, Any]] | None,
    top_sell: list[dict[str, Any]] | None,
) -> bytes | None:
    """Encode industry top_buy / top_sell lists into a compact ZLIB-prefixed BLOB."""
    buy_list = list(top_buy) if top_buy else []
    sell_list = list(top_sell) if top_sell else []
    if not buy_list and not sell_list:
        return None
    packed = [
        [_pack_flow_entry(e) for e in buy_list],
        [_pack_flow_entry(e) for e in sell_list],
    ]
    raw = json.dumps(packed, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return ZLIB_MAGIC + zlib.compress(raw, 6)


def decode_top_flows(raw: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Decode a `top_flows_blob` back into `(top_buy, top_sell)` entry dicts."""
    if raw is None:
        return ([], [])
    parsed = decode_payload_json(raw)
    if not isinstance(parsed, list) or len(parsed) < 2:
        return ([], [])
    raw_buy, raw_sell = parsed[0], parsed[1]
    buy = [_unpack_flow_entry(x) for x in raw_buy] if isinstance(raw_buy, list) else []
    sell = [_unpack_flow_entry(x) for x in raw_sell] if isinstance(raw_sell, list) else []
    return (buy, sell)

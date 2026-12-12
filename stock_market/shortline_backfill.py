"""短线按日回补的内容比较:核心读数 + 龙虎榜/原件指针的补齐判定。

只按 CORE(涨停/连板/晋级等)比较会漏掉一种真实情况:同一天第一次只压出了
核心事实,后来才补到龙虎榜原件。核心值完全相同,但 ``dragon_rows`` /
``dragon_detail_pointer`` / ``sources[].raw_refs`` 是新信息,必须允许更新。
反过来,同一份完整快照重跑(只有 fetched_at 变化)不应写库。
"""
from __future__ import annotations

from typing import Any

CORE = (
    "limit_up", "limit_down", "broken", "broken_rate", "highest_board", "boards",
    "promotion_base", "promotion_promoted", "promotion_rate", "money_effect_sample",
    "money_effect_avg_ret", "money_effect_median_ret", "deep_loss5", "seal_rate",
)

# 一次晚到的补齐:新值非空且与旧值不同才算更新;新值为空绝不擦掉旧值。
PROVENANCE = (
    "dragon_rows", "dragon_stocks", "dragon_detail_available", "dragon_detail_pointer",
)


def source_refs(facts: dict[str, Any] | None) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for item in (facts or {}).get("sources") or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or item.get("endpoint") or "")
        refs = {str(x) for x in item.get("raw_refs") or [] if x}
        out.setdefault(kind, set()).update(refs)
    return out


def needs_update(old: dict[str, Any] | None, new: dict[str, Any]) -> bool:
    """True = 有核心修订,或新快照补到了龙虎榜/原件指针/来源引用。"""
    if not old:
        return True
    if any(old.get(k) != new.get(k) for k in CORE):
        return True
    for key in PROVENANCE:
        nv, ov = new.get(key), old.get(key)
        if nv is None:
            continue
        if key == "dragon_detail_available":
            # 缺龙虎榜时 build 会写 False;False 不是“新信息”,不能擦掉旧的 True。
            if bool(nv) and not bool(ov):
                return True
            continue
        if nv != ov:
            return True
    old_refs, new_refs = source_refs(old), source_refs(new)
    for kind, refs in new_refs.items():
        if refs - old_refs.get(kind, set()):
            return True
    return False
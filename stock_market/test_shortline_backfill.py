import unittest

from stock_market.shortline_backfill import needs_update


def facts(**overrides):
    base = {
        "date": "2026-11-27",
        "limit_up": 417, "limit_down": 0, "broken": 42, "broken_rate": 0.092,
        "highest_board": 6, "boards": {"1": 388, "2": 22, "3": 3, "4": 3, "6": 1},
        "promotion_base": 51, "promotion_promoted": 22, "promotion_rate": 0.431,
        "money_effect_sample": 65, "money_effect_avg_ret": 5.796308,
        "money_effect_median_ret": 6.27, "deep_loss5": 2, "seal_rate": 0.908,
        "dragon_rows": None, "dragon_stocks": None, "dragon_detail_available": False,
        "dragon_detail_pointer": None,
        "sources": [{"kind": "daily", "endpoint": "cn_shortline_daily", "raw_refs": ["raw/daily-1"]}],
    }
    base.update(overrides)
    return base


class ShortlineBackfillTest(unittest.TestCase):
    def test_later_dragon_completion_updates_even_with_same_core(self):
        old = facts()
        new = facts(dragon_rows=86, dragon_stocks=74, dragon_detail_available=True,
                    dragon_detail_pointer="raw/eastmoney-dragon-1",
                    sources=[
                        {"kind": "daily", "endpoint": "cn_shortline_daily", "raw_refs": ["raw/daily-1"]},
                        {"kind": "dragon", "endpoint": "em_daily_dragon_tiger", "raw_refs": ["raw/eastmoney-dragon-1"]},
                    ])
        self.assertTrue(needs_update(old, new))
        self.assertFalse(needs_update(new, new))

    def test_true_core_revision_updates(self):
        self.assertTrue(needs_update(facts(), facts(limit_up=416)))
        self.assertTrue(needs_update(facts(), facts(highest_board=5)))

    def test_new_missing_provenance_does_not_erase_old(self):
        complete = facts(dragon_rows=86, dragon_stocks=74, dragon_detail_available=True,
                         dragon_detail_pointer="raw/dragon-1",
                         sources=[
                             {"kind": "daily", "raw_refs": ["raw/daily-1"]},
                             {"kind": "dragon", "raw_refs": ["raw/dragon-1"]},
                         ])
        self.assertFalse(needs_update(complete, facts()))
        self.assertFalse(needs_update(complete, facts(dragon_rows=None, dragon_detail_pointer=None)))

    def test_pointer_or_source_ref_change_updates(self):
        complete = facts(dragon_rows=86, dragon_stocks=74, dragon_detail_available=True,
                         dragon_detail_pointer="raw/dragon-1",
                         sources=[{"kind": "dragon", "raw_refs": ["raw/dragon-1"]}])
        self.assertTrue(needs_update(complete, facts(
            dragon_rows=86, dragon_stocks=74, dragon_detail_available=True,
            dragon_detail_pointer="raw/dragon-2",
            sources=[{"kind": "dragon", "raw_refs": ["raw/dragon-2"]}])))
        self.assertTrue(needs_update(complete, facts(
            dragon_rows=86, dragon_stocks=74, dragon_detail_available=True,
            dragon_detail_pointer="raw/dragon-1",
            sources=[{"kind": "dragon", "raw_refs": ["raw/dragon-1", "raw/dragon-1-new"]}])))

    def test_metadata_only_timestamp_change_does_not_update(self):
        old = facts(dragon_rows=86, dragon_stocks=74, dragon_detail_available=True,
                    dragon_detail_pointer="raw/dragon-1",
                    sources=[{"kind": "dragon", "raw_refs": ["raw/dragon-1"]}])
        new = dict(old)
        new["fetched_at"] = "2026-12-11T09:00:00+08:00"
        self.assertFalse(needs_update(old, new))


if __name__ == "__main__":
    unittest.main()
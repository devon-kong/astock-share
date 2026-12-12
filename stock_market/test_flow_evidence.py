from decimal import Decimal
from unittest import TestCase

from stock_market.flow_evidence import _validated_hs


class FlowPriceEvidenceTest(TestCase):
    def setUp(self):
        self.day = "2025-01-02"
        self.pit = [
            ("SSE", "600070", "2000-01-02", "2026-08-01", 10.04, 10, 10, 100.4, 1, .4),
            ("SZSE", "300114", "2010-08-27", "2025-02-17", 18, 20, 20, 360, 1, -10),
            ("SZSE", "000002", "1991-01-01", None, 6, 6, None, None, 0, None),
            ("SSE", "600001", self.day, None, 10, None, 10, 100, 1, None),
        ]
        self.east = {
            "302132.SZ": {"CLOSE_PRICE": 18, "CHANGE_RATE": -10},
            "000002.SZ": {"CLOSE_PRICE": 6, "CHANGE_RATE": 0},
            "600001.SH": {"CLOSE_PRICE": 10, "CHANGE_RATE": 38},
        }
        self.official = {
            "SSE_A": {"listed_count": {"value": 2}, "suspended_count": {"value": 0}},
            "SZSE_A": {"listed_count": {"value": 2}, "suspended_count": {"value": 1}},
        }

    def test_missing_delisted_stock_and_halt_and_code_change(self):
        expected, quotes, proof = _validated_hs(self.day, self.east, self.pit, self.official)
        self.assertEqual(expected["sh600070"], (True, Decimal("0.4")))
        self.assertEqual(expected["sz000002"], (False, None))
        self.assertEqual(expected["sh600001"], (True, None))
        self.assertIn("300114.SZ", quotes)
        self.assertNotIn("302132.SZ", quotes)
        self.assertEqual(list(proof), ["600070.SH"])

    def test_same_day_source_conflict_and_short_roster_are_rejected(self):
        self.east["302132.SZ"]["CHANGE_RATE"] = -9
        with self.assertRaisesRegex(ValueError, "与东财同日涨跌幅不符"):
            _validated_hs(self.day, self.east, self.pit, self.official)
        self.east["302132.SZ"]["CHANGE_RATE"] = -10
        with self.assertRaisesRegex(ValueError, "挂牌家数"):
            _validated_hs(self.day, self.east, self.pit[1:], self.official)
        with self.assertRaisesRegex(ValueError, "唯一键"):
            _validated_hs(self.day, self.east, self.pit + [self.pit[0]], self.official)

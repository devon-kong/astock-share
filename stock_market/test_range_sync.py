import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from stock_market import range_sync as RS
from stock_market.free_public import ensure_free_pool_summary_schema
from stock_market.pipeline import connect_db


def _seed_calendar(db: sqlite3.Connection, days: list[str]) -> None:
    db.execute(
        "INSERT OR IGNORE INTO source_snapshot(snapshot_id,provider,source_url,fetched_at,raw_path,sha256) "
        "VALUES (1,'test','https://example.test','2026-01-01T00:00:00Z','data/raw/t','0')"
    )
    for d in days:
        for code in ("SSE", "SZSE", "BSE", "SH_NORTH", "SZ_NORTH", "SH_SOUTH", "SZ_SOUTH"):
            db.execute(
                "INSERT OR IGNORE INTO calendar_day(calendar_code,day,session,reason,snapshot_id) VALUES(?,?,'full',NULL,1)",
                (code, d),
            )
    db.commit()


def _fill_day_complete(db: sqlite3.Connection, d: str) -> None:
    ensure_free_pool_summary_schema(db)
    db.execute(
        "CREATE TABLE IF NOT EXISTS vra_review_close(trade_date TEXT, kind TEXT, payload TEXT, PRIMARY KEY(trade_date, kind))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS sina_flow_quality(trade_date TEXT, scope_id TEXT, traded_count INTEGER, "
        "price_differences INTEGER, tencent_compared INTEGER, tencent_differences INTEGER, same_day_sides INTEGER, "
        "side_amount_differences INTEGER, valuation_snapshot_id INTEGER, PRIMARY KEY(trade_date, scope_id))"
    )
    for idx, ex in (("000001.SH", "SSE"), ("399001.SZ", "SZSE"), ("399106.SZ", "SZSE"), ("899050.BJ", "BSE")):
        db.execute(
            "INSERT OR IGNORE INTO index_definition VALUES(?,?,?,'2015-01-01','2015-01-01','https://example.test')",
            (idx, idx, ex),
        )
        db.execute(
            "INSERT OR IGNORE INTO index_daily VALUES(?,?,100,101,99,100,100,'published',1)",
            (idx, d),
        )
    for sc, ex in (("SSE_A", "SSE"), ("SZSE_A", "SZSE"), ("BSE_TOTAL", "BSE")):
        db.execute(
            "INSERT OR IGNORE INTO market_scope VALUES(?,?,?,'a_shares','2015-01-01',NULL,'test')",
            (sc, ex, sc),
        )
        for met in ("turnover", "total_cap", "float_cap", "listed_count"):
            db.execute(
                "INSERT OR IGNORE INTO market_daily(scope_id,trade_date,metric,value,status,snapshot_id,method_note) "
                "VALUES(?,?,?,1000,'observed',1,NULL)",
                (sc, d, met),
            )
        db.execute(
            "INSERT OR IGNORE INTO market_daily(scope_id,trade_date,metric,value,status,snapshot_id,method_note) "
            "VALUES(?,?,'up_count',500,'observed',1,NULL)",
            (sc, d),
        )
    for ch, cur in (("SH_NORTH", "CNY"), ("SZ_NORTH", "CNY"), ("SH_SOUTH", "HKD"), ("SZ_SOUTH", "HKD")):
        db.execute(
            "INSERT OR IGNORE INTO connect_daily VALUES(?,?,'channel_total',?,50,50,100,'available',1)",
            (ch, d, cur),
        )
    for sc in ("SSE", "SZSE", "BSE"):
        db.execute(
            "INSERT OR IGNORE INTO margin_flow_daily(scope_id,trade_date,buy_minor,repay_minor,net_minor,snapshot_id) "
            "VALUES(?,?,100,50,50,1)",
            (sc, d),
        )
    db.execute(
        "INSERT OR REPLACE INTO vra_review_close VALUES(?, 'margin_balance', ?)",
        (d, json.dumps({"date": d, "kind": "margin_balance", "balance": 1000.0})),
    )
    db.execute(
        "INSERT OR REPLACE INTO vra_review_close VALUES(?, 'index_valuation', ?)",
        (d, json.dumps({
            "date": d, "kind": "index_valuation",
            "pe_perf_ttm": 12.5, "dividend_yield_tri_1y_percent": 2.4, "treasury_10y_percent": 1.8,
        })),
    )
    db.execute(
        "INSERT OR IGNORE INTO free_pool_summary(trade_date,provider,limit_up,limit_down,broken,artifact_sha256) "
        "VALUES(?,'BaoStock',50,5,10,'sha')",
        (d,),
    )
    db.execute(
        "INSERT OR IGNORE INTO market_money_flow_daily(trade_date,dimension,scope_id,stock_count,traded_count,net_minor,"
        "super_net_minor,large_net_minor,small_net_minor,retail_net_minor,"
        "super_amount_minor,large_amount_minor,small_amount_minor,retail_amount_minor) "
        "VALUES(?,'market','ALL_A',100,100,10,5,5,0,0,100,100,100,100)",
        (d,),
    )
    db.execute(
        "INSERT OR IGNORE INTO sina_flow_quality(trade_date,scope_id,traded_count,price_differences,"
        "tencent_compared,tencent_differences,same_day_sides,side_amount_differences,valuation_snapshot_id) "
        "VALUES(?,'ALL_A',100,0,0,0,100,0,1)",
        (d,),
    )
    db.commit()


class RangeSyncTest(unittest.TestCase):
    def test_range_start_1_to_10_years_and_validation(self):
        for y in range(1, 11):
            s = RS.compute_range_start("2026-06-15", y)
            self.assertGreaterEqual(s, RS.MIN_START)
        self.assertEqual(RS.compute_range_start("2026-06-15", 1), "2025-06-15")
        self.assertEqual(RS.compute_range_start("2026-06-15", 10), "2016-06-15")
        # Clamp to MIN_START
        self.assertEqual(RS.compute_range_start("2020-01-10", 10), "2015-01-05")
        # Invalid years rejected
        for bad in (0, 11, -1, True, "3"):
            with self.assertRaises(ValueError):
                RS.validate_years(bad)  # type: ignore[arg-type]

    def test_zero_fetch_on_rerun_and_expand_only_fetches_earlier_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "market.sqlite"
            db = connect_db(db_path)
            db.executescript(Path(RS.__file__).with_name("supplemental.sql").read_text())
            # Seed days spanning 3 years: 2023 (earlier), 2024 (middle), 2025 (recent 1y)
            early_days = ["2023-07-03", "2023-07-04"]
            mid_days = ["2024-07-01", "2024-07-02"]
            recent_days = ["2025-07-01", "2025-07-02"]
            _seed_calendar(db, early_days + mid_days + recent_days)
            db.close()

            calls: list[tuple[str, list[str]]] = []

            def make_handler(name: str):
                def _h(conn, missing, start, end, storage, *rest):
                    calls.append((name, list(missing)))
                    for d in missing:
                        _fill_day_complete(conn, d)
                    return {"status": "ok", "missing": len(missing), "fetches": 1}
                return _h

            handlers = {
                "calendar": lambda conn, s, e: {"status": "skipped", "missing": 0, "fetches": 0},
                "index_daily": make_handler("index_daily"),
                "market_daily": make_handler("market_daily"),
                "breadth": make_handler("breadth"),
                "connect": make_handler("connect"),
                "margin_flow": make_handler("margin_flow"),
                "margin_balance": make_handler("margin_balance"),
                "index_valuation": make_handler("index_valuation"),
                "public_pools": make_handler("public_pools"),
                "money_flow": make_handler("money_flow"),
            }

            # Run 1: --years 1 (end=2025-07-02 -> start=2024-07-02)
            r1 = RS.run_range_sync(years=1, storage="compact", channel="all", db_path=db_path, end_day="2025-07-02", handlers=handlers)
            self.assertTrue(r1["ok"], r1["errors"])
            self.assertGreater(r1["total_fetches"], 0)
            # Every called handler only saw days >= 2024-07-02
            for _, miss in calls:
                self.assertTrue(all(d >= "2024-07-02" for d in miss))

            # Run 2: identical --years 1 -> MUST do 0 fetches across all families
            calls.clear()
            r2 = RS.run_range_sync(years=1, storage="compact", channel="all", db_path=db_path, end_day="2025-07-02", handlers=handlers)
            self.assertTrue(r2["ok"])
            self.assertEqual(r2["total_missing"], 0)
            self.assertEqual(r2["total_fetches"], 0)
            self.assertEqual(calls, [])

            # Run 3: expand --years 1 -> --years 3 -> ONLY fetches earlier missing dates (< 2024-07-02)
            calls.clear()
            r3 = RS.run_range_sync(years=3, storage="compact", channel="all", db_path=db_path, end_day="2025-07-02", handlers=handlers)
            self.assertTrue(r3["ok"])
            self.assertGreater(r3["total_fetches"], 0)
            for _, miss in calls:
                self.assertEqual(miss, ["2023-07-03", "2023-07-04", "2024-07-01"])

    def test_money_flow_skips_unpublishable_days_and_uses_num30_for_small_recent_increment(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "market.sqlite"
            db = connect_db(db_path)
            db.executescript(Path(RS.__file__).with_name("supplemental.sql").read_text())
            days = ["2025-06-30", "2025-07-01", "2025-07-02"]
            _seed_calendar(db, days)
            # Mark 2025-06-30 as already-verified unpublishable in free_flow_coverage(ready=0)
            db.execute("CREATE TABLE free_flow_coverage(trade_date TEXT, scope_id TEXT, ready INTEGER)")
            db.execute("INSERT INTO free_flow_coverage VALUES('2025-06-30','ALL_A',0)")
            # Mark 2025-07-01 as published
            _fill_day_complete(db, "2025-07-01")
            db.commit()

            missing = RS.compute_missing_sessions(db, "2025-06-30", "2025-07-02")
            # Only 2025-07-02 should be missing for money_flow!
            self.assertEqual(missing["money_flow"], ["2025-07-02"])
            db.close()

            seen_nums: list[int] = []

            def mf_handler(conn, miss, start, end, storage, sina_num):
                seen_nums.append(sina_num)
                return {"status": "ok", "missing": len(miss), "fetches": 1}

            res = RS.run_range_sync(
                years=1, storage="compact", channel="slow", db_path=db_path, end_day="2025-07-02",
                handlers={"money_flow": mf_handler},
            )
            self.assertTrue(res["ok"])
            self.assertEqual(seen_nums, [30])


if __name__ == "__main__":
    unittest.main()

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from stock_market import free_public
from stock_market.ondemand_stock_flow import BoundedFlowCache, fetch_stock_flow_ondemand
from stock_market.storage_compact import (
    build_sector_daily_stats,
    ensure_compact_tables,
    lookup_names_on_day,
    migrate_dated_names_to_spans,
    prune_cold_stock_flow,
)


def _create_flow_db() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE stock_money_flow_daily (
            trade_date TEXT NOT NULL,
            symbol TEXT NOT NULL,
            scope_id TEXT NOT NULL,
            board TEXT NOT NULL,
            industry TEXT,
            net_minor INTEGER,
            super_net_minor INTEGER,
            large_net_minor INTEGER,
            small_net_minor INTEGER,
            retail_net_minor INTEGER,
            super_amount_minor INTEGER,
            large_amount_minor INTEGER,
            small_amount_minor INTEGER,
            retail_amount_minor INTEGER,
            return_pct REAL,
            PRIMARY KEY (trade_date, symbol)
        );
        CREATE TABLE market_money_flow_daily (
            trade_date TEXT NOT NULL,
            scope_id TEXT NOT NULL,
            PRIMARY KEY (trade_date, scope_id)
        );
        CREATE TABLE sina_flow_quality (
            trade_date TEXT NOT NULL,
            scope_id TEXT NOT NULL,
            traded_count INTEGER,
            PRIMARY KEY (trade_date, scope_id)
        );
        CREATE TABLE vra_review_close (
            trade_date TEXT NOT NULL,
            kind TEXT NOT NULL,
            payload TEXT NOT NULL,
            PRIMARY KEY (trade_date, kind)
        );
    """)
    return db


class StorageCompactTest(unittest.TestCase):
    def test_security_name_span_exact_parity_vs_dated_jsons(self):
        with tempfile.TemporaryDirectory() as tmp:
            dated_dir = Path(tmp) / "dated-names"
            dated_dir.mkdir()
            daily_maps = {
                "2024-01-02": {"000001": "平安银行", "000002": "万科A", "000003": "旧名称"},
                "2024-01-03": {"000001": "平安银行", "000002": "万科A", "000003": "ST旧名称"},
                "2024-01-04": {"000001": "平安银行", "000002": "万科A"},  # 000003 delisted
                "2024-01-05": {"000001": "平安银行", "000002": "万科A", "000004": "新上市"},
            }
            for day, names in daily_maps.items():
                (dated_dir / f"{day}.json").write_text(json.dumps({
                    "day": day,
                    "source": {"provider": "SZSE-security-daily", "digest": "a" * 64},
                    "names": names,
                }, ensure_ascii=False), encoding="utf-8")

            db = sqlite3.connect(":memory:")
            res = migrate_dated_names_to_spans(db, dated_dir)
            self.assertEqual(res["days"], 4)
            # 000001: 1 span, 000002: 1 span, 000003: 2 spans, 000004: 1 span => 5 spans total
            self.assertEqual(res["spans"], 5)

            for day, expected_raw in daily_maps.items():
                expected = {f"sz{k}": v for k, v in expected_raw.items()}
                actual = lookup_names_on_day(db, day)
                self.assertEqual(actual, expected, f"mismatch on {day}")
            db.close()

    def test_sector_daily_stats_exact_parity_vs_stock_money_flow_daily(self):
        db = _create_flow_db()
        day = "2024-12-31"
        db.execute("INSERT INTO sina_flow_quality VALUES (?,'SSE_A',3),(?,'SZSE_A',2)", (day, day))
        # Insert 5 stocks across 2 scopes and 2 industries (plus 1 suspended stock with 0 amount)
        stocks = [
            (day, "sh600001", "SSE_A", "SSE_MAIN_A", "银行", 1000, 600, 300, 50, 50, 1000, 1000, 500, 500, 2.0),
            (day, "sh600002", "SSE_A", "SSE_MAIN_A", "银行", -500, -200, -100, -100, -100, 500, 500, 250, 250, -1.0),
            (day, "sh600003", "SSE_A", "SSE_MAIN_A", "银行", 0, 0, 0, 0, 0, 0, 0, 0, 0, None),  # suspended
            (day, "sz000001", "SZSE_A", "SZSE_MAIN_A", "银行", 400, 250, 150, 0, 0, 800, 200, 100, 100, 3.0),
            (day, "sz300001", "SZSE_A", "SZSE_GEM", "半导体", -800, -500, -200, -50, -50, 1000, 1000, 500, 500, -4.0),
        ]
        db.executemany("INSERT INTO stock_money_flow_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", stocks)
        db.commit()

        res = build_sector_daily_stats(db, [day])
        self.assertEqual(res["days"], 1)
        self.assertGreater(res["rows"], 0)

        # Verify ALL_A / industry / 银行
        row = db.execute(
            "SELECT stock_count, traded_count, net_minor, super_net_minor, large_net_minor, amount_minor, "
            "covered, positive, top3_minor, comparable, up_count, ew_return_pct, top_buy_json, top_sell_json "
            "FROM sector_daily_stats WHERE trade_date=? AND market_scope='ALL_A' AND dimension='industry' AND scope_id='银行'",
            (day,),
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row[:11], (4, 3, 900, 650, 350, 5700, 3, 2, 1300, 3, 2))
        self.assertAlmostEqual(row[11], (2.0 - 1.0 + 3.0) / 3.0, places=6)
        top_buy = json.loads(row[12])
        top_sell = json.loads(row[13])
        self.assertEqual([x["symbol"] for x in top_buy], ["sh600001", "sz000001"])
        self.assertEqual([x["symbol"] for x in top_sell], ["sh600002"])
        db.close()

    def test_prune_cold_stock_flow_safety_guard(self):
        db = _create_flow_db()
        ensure_compact_tables(db)
        days = ["2024-12-20", "2024-12-23", "2024-12-24", "2024-12-25", "2024-12-26", "2024-12-27", "2024-12-30"]
        for d in days:
            db.execute(
                "INSERT INTO stock_money_flow_daily VALUES (?,'sh600001','SSE_A','SSE_MAIN_A','银行',100,50,50,0,0,100,100,100,100,1.0)",
                (d,),
            )
        # Only 2024-12-20 has ALL prerequisites; 2024-12-23 is missing vra_review_close(history_flow_day)
        db.execute("INSERT INTO market_money_flow_daily VALUES ('2024-12-20','ALL_A'),('2024-12-23','ALL_A')")
        db.execute("INSERT INTO sina_flow_quality VALUES ('2024-12-20','ALL_A',1),('2024-12-23','ALL_A',1)")
        build_sector_daily_stats(db, ["2024-12-20", "2024-12-23"])
        db.execute("INSERT INTO vra_review_close VALUES ('2024-12-20','flow_day','{}'),('2024-12-20','history_flow_day','{}')")
        db.execute("INSERT INTO vra_review_close VALUES ('2024-12-23','flow_day','{}')")
        db.commit()

        res = prune_cold_stock_flow(db, keep_days=5)
        self.assertEqual(len(res["kept_days"]), 5)
        self.assertEqual(res["pruned_days"], ["2024-12-20"])
        self.assertIn("2024-12-23", res["skipped_days"])
        self.assertIn("vra_review_close(history_flow_day)", res["skipped_days"]["2024-12-23"])
        # Verify 2024-12-20 deleted, 2024-12-23 retained
        remaining = {r[0] for r in db.execute("SELECT DISTINCT trade_date FROM stock_money_flow_daily")}
        self.assertNotIn("2024-12-20", remaining)
        self.assertIn("2024-12-23", remaining)
        db.close()

    def test_free_pool_summary_backfill_extended_fields(self):
        mdb = sqlite3.connect(":memory:")
        # Create old-schema free_pool_summary without extended columns
        mdb.execute("""CREATE TABLE free_pool_summary(
            trade_date TEXT NOT NULL,provider TEXT NOT NULL,
            limit_up INTEGER NOT NULL,limit_down INTEGER NOT NULL,broken INTEGER NOT NULL,highest_board INTEGER,
            first_base INTEGER,first_promoted INTEGER,listed_match INTEGER,artifact_sha256 TEXT NOT NULL,
            PRIMARY KEY(trade_date,provider)) WITHOUT ROWID""")
        mdb.execute("INSERT INTO free_pool_summary VALUES('2024-12-31','BaoStock',45,6,12,5,40,8,1,'sha')")
        mdb.commit()

        pdb = sqlite3.connect(":memory:")
        pdb.executescript("""
            CREATE TABLE baostock_daily_pools(day TEXT PRIMARY KEY, limit_up INTEGER, yesterday_size INTEGER,
                returned_size INTEGER, mean_return_pct REAL, median_return_pct REAL, deep_loss5 INTEGER);
            CREATE TABLE baostock_boards(day TEXT, board INTEGER, members INTEGER);
            INSERT INTO baostock_daily_pools VALUES('2024-12-31', 45, 50, 48, 1.85, 1.20, 4);
            INSERT INTO baostock_boards VALUES('2024-12-31', 1, 35),('2024-12-31', 2, 7),('2024-12-31', 3, 3);
        """)
        pdb.commit()

        r1 = free_public.backfill_pool_summary_fields(mdb, pdb)
        self.assertEqual(r1["updated"], 1)
        row = mdb.execute(
            "SELECT multi_board_count, yesterday_size, returned_size, mean_return_pct, median_return_pct, deep_loss5 "
            "FROM free_pool_summary WHERE trade_date='2024-12-31' AND provider='BaoStock'"
        ).fetchone()
        self.assertEqual(row, (10, 50, 48, 1.85, 1.2, 4))
        # Idempotent second run -> 0 updates
        r2 = free_public.backfill_pool_summary_fields(mdb, pdb)
        self.assertEqual(r2["updated"], 0)
        mdb.close()
        pdb.close()

    def test_ondemand_stock_flow_mocked_http_and_cache(self):
        calls = 0

        def fake_get(url: str) -> bytes:
            nonlocal calls
            calls += 1
            return (
                b'[{opendate:"2024-12-30",trade:"1500.00",changeratio:"0.01",'
                b'r0:"10000",r1:"20000",r2:"5000",r3:"5000",'
                b'r0_net:"3000",r1_net:"2000",r2_net:"-1000",r3_net:"-500",netamount:"3500"},'
                b'{opendate:"2024-12-31",trade:"1520.00",changeratio:"0.0133",'
                b'r0:"12000",r1:"18000",r2:"6000",r3:"4000",'
                b'r0_net:"4000",r1_net:"1000",r2_net:"-500",r3_net:"-500",netamount:"4000"}]'
            )

        with tempfile.TemporaryDirectory() as tmp:
            cache = BoundedFlowCache(Path(tmp) / "cache", max_entries=4, ttl_seconds=60)
            r1 = fetch_stock_flow_ondemand("sh600519", "2024-12-31", "2024-12-31", cache=cache, http_get=fake_get)
            self.assertFalse(r1["cached"])
            self.assertEqual(calls, 1)
            self.assertEqual(len(r1["rows"]), 1)
            self.assertEqual(r1["rows"][0]["trade_date"], "2024-12-31")
            self.assertEqual(r1["rows"][0]["large_net"], 5000.0)
            self.assertEqual(r1["rows"][0]["total_amount"], 40000.0)

            # Second call hits cache -> 0 new HTTP requests
            r2 = fetch_stock_flow_ondemand("sh600519", "2024-12-31", "2024-12-31", cache=cache, http_get=fake_get)
            self.assertTrue(r2["cached"])
            self.assertEqual(calls, 1)


if __name__ == "__main__":
    unittest.main()

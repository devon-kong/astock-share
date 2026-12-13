import json
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

from stock_market import free_public
from stock_market.ondemand_stock_flow import BoundedFlowCache, fetch_stock_flow_ondemand
from stock_market.payload_codec import (
    ZLIB_MAGIC,
    decode_payload_json,
    decode_payload_text,
    decode_top_flows,
    encode_payload,
    encode_top_flows,
)
from stock_market.storage_compact import (
    _sector_stats_version,
    apply_retention_prune,
    build_sector_daily_stats,
    compress_storage_tier3,
    ensure_compact_tables,
    lookup_names_on_day,
    main as storage_compact_main,
    migrate_dated_names_to_spans,
    preview_retention_prune,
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

        # Verify ALL_A / industry / 银行 (v2 dictionary + top_flows_blob)
        self.assertEqual(_sector_stats_version(db), 2)
        row = db.execute(
            "SELECT s.stock_count, s.traded_count, s.net_minor, s.super_net_minor, s.large_net_minor, s.amount_minor, "
            "s.covered, s.positive, s.top3_minor, s.comparable, s.up_count, s.ew_return_pct, s.top_flows_blob "
            "FROM sector_daily_stats s JOIN sector_dict d ON d.sector_id = s.sector_id "
            "WHERE s.trade_date=? AND s.market_scope_id=0 AND d.dimension='industry' AND d.scope_id='银行'",
            (day,),
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row[:11], (4, 3, 900, 650, 350, 5700, 3, 2, 1300, 3, 2))
        self.assertAlmostEqual(row[11], (2.0 - 1.0 + 3.0) / 3.0, places=6)
        self.assertIsInstance(row[12], bytes)
        self.assertTrue(row[12].startswith(ZLIB_MAGIC))
        top_buy, top_sell = decode_top_flows(row[12])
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

    def test_retention_prune_validation_rejects_invalid_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "market.sqlite"
            sqlite3.connect(str(db_path)).close()
            for kwargs in (
                {},
                {"keep_years": 0},
                {"keep_years": 10},
                {"keep_years": True},
                {"keep_years": 3, "cold_stock_only": True},
                {"cold_stock_only": False},
            ):
                with self.assertRaises(ValueError):
                    preview_retention_prune(db_path, **kwargs)
                with self.assertRaises(ValueError):
                    apply_retention_prune(db_path, **kwargs)

    def test_retention_prune_keep_years_preserves_260_ma_buffer_cleans_orphans_and_shrinks(self):
        from datetime import date, timedelta
        import io
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "market.sqlite"
            db = sqlite3.connect(str(db_path))
            db.execute("PRAGMA foreign_keys = ON")
            db.executescript("""
                CREATE TABLE source_snapshot (
                    snapshot_id INTEGER PRIMARY KEY,
                    provider TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    fetched_at TEXT NOT NULL,
                    raw_path TEXT NOT NULL,
                    sha256 TEXT NOT NULL
                );
                CREATE TABLE calendar_day (
                    calendar_code TEXT NOT NULL,
                    day TEXT NOT NULL,
                    session TEXT NOT NULL,
                    reason TEXT,
                    snapshot_id INTEGER NOT NULL REFERENCES source_snapshot(snapshot_id),
                    PRIMARY KEY (calendar_code, day)
                );
                CREATE TABLE index_definition (
                    index_id TEXT PRIMARY KEY NOT NULL,
                    name TEXT NOT NULL
                );
                CREATE TABLE index_daily (
                    index_id TEXT NOT NULL REFERENCES index_definition(index_id),
                    trade_date TEXT NOT NULL,
                    close_points REAL NOT NULL,
                    snapshot_id INTEGER NOT NULL REFERENCES source_snapshot(snapshot_id),
                    PRIMARY KEY (index_id, trade_date)
                );
                CREATE TABLE benchmark_close_daily (
                    benchmark_code TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    close_points REAL NOT NULL,
                    snapshot_id INTEGER NOT NULL REFERENCES source_snapshot(snapshot_id),
                    PRIMARY KEY (benchmark_code, trade_date)
                );
                CREATE TABLE market_daily (
                    scope_id TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    metric TEXT NOT NULL,
                    value INTEGER,
                    snapshot_id INTEGER REFERENCES source_snapshot(snapshot_id),
                    PRIMARY KEY (scope_id, trade_date, metric)
                );
                CREATE TABLE stock_money_flow_daily (
                    trade_date TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    scope_id TEXT NOT NULL,
                    board TEXT NOT NULL,
                    industry TEXT NOT NULL,
                    snapshot_id INTEGER NOT NULL REFERENCES source_snapshot(snapshot_id),
                    net_minor INTEGER,
                    PRIMARY KEY (symbol, trade_date)
                );
            """)
            ensure_compact_tables(db)
            db.execute("INSERT INTO index_definition VALUES ('000001.SH', '上证综指')")
            # Snapshot 1: calendar_day (always kept)
            # Snapshot 2: old data before ma_buffer (should become orphan and be deleted)
            # Snapshot 3: buffer-only index data (kept because index_daily keeps 260-day buffer)
            # Snapshot 4: recent data (kept)
            for sid, label in ((1, "cal"), (2, "old"), (3, "buf"), (4, "recent")):
                db.execute(
                    "INSERT INTO source_snapshot VALUES (?,?,?,?,?,?)",
                    (sid, "TEST", f"https://example.test/{label}", "2026-01-01T00:00:00Z", f"raw/{label}", f"{sid:064d}"),
                )

            # Generate weekdays from 2021-01-04 to 2025-12-31 (~1300 trading days)
            d = date(2021, 1, 4)
            end = date(2025, 12, 31)
            days: list[str] = []
            while d <= end:
                if d.weekday() < 5:
                    days.append(d.isoformat())
                d += timedelta(days=1)

            cutoff_expected = "2023-12-31"
            before_cutoff = [x for x in days if x < cutoff_expected]
            ma_buffer_expected = before_cutoff[-260]

            with db:
                db.executemany(
                    "INSERT INTO calendar_day VALUES ('SSE', ?, 'full', NULL, 1)",
                    [(x,) for x in days],
                )
                db.execute(
                    "INSERT INTO security_name_span VALUES ('sh600001', '浦发银行', '2021-01-04', '2025-12-31', 'SSE', 'abc')"
                )
                for x in days:
                    sid = 2 if x < ma_buffer_expected else (3 if x < cutoff_expected else 4)
                    db.execute("INSERT INTO index_daily VALUES ('000001.SH', ?, 3000.0, ?)", (x, sid))
                    db.execute("INSERT INTO benchmark_close_daily VALUES ('399317', ?, 5000.0, ?)", (x, sid))
                    db.execute("INSERT INTO market_daily VALUES ('SSE_A', ?, 'turnover', 1000000, ?)", (x, sid))
                    # Bulk rows in stock_money_flow_daily so VACUUM visibly shrinks file size
                    if x < cutoff_expected:
                        db.executemany(
                            "INSERT INTO stock_money_flow_daily VALUES (?, ?, 'SSE_A', 'SSE_MAIN_A', '银行', ?, 12345)",
                            [(x, f"sh60{i:04d}", 2 if x < ma_buffer_expected else 4) for i in range(25)],
                        )
                    else:
                        db.execute(
                            "INSERT INTO stock_money_flow_daily VALUES (?, 'sh600001', 'SSE_A', 'SSE_MAIN_A', '银行', 4, 12345)",
                            (x,),
                        )
            db.close()

            # Create dated-names files & review-gaps.sqlite
            dated_dir = root / "raw" / "dated-names"
            dated_dir.mkdir(parents=True)
            (dated_dir / "2022-05-10.json").write_text('{"day":"2022-05-10","names":{"000001":"A"}}', encoding="utf-8")
            (dated_dir / "2024-06-10.json").write_text('{"day":"2024-06-10","names":{"000001":"A"}}', encoding="utf-8")
            (dated_dir / "README.txt").write_text("keep non-date file", encoding="utf-8")

            gaps_dir = root / ".vra-sync"
            gaps_dir.mkdir(parents=True)
            gdb = sqlite3.connect(str(gaps_dir / "review-gaps.sqlite"))
            gdb.executescript("""
                CREATE TABLE gap(day TEXT, family TEXT);
                CREATE TABLE attempt(day TEXT, family TEXT);
                INSERT INTO gap VALUES ('2022-05-10', 'market_daily'), ('2024-06-10', 'market_daily');
                INSERT INTO attempt VALUES ('2022-05-10', 'market_daily'), ('2024-06-10', 'market_daily');
            """)
            gdb.commit()
            gdb.close()

            # 1. Preview (strictly read-only)
            size_before_preview = db_path.stat().st_size
            prev = preview_retention_prune(db_path, keep_years=2)
            self.assertEqual(db_path.stat().st_size, size_before_preview)
            self.assertEqual(prev["mode"], "keep_years")
            self.assertEqual(prev["keep_years"], 2)
            self.assertEqual(prev["cutoff_day"], cutoff_expected)
            self.assertEqual(prev["ma_buffer_day"], ma_buffer_expected)
            self.assertTrue(prev["has_deletable_data"])
            self.assertEqual(prev["dated_names_files_to_delete"], 1)
            self.assertGreater(prev["estimated_reclaim_bytes"], 0)

            # Also verify CLI --preview outputs valid JSON
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = storage_compact_main(["prune", "--keep-years", "2", "--preview", "--db", str(db_path)])
            self.assertEqual(rc, 0)
            cli_prev = json.loads(buf.getvalue())
            self.assertEqual(cli_prev["cutoff_day"], cutoff_expected)

            # 2. Apply with VACUUM
            res = apply_retention_prune(db_path, keep_years=2, vacuum=True)
            self.assertTrue(res["vacuumed"])
            self.assertEqual(res["cutoff_day"], cutoff_expected)
            self.assertEqual(res["ma_buffer_day"], ma_buffer_expected)
            self.assertLess(res["after_bytes"], res["before_bytes"])
            self.assertGreater(res["reclaimed_bytes"], 0)
            self.assertEqual(res["deleted_dated_names"], 1)
            self.assertIn("source_snapshot", res["deleted_rows_by_table"])

            # 3. Verify database state
            check = sqlite3.connect(str(db_path))
            self.assertEqual(check.execute("PRAGMA quick_check").fetchall(), [("ok",)])
            self.assertEqual(check.execute("PRAGMA foreign_key_check").fetchall(), [])
            # Business tables strictly >= cutoff_expected
            self.assertEqual(
                check.execute("SELECT COUNT(*) FROM market_daily WHERE trade_date < ?", (cutoff_expected,)).fetchone()[0],
                0,
            )
            self.assertEqual(
                check.execute("SELECT COUNT(*) FROM stock_money_flow_daily WHERE trade_date < ?", (cutoff_expected,)).fetchone()[0],
                0,
            )
            # index_daily & benchmark_close_daily retain 260-day MA buffer before cutoff_expected
            self.assertEqual(
                check.execute("SELECT MIN(trade_date) FROM index_daily").fetchone()[0],
                ma_buffer_expected,
            )
            self.assertEqual(
                check.execute("SELECT COUNT(*) FROM index_daily WHERE trade_date < ?", (cutoff_expected,)).fetchone()[0],
                260,
            )
            self.assertEqual(
                check.execute("SELECT MIN(trade_date) FROM benchmark_close_daily").fetchone()[0],
                ma_buffer_expected,
            )
            # calendar_day & security_name_span preserved
            self.assertEqual(check.execute("SELECT COUNT(*) FROM calendar_day").fetchone()[0], len(days))
            self.assertEqual(check.execute("SELECT COUNT(*) FROM security_name_span").fetchone()[0], 1)
            # Orphan snapshot 2 deleted; snapshots 1, 3, 4 kept
            snaps = {r[0] for r in check.execute("SELECT snapshot_id FROM source_snapshot").fetchall()}
            self.assertEqual(snaps, {1, 3, 4})
            check.close()

            # 4. Verify dated-names & review-gaps.sqlite
            self.assertFalse((dated_dir / "2022-05-10.json").exists())
            self.assertTrue((dated_dir / "2024-06-10.json").exists())
            self.assertTrue((dated_dir / "README.txt").exists())

            gdb = sqlite3.connect(str(gaps_dir / "review-gaps.sqlite"))
            self.assertEqual(gdb.execute("SELECT day FROM gap").fetchall(), [("2024-06-10",)])
            self.assertEqual(gdb.execute("SELECT day FROM attempt").fetchall(), [("2024-06-10",)])
            gdb.close()

    def test_retention_prune_cold_stock_only_preview_and_apply(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "market.sqlite"
            db = sqlite3.connect(str(db_path))
            db.executescript("""
                CREATE TABLE stock_money_flow_daily (
                    trade_date TEXT NOT NULL, symbol TEXT NOT NULL, scope_id TEXT NOT NULL,
                    board TEXT NOT NULL, industry TEXT, net_minor INTEGER, super_net_minor INTEGER,
                    large_net_minor INTEGER, small_net_minor INTEGER, retail_net_minor INTEGER,
                    super_amount_minor INTEGER, large_amount_minor INTEGER, small_amount_minor INTEGER,
                    retail_amount_minor INTEGER, return_pct REAL, PRIMARY KEY (trade_date, symbol)
                );
                CREATE TABLE market_money_flow_daily (trade_date TEXT NOT NULL, scope_id TEXT NOT NULL, PRIMARY KEY (trade_date, scope_id));
                CREATE TABLE sina_flow_quality (trade_date TEXT NOT NULL, scope_id TEXT NOT NULL, traded_count INTEGER, PRIMARY KEY (trade_date, scope_id));
                CREATE TABLE vra_review_close (trade_date TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY (trade_date, kind));
            """)
            ensure_compact_tables(db)
            days = ["2024-12-20", "2024-12-23", "2024-12-24", "2024-12-25", "2024-12-26", "2024-12-27", "2024-12-30"]
            for d in days:
                db.execute(
                    "INSERT INTO stock_money_flow_daily VALUES (?,'sh600001','SSE_A','SSE_MAIN_A','银行',100,50,50,0,0,100,100,100,100,1.0)",
                    (d,),
                )
            db.execute("INSERT INTO market_money_flow_daily VALUES ('2024-12-20','ALL_A'),('2024-12-23','ALL_A')")
            db.execute("INSERT INTO sina_flow_quality VALUES ('2024-12-20','ALL_A',1),('2024-12-23','ALL_A',1)")
            build_sector_daily_stats(db, ["2024-12-20", "2024-12-23"])
            db.execute("INSERT INTO vra_review_close VALUES ('2024-12-20','flow_day','{}'),('2024-12-20','history_flow_day','{}')")
            db.execute("INSERT INTO vra_review_close VALUES ('2024-12-23','flow_day','{}')")
            db.commit()
            db.close()

            prev = preview_retention_prune(db_path, cold_stock_only=True, keep_hot_days=5)
            self.assertEqual(prev["mode"], "cold_stock_only")
            self.assertEqual(prev["days_to_delete"], 1)
            self.assertEqual(prev["total_rows_to_delete"], 1)
            self.assertTrue(prev["has_deletable_data"])
            self.assertIn("2024-12-23", prev["skipped_days"])

            res = apply_retention_prune(db_path, cold_stock_only=True, keep_hot_days=5, vacuum=True)
            self.assertEqual(res["mode"], "cold_stock_only")
            self.assertEqual(res["deleted_days"], 1)
            self.assertTrue(res["vacuumed"])
            self.assertIn("2024-12-23", res["skipped_days"])

            check = sqlite3.connect(str(db_path))
            remaining = {r[0] for r in check.execute("SELECT DISTINCT trade_date FROM stock_money_flow_daily")}
            self.assertNotIn("2024-12-20", remaining)
            self.assertIn("2024-12-23", remaining)
            check.close()

    def test_payload_codec_roundtrip_and_cross_language_interop(self):
        small = {"date": "2026-12-09", "ok": True}
        enc_small = encode_payload(small)
        self.assertIsInstance(enc_small, str)
        self.assertEqual(decode_payload_json(enc_small), small)

        large = {
            "schema": 1,
            "date": "2026-12-09",
            "kind": "shortline_facts",
            "note": "重复文本用于验证压缩效果" * 30,
            "items": [{"symbol": f"sh60000{i}", "val": i * 1.25} for i in range(20)],
        }
        enc_large = encode_payload(large)
        self.assertIsInstance(enc_large, bytes)
        self.assertTrue(enc_large.startswith(ZLIB_MAGIC))
        self.assertLess(len(enc_large), len(json.dumps(large, ensure_ascii=False).encode("utf-8")))
        self.assertEqual(decode_payload_json(enc_large), large)
        self.assertIsNone(decode_payload_text(None))
        self.assertIsNone(decode_payload_json(None))

        self.assertIsNone(encode_top_flows([], []))
        self.assertEqual(decode_top_flows(None), ([], []))
        buy = [{"symbol": "sh600001", "large_net": 123.45, "return_pct": 2.34567, "amount": 9876.5}]
        sell = [{"symbol": "sz000002", "large_net": -88.0, "return_pct": -1.5, "amount": 4321.0}]
        blob = encode_top_flows(buy, sell)
        self.assertIsInstance(blob, bytes)
        assert blob is not None
        self.assertTrue(blob.startswith(ZLIB_MAGIC))
        dec_buy, dec_sell = decode_top_flows(blob)
        self.assertEqual(dec_buy[0]["symbol"], "sh600001")
        self.assertAlmostEqual(dec_buy[0]["return_pct"], 2.3457, places=4)
        self.assertEqual(dec_sell[0]["symbol"], "sz000002")

        repo_root = Path(__file__).resolve().parents[1]
        node_bin = repo_root / "runtime" / "node" / "bin" / "node"
        node_exe = str(node_bin) if node_bin.is_file() else "node"
        codec_ts = (repo_root / "orchestrator" / "src" / "finance" / "legacy" / "payload_codec.ts").as_uri()
        js = (
            f"import {{ decodePayloadJson, decodeTopFlows }} from {json.dumps(codec_ts)};"
            "const payloadBuf = Buffer.from(process.env.PAYLOAD_HEX, 'hex');"
            "const flowsBuf = Buffer.from(process.env.FLOWS_HEX, 'hex');"
            "const payload = decodePayloadJson(new Uint8Array(payloadBuf));"
            "const flows = decodeTopFlows(new Uint8Array(flowsBuf));"
            "console.log(JSON.stringify({ payload, flows }));"
        )
        proc = subprocess.run(
            [node_exe, "--input-type=module", "-e", js],
            env={
                "PATH": "/usr/bin:/bin:/opt/homebrew/bin",
                "PAYLOAD_HEX": enc_large.hex(),
                "FLOWS_HEX": blob.hex(),
            },
            capture_output=True,
            text=True,
            check=True,
        )
        out = json.loads(proc.stdout)
        self.assertEqual(out["payload"], large)
        self.assertEqual(out["flows"]["top_buy"], dec_buy)
        self.assertEqual(out["flows"]["top_sell"], dec_sell)

    def test_v1_to_v2_migration_parity_and_idempotency(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "market.sqlite"
            db = sqlite3.connect(str(db_path))
            db.executescript("""
                CREATE TABLE vra_review_close (
                    trade_date TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (trade_date, kind)
                ) WITHOUT ROWID;
                CREATE TABLE sector_daily_stats (
                    trade_date TEXT NOT NULL,
                    market_scope TEXT NOT NULL,
                    dimension TEXT NOT NULL,
                    scope_id TEXT NOT NULL,
                    stock_count INTEGER NOT NULL,
                    traded_count INTEGER NOT NULL,
                    net_minor INTEGER,
                    super_net_minor INTEGER,
                    large_net_minor INTEGER,
                    amount_minor INTEGER,
                    covered INTEGER,
                    positive INTEGER,
                    top3_minor INTEGER,
                    comparable INTEGER,
                    up_count INTEGER,
                    ew_return_pct REAL,
                    top_buy_json TEXT,
                    top_sell_json TEXT,
                    PRIMARY KEY (trade_date, market_scope, dimension, scope_id)
                ) WITHOUT ROWID;
            """)
            small_payload = json.dumps({"date": "2026-12-08", "ok": 1})
            large_payload = json.dumps({
                "schema": 1,
                "date": "2026-12-09",
                "kind": "shortline_facts",
                "details": [{"code": f"6000{i:02d}", "name": "示例股份", "ret": i * 0.5} for i in range(40)],
            }, ensure_ascii=False, separators=(",", ":"))
            db.execute("INSERT INTO vra_review_close VALUES ('2026-12-08', 'small', ?)", (small_payload,))
            db.execute("INSERT INTO vra_review_close VALUES ('2026-12-09', 'shortline_facts', ?)", (large_payload,))

            top_buy_v1 = [{"symbol": "sh600001", "large_net": 9.0, "return_pct": 2.0, "amount": 30.0}]
            top_sell_v1 = [{"symbol": "sh600002", "large_net": -3.0, "return_pct": -1.0, "amount": 15.0}]
            db.execute(
                "INSERT INTO sector_daily_stats VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("2026-12-09", "ALL_A", "board", "SSE_MAIN_A", 10, 9, 500, 300, 200, 4000, 9, 6, 450, 9, 5, 1.2, None, None),
            )
            db.execute(
                "INSERT INTO sector_daily_stats VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "2026-12-09", "ALL_A", "industry", "银行", 4, 3, 900, 650, 350, 5700, 3, 2, 1300, 3, 2, 1.3333,
                    json.dumps(top_buy_v1, ensure_ascii=False, separators=(",", ":")),
                    json.dumps(top_sell_v1, ensure_ascii=False, separators=(",", ":")),
                ),
            )
            db.execute(
                "INSERT INTO sector_daily_stats VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("2026-12-09", "SSE_A", "industry", "银行", 2, 2, 500, 400, 200, 3000, 2, 1, 900, 2, 1, 0.5, "[]", "[]"),
            )
            db.commit()

            self.assertEqual(_sector_stats_version(db), 1)
            res1 = compress_storage_tier3(db, vacuum=True)
            self.assertEqual(res1["review_rows_scanned"], 1)
            self.assertEqual(res1["review_rows_compressed"], 1)
            self.assertGreater(res1["review_bytes_before"], res1["review_bytes_after"])
            self.assertTrue(res1["sector_migrated"])
            self.assertEqual(res1["sector_rows_migrated"], 3)
            self.assertEqual(res1["sector_dict_entries"], 2)
            self.assertTrue(res1["vacuumed"])
            self.assertEqual(_sector_stats_version(db), 2)

            t_small = db.execute("SELECT typeof(payload), payload FROM vra_review_close WHERE trade_date='2026-12-08'").fetchone()
            t_large = db.execute("SELECT typeof(payload), payload FROM vra_review_close WHERE trade_date='2026-12-09'").fetchone()
            self.assertEqual(t_small[0], "text")
            self.assertEqual(decode_payload_text(t_small[1]), small_payload)
            self.assertEqual(t_large[0], "blob")
            self.assertTrue(t_large[1].startswith(ZLIB_MAGIC))
            self.assertEqual(decode_payload_text(t_large[1]), large_payload)

            ind_row = db.execute(
                "SELECT s.stock_count, s.net_minor, s.top_flows_blob "
                "FROM sector_daily_stats s JOIN sector_dict d ON d.sector_id = s.sector_id "
                "WHERE s.trade_date='2026-12-09' AND s.market_scope_id=0 AND d.dimension='industry' AND d.scope_id='银行'"
            ).fetchone()
            self.assertEqual(ind_row[:2], (4, 900))
            got_buy, got_sell = decode_top_flows(ind_row[2])
            self.assertEqual(got_buy, top_buy_v1)
            self.assertEqual(got_sell, top_sell_v1)

            res2 = compress_storage_tier3(db, vacuum=False)
            self.assertEqual(res2["review_rows_scanned"], 0)
            self.assertEqual(res2["review_rows_compressed"], 0)
            self.assertFalse(res2["sector_migrated"])
            self.assertEqual(res2["sector_rows_migrated"], 0)
            db.close()


if __name__ == "__main__":
    unittest.main()

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from stock_market.payload_codec import decode_payload_json
from stock_market.review_facts import build, build_close_package, ensure_revision_triggers, publish_flow_day, publish, replay_snapshots, sync_recent


def snap(path: Path, script: str, evidence: list[tuple[str, object]], day="2026-12-09", **extra):
    env = {"script": script, "status": "ok", "fetched_at": day + "T15:40:00+08:00",
           "evidence": [{"field": k, "value": v, "period": day} for k, v in evidence],
           "extra": {"date": day, **extra}}
    path.write_text(json.dumps({"payload": {"envelope": env}}))


def fixture(tmp: Path):
    snap(tmp / "daily.json", "cn_shortline_daily", [
        ("limit_up_count", 5), ("ladder_highest", 5), ("broken_rate", 0.284),
        ("money_effect_sample", 108), ("money_effect_median_ret", -0.56),
        ("loss_deep5_count", 12), ("promotion_base", 95), ("promotion_promoted", 10), ("promotion_rate", 0.105)])
    snap(tmp / "sentiment.json", "em_limit_up_sentiment", [
        ("limit_up_count", 5), ("break_board_count", 21), ("limit_down_count", 7)])
    snap(tmp / "zt.json", "em_zt_pool", [
        ("limit_up_pool_count", 5), *[("pool_limit_days", n) for n in (1, 1, 2, 3, 5)]])
    snap(tmp / "yzt.json", "em_yzt_pool", [("yesterday_limit_up_pool_count", 108)])
    snap(tmp / "dragon.json", "em_daily_dragon_tiger", [
        ("dragon_tiger_market_count", 69), ("dragon_tiger_market_stocks", 59)])


class ReviewFactsTest(unittest.TestCase):
    def test_normal_replay_independent_modules_and_verified_zero(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d); db = tmp / "market.sqlite"
            days = ["2026-12-07", "2026-12-08", "2026-12-09"]
            with sqlite3.connect(db) as conn:
                conn.execute("CREATE TABLE calendar_day(calendar_code,day,session)")
                conn.executemany("INSERT INTO calendar_day VALUES('SSE',?,'full')", [(x,) for x in days])
            snap(tmp / "em_zt_pool-1.json", "em_zt_pool", [("limit_up_pool_count", 2), ("pool_limit_days", 1), ("pool_limit_days", 2)], day=days[0])
            snap(tmp / "em_daily_dragon_tiger-1.json", "em_daily_dragon_tiger", [("dragon_tiger_market_count", 0), ("dragon_tiger_market_stocks", 0)], day=days[1])
            snap(tmp / "em_daily_dragon_tiger-2.json", "em_daily_dragon_tiger", [("dragon_tiger_market_count", 0)], day=days[2])
            partial = tmp / "em_daily_dragon_tiger-2.json"
            raw = json.loads(partial.read_text())
            raw["payload"]["envelope"]["status"] = "partial"
            partial.write_text(json.dumps(raw))
            self.assertEqual(replay_snapshots(tmp, db, days[2])["written"], 2)
            self.assertEqual(replay_snapshots(tmp, db, days[2])["written"], 0)
            with sqlite3.connect(db) as conn:
                rows = {day: decode_payload_json(payload) for day, payload in conn.execute("SELECT trade_date,payload FROM vra_review_close")}
            self.assertEqual(rows[days[0]]["highest_board"], 2)
            self.assertIsNone(rows[days[0]]["limit_down"])
            self.assertEqual(rows[days[1]]["dragon_rows"], 0)
            self.assertIsNone(rows[days[1]]["limit_up"])
            self.assertNotIn(days[2], rows)

    def test_live_pool_needs_durable_evidence_even_when_counts_exist(self):
        from stock_market.review_facts import _missing_endpoints
        source = {"kind": "zt_pool", "raw_refs": ["raw/pool.json"]}
        facts = {"limit_up": 2, "highest_board": 1, "boards": {"1": 2}, "sources": [source]}
        self.assertIn("zt", _missing_endpoints(facts))
        source["snapshot"] = "dated-pool.json"
        self.assertNotIn("zt", _missing_endpoints(facts))

    def test_rolling_sync_rotates_failures_and_captures_independent_sources(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d); db = tmp / "market.sqlite"
            days = ["2026-11-25", "2026-11-26", "2026-12-09"]
            with sqlite3.connect(db) as conn:
                conn.execute("CREATE TABLE calendar_day(calendar_code,day,session)")
                conn.executemany("INSERT INTO calendar_day VALUES('SSE',?,'full')", [(x,) for x in days])
            calls = []
            def fetch(key, day, directory):
                calls.append((key, day))
                if key != "dragon":
                    raise TimeoutError(key)
                return {"status": "ok", "script": "em_daily_dragon_tiger", "fetched_at": day + "T20:00:00+08:00",
                        "evidence": [{"period": day, "field": "dragon_tiger_market_count", "value": 7, "raw_ref": "raw/source.json"},
                                     {"period": day, "field": "dragon_tiger_market_stocks", "value": 5, "raw_ref": "raw/source.json"}]}
            first = sync_recent(db, days[-1], fetch=fetch)
            self.assertEqual([r["date"] for r in first["attempted"]], [days[-1], days[0]])
            second = sync_recent(db, days[-1], fetch=fetch)
            self.assertEqual([r["date"] for r in second["attempted"]], [days[-1], days[1]])
            self.assertEqual(calls.count(("dragon", days[-1])), 1)
            with sqlite3.connect(db) as conn:
                rows = {day: decode_payload_json(payload) for day, payload in conn.execute("SELECT trade_date,payload FROM vra_review_close")}
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[days[0]]["dragon_rows"], 7)
            self.assertIsNone(rows[days[0]]["limit_up"])
            self.assertEqual(rows[days[0]]["dragon_detail_pointer"], "raw/shortline-sync/2026-11-25/raw/source.json")

    def test_content_only_publish_fills_dragon_and_deduplicates_in_transaction(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d); fixture(tmp); db = tmp / "market.sqlite"
            full_path = tmp / "dragon.json"
            raw = json.loads(full_path.read_text())
            for row in raw["payload"]["envelope"]["evidence"]:
                row["raw_ref"] = "raw/dragon-original.json"
            full_path.unlink()
            day = "2026-12-09"
            initial = build(tmp, day)
            self.assertTrue(publish(db, initial, content_only=True)["written"])
            full_path.write_text(json.dumps(raw))
            complete = build(tmp, day)
            self.assertTrue(publish(db, complete, content_only=True)["written"])
            self.assertFalse(publish(db, complete, content_only=True)["written"])
            self.assertFalse(publish(db, initial, content_only=True)["written"])
            with sqlite3.connect(db) as conn:
                stored = decode_payload_json(conn.execute("select payload from vra_review_close").fetchone()[0])
            self.assertEqual(stored["dragon_rows"], 69)
            self.assertEqual(stored["dragon_detail_pointer"], "raw/dragon-original.json")
            self.assertTrue(stored["dragon_detail_available"])
            self.assertEqual(next(x for x in stored["sources"] if x["kind"] == "dragon")["raw_refs"],
                             ["raw/dragon-original.json"])

    def test_build_compact_and_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d); fixture(tmp)
            facts = build(tmp, "2026-12-09")
            self.assertEqual((facts["limit_up"], facts["limit_down"], facts["broken"]), (5, 7, 21))
            self.assertEqual(facts["boards"], {"1": 2, "2": 1, "3": 1, "5": 1})
            self.assertEqual((facts["dragon_rows"], facts["dragon_stocks"]), (69, 59))
            db = tmp / "market.sqlite"
            self.assertTrue(publish(db, facts)["written"])
            self.assertEqual(publish(db, facts), {"date": "2026-12-09", "written": False, "reason": "identical"})
            with sqlite3.connect(db) as conn:
                self.assertLess(conn.execute("select length(payload) from vra_review_close where kind='shortline_facts'").fetchone()[0], 2500)

    def test_incomplete_or_stale_package_preserves_existing_fields(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d); fixture(tmp); db = tmp / "market.sqlite"
            facts = build(tmp, "2026-12-09")
            self.assertEqual(facts["dragon_rows"], 69)
            publish(db, facts)
            incomplete = dict(facts)
            incomplete.update({"dragon_rows": None, "dragon_stocks": None, "limit_down": 0,
                               "fetched_at": "2026-12-09T21:00:00+08:00", "digest": "x"})
            res = publish(db, incomplete)
            with sqlite3.connect(db) as conn:
                merged = decode_payload_json(conn.execute("select payload from vra_review_close where kind='shortline_facts'").fetchone()[0])
            self.assertTrue(res["written"])
            self.assertEqual((merged["dragon_rows"], merged["dragon_stocks"]), (69, 59))
            self.assertEqual(merged["limit_down"], 0)
            stale = dict(incomplete)
            stale.update({"limit_up": 7, "fetched_at": "2026-12-09T15:00:00+08:00", "digest": "y"})
            publish(db, stale)
            with sqlite3.connect(db) as conn:
                merged = decode_payload_json(conn.execute("select payload from vra_review_close where kind='shortline_facts'").fetchone()[0])
            self.assertEqual(merged["limit_up"], 5)

    def test_incomplete_dragon_flag_does_not_erase_complete_row(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d); fixture(tmp); db = tmp / "market.sqlite"
            facts = build(tmp, "2026-12-09")
            publish(db, facts)
            # fixture 没有 raw_ref;真实库里补齐后 available=True + pointer 有值。
            with sqlite3.connect(db) as conn:
                row = decode_payload_json(conn.execute("select payload from vra_review_close where kind='shortline_facts'").fetchone()[0])
                row["dragon_detail_available"] = True
                row["dragon_detail_pointer"] = "raw/dragon-1"
                conn.execute("update vra_review_close set payload=? where kind='shortline_facts'", (json.dumps(row),))
            incomplete = dict(facts)
            incomplete.update({"dragon_rows": None, "dragon_stocks": None,
                               "dragon_detail_available": False, "dragon_detail_pointer": None,
                               "limit_up": 6, "fetched_at": "2026-12-09T21:00:00+08:00", "digest": "x"})
            self.assertTrue(publish(db, incomplete)["written"])
            with sqlite3.connect(db) as conn:
                merged = decode_payload_json(conn.execute("select payload from vra_review_close where kind='shortline_facts'").fetchone()[0])
            self.assertTrue(merged["dragon_detail_available"])
            self.assertEqual((merged["dragon_rows"], merged["dragon_stocks"]), (69, 59))
            self.assertEqual(merged["dragon_detail_pointer"], "raw/dragon-1")
            self.assertEqual(merged["limit_up"], 6)

    def test_wrong_day_cannot_merge(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d); fixture(tmp); db = tmp / "market.sqlite"
            facts = build(tmp, "2026-12-09"); publish(db, facts)
            with sqlite3.connect(db) as conn:
                old = decode_payload_json(conn.execute("select payload from vra_review_close where trade_date='2026-12-09'").fetchone()[0])
                old["date"] = "2026-12-08"
                conn.execute("update vra_review_close set payload=? where trade_date='2026-12-09'", (json.dumps(old),))
            with self.assertRaisesRegex(ValueError, "日期"):
                publish(db, facts)

    def test_missing_pool_does_not_delete_existing_row(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d); fixture(tmp)
            db = tmp / "market.sqlite"; publish(db, build(tmp, "2026-12-09"))
            (tmp / "sentiment.json").unlink()
            with self.assertRaisesRegex(ValueError, "炸板"):
                build(tmp, "2026-12-09")
            with sqlite3.connect(db) as conn:
                self.assertEqual(conn.execute("select count(*) from vra_review_close where trade_date='2026-12-09'").fetchone()[0], 1)

    def test_update_trade_date_invalidates_both_old_and_new_revision(self):
        with tempfile.TemporaryDirectory() as d:
            db_path = Path(d) / "market.sqlite"
            db = sqlite3.connect(db_path)
            db.executescript("""
                CREATE TABLE stock_money_flow_daily(trade_date TEXT, symbol TEXT, scope_id TEXT, industry TEXT,
                  return_pct REAL, super_net_minor REAL, large_net_minor REAL, net_minor REAL,
                  super_amount_minor REAL, large_amount_minor REAL, small_amount_minor REAL, retail_amount_minor REAL,
                  snapshot_id INTEGER, close_snapshot_id INTEGER);
                CREATE TABLE sina_flow_quality(trade_date TEXT, scope_id TEXT, traded_count INTEGER);
            """)
            db.commit(); db.close()
            ensure_revision_triggers(db_path)
            db = sqlite3.connect(db_path)
            db.execute("INSERT INTO stock_money_flow_daily(trade_date,symbol,scope_id,return_pct) VALUES('2026-12-09','sh600001','SSE_A',1.0)")
            db.commit(); db.close()
            self.assertTrue(publish_flow_day(db_path,"2026-12-09")["written"])
            with sqlite3.connect(db_path) as unrelated:
                unrelated.execute("CREATE TABLE unrelated (id INTEGER)")
            unrelated.close()
            self.assertFalse(publish_flow_day(db_path,"2026-12-09")["written"])
            db = sqlite3.connect(db_path)
            db.execute("UPDATE stock_money_flow_daily SET trade_date='2026-12-10' WHERE symbol='sh600001'")
            db.commit()
            versions = dict(db.execute("SELECT trade_date,version FROM review_fact_revision").fetchall())
            db.close()
            self.assertEqual(versions.get("2026-12-09"), 2)
            self.assertEqual(versions.get("2026-12-10"), 1)


if __name__ == "__main__":
    unittest.main()

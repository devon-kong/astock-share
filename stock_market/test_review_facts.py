import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from stock_market.review_facts import build, ensure_revision_triggers, publish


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
                merged = json.loads(conn.execute("select payload from vra_review_close where kind='shortline_facts'").fetchone()[0])
            self.assertTrue(res["written"])
            self.assertEqual((merged["dragon_rows"], merged["dragon_stocks"]), (69, 59))
            self.assertEqual(merged["limit_down"], 0)
            stale = dict(incomplete)
            stale.update({"limit_up": 7, "fetched_at": "2026-12-09T15:00:00+08:00", "digest": "y"})
            publish(db, stale)
            with sqlite3.connect(db) as conn:
                merged = json.loads(conn.execute("select payload from vra_review_close where kind='shortline_facts'").fetchone()[0])
            self.assertEqual(merged["limit_up"], 5)

    def test_wrong_day_cannot_merge(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d); fixture(tmp); db = tmp / "market.sqlite"
            facts = build(tmp, "2026-12-09"); publish(db, facts)
            with sqlite3.connect(db) as conn:
                old = json.loads(conn.execute("select payload from vra_review_close where trade_date='2026-12-09'").fetchone()[0])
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
            db = sqlite3.connect(db_path)
            db.execute("UPDATE stock_money_flow_daily SET trade_date='2026-12-10' WHERE symbol='sh600001'")
            db.commit()
            versions = dict(db.execute("SELECT trade_date,version FROM review_fact_revision").fetchall())
            db.close()
            self.assertEqual(versions.get("2026-12-09"), 2)
            self.assertEqual(versions.get("2026-12-10"), 1)


if __name__ == "__main__":
    unittest.main()

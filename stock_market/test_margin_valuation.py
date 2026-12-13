import json
import sqlite3
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from stock_market import margin_valuation as MV
from stock_market.payload_codec import decode_payload_json


def db_fixture(tmp: Path) -> Path:
    path = tmp / "market.sqlite"
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE calendar_day(calendar_code TEXT, day TEXT, session TEXT);
        INSERT INTO calendar_day VALUES
          ('SSE','2026-12-07','full'),('SSE','2026-12-08','full'),('SSE','2026-12-09','full');
        """
    )
    db.commit()
    db.close()
    return path


def margin_rows():
    return [
        {"date": "2026-12-06", "rzrqye": 999.0, "rzye": 899.0, "rqye": 100.0, "rzmre": 40.0, "rzjme": 4.0, "rzye_float_pct": 2.4},
        {"date": "2026-12-07", "rzrqye": 1000.0, "rzye": 900.0, "rqye": 100.0, "rzmre": 50.0, "rzjme": 5.0, "rzye_float_pct": 2.5},
        {"date": "2026-12-08", "rzrqye": 1010.0, "rzye": 910.0, "rqye": 100.0, "rzmre": 60.0, "rzjme": 7.0, "rzye_float_pct": 2.6},
    ]


def valuation_rows():
    return [
        {"date": "2026-12-07", "index_code": "000300", "pe_total": 13.0, "pe_calculation": 14.0,
         "dividend_yield_total_percent": 3.0, "dividend_yield_calculation_percent": 2.6},
        {"date": "2026-12-08", "index_code": "000300", "pe_total": 13.1, "pe_calculation": 14.1,
         "dividend_yield_total_percent": 3.1, "dividend_yield_calculation_percent": 2.7},
    ]


def calendar_fixture(tmp: Path, start: str = "2026-11-13", end: str = "2026-12-10") -> tuple[Path, list[str]]:
    path = tmp / "market.sqlite"
    days: list[str] = []
    cursor = date.fromisoformat(start)
    stop = date.fromisoformat(end)
    while cursor <= stop:
        if cursor.weekday() < 5:
            days.append(cursor.isoformat())
        cursor += timedelta(days=1)
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE calendar_day(calendar_code TEXT, day TEXT, session TEXT)")
    db.executemany("INSERT INTO calendar_day VALUES('SSE',?, 'full')", [(d,) for d in days])
    db.commit(); db.close()
    return path, days


def synthetic_margin(days: list[str]) -> list[dict]:
    return [{"date": d, "rzrqye": 1000.0 + i, "rzye": 900.0 + i, "rqye": 100.0,
             "rzmre": 50.0, "rzjme": 5.0, "rzye_float_pct": 2.5} for i, d in enumerate(days)]


def synthetic_valuation(days: list[str]) -> list[dict]:
    return [{"date": d, "index_code": "000300", "pe_total": 13.0 + i / 100,
             "pe_calculation": 14.0 + i / 100, "dividend_yield_total_percent": 3.0,
             "dividend_yield_calculation_percent": 2.6} for i, d in enumerate(days)]


def synthetic_bond(days: list[str]) -> list[dict]:
    return [{"date": d, "treasury_10y_percent": 1.5 + i / 1000} for i, d in enumerate(days)]


def fact_payload(db: Path, day: str, kind: str) -> dict:
    with sqlite3.connect(db) as conn:
        row = conn.execute("SELECT payload FROM vra_review_close WHERE trade_date=? AND kind=?",
                           (day, kind)).fetchone()
    if not row:
        raise AssertionError(f"missing fact {day} {kind}")
    return decode_payload_json(row[0])


def install_mocks(m: dict, margin_rows_: list[dict], valuation_rows_: list[dict], bond_rows: list[dict] | Exception,
                  *, margin_error: Exception | None = None, valuation_error: Exception | None = None,
                  margin_stamp: str = "2026-12-10T23:00:00+08:00",
                  valuation_stamp: str = "2026-12-10T23:00:01+08:00",
                  bond_stamp: str = "2026-12-10T23:00:02+08:00",
                  margin_refs: list[dict] | None = None, valuation_refs: list[dict] | None = None,
                  bond_refs: list[dict] | None = None):
    m["fetch_margin"].side_effect = (margin_error if margin_error is not None else
                                     (lambda days=250, *, raw_dir=None: MV.FetchResult(
                                         margin_rows_, margin_refs or [], MV.MARGIN_URL, margin_stamp)))
    m["fetch_valuation"].side_effect = (valuation_error if valuation_error is not None else
                                        (lambda *, raw_dir=None: MV.FetchResult(
                                            valuation_rows_, valuation_refs or [], MV.VALUATION_URL, valuation_stamp)))
    if isinstance(bond_rows, Exception):
        m["fetch_treasury_10y"].side_effect = bond_rows
    else:
        m["fetch_treasury_10y"].side_effect = lambda start, end, *, raw_dir=None: MV.FetchResult(
            bond_rows, bond_refs or [], "https://yield.chinabond.com.cn/test", bond_stamp)




class MarginValuationTest(unittest.TestCase):
    def test_exact_trading_days_partial_missing_and_idempotent(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            db = db_fixture(tmp)
            with mock.patch.multiple(MV, fetch_margin=mock.DEFAULT, fetch_valuation=mock.DEFAULT,
                                     fetch_treasury_10y=mock.DEFAULT) as m:
                m["fetch_margin"].side_effect = lambda days=250, *, raw_dir=None: MV.FetchResult(
                    margin_rows(), [], MV.MARGIN_URL, "2026-12-10T23:00:00+08:00")
                m["fetch_valuation"].side_effect = lambda *, raw_dir=None: MV.FetchResult(
                    valuation_rows(), [], MV.VALUATION_URL, "2026-12-10T23:00:01+08:00")
                m["fetch_treasury_10y"].side_effect = lambda start, end, *, raw_dir=None: MV.FetchResult(
                    [{"date": "2026-12-07", "treasury_10y_percent": 1.5}], [],
                    "https://yield.chinabond.com.cn/test", "2026-12-10T23:00:02+08:00")
                first = MV.backfill(db, "2026-12-05", "2026-12-09")
            self.assertEqual(first["margin"]["written"], 2)
            self.assertEqual(first["margin"]["missing_dates"], ["2026-12-09"])
            self.assertIn("margin:2026-12-06", first["margin"]["unexpected_dates"])
            self.assertEqual(first["valuation"]["written"], 2)
            self.assertEqual(first["valuation"]["missing_dates"], ["2026-12-09"])
            self.assertEqual(first["errors"], {})

            with sqlite3.connect(db) as conn:
                kinds = dict(conn.execute(
                    "SELECT trade_date, group_concat(kind) FROM vra_review_close GROUP BY trade_date"))
                self.assertNotIn("2026-12-06", kinds)
                self.assertEqual(kinds["2026-12-07"], "index_valuation,margin_balance")
                val = decode_payload_json(conn.execute(
                    "SELECT payload FROM vra_review_close WHERE trade_date='2026-12-08' AND kind='index_valuation'"
                ).fetchone()[0])
            self.assertEqual(val["status"], "partial")
            self.assertIn("treasury_10y_percent", val["missing"])
            self.assertIsNone(val["treasury_10y_percent"])

            with mock.patch.multiple(MV, fetch_margin=mock.DEFAULT, fetch_valuation=mock.DEFAULT,
                                     fetch_treasury_10y=mock.DEFAULT) as m:
                # 多返回一条更早的行:source_window/source_rows 变了,目标日数值没变。
                expanded = [{"date": "2025-12-01", "rzrqye": 900.0, "rzye": 800.0, "rqye": 100.0,
                             "rzmre": 30.0, "rzjme": 3.0, "rzye_float_pct": 2.1}] + margin_rows()
                m["fetch_margin"].side_effect = lambda days=250, *, raw_dir=None: MV.FetchResult(
                    expanded, [], MV.MARGIN_URL, "2026-12-10T23:00:00+08:00")
                m["fetch_valuation"].side_effect = lambda *, raw_dir=None: MV.FetchResult(
                    valuation_rows(), [], MV.VALUATION_URL, "2026-12-10T23:00:01+08:00")
                m["fetch_treasury_10y"].side_effect = lambda start, end, *, raw_dir=None: MV.FetchResult(
                    [{"date": "2026-12-07", "treasury_10y_percent": 1.5}], [],
                    "https://yield.chinabond.com.cn/test", "2026-12-10T23:00:02+08:00")
                second = MV.backfill(db, "2026-12-07", "2026-12-09")
            self.assertEqual(second["margin"]["written"], 0)
            self.assertEqual(second["margin"]["identical"], 2)
            self.assertEqual(second["valuation"]["written"], 0)

    def test_same_day_revision_keeps_first_fetch_and_digest(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            db = db_fixture(tmp)
            with mock.patch.multiple(MV, fetch_margin=mock.DEFAULT, fetch_valuation=mock.DEFAULT,
                                     fetch_treasury_10y=mock.DEFAULT) as m:
                m["fetch_margin"].side_effect = lambda days=250, *, raw_dir=None: MV.FetchResult(
                    margin_rows(), [], MV.MARGIN_URL, "2026-12-10T23:00:00+08:00")
                m["fetch_valuation"].side_effect = lambda *, raw_dir=None: MV.FetchResult(
                    valuation_rows(), [], MV.VALUATION_URL, "2026-12-10T23:00:01+08:00")
                m["fetch_treasury_10y"].side_effect = lambda start, end, *, raw_dir=None: MV.FetchResult(
                    [{"date": "2026-12-07", "treasury_10y_percent": 1.5}], [],
                    "https://yield.chinabond.com.cn/test", "2026-12-10T23:00:02+08:00")
                MV.backfill(db, "2026-12-07", "2026-12-08")
                changed = margin_rows()
                changed[1]["rzrqye"] = 1001.0
                changed[1]["rzye"] = 901.0
                m["fetch_margin"].side_effect = lambda days=250, *, raw_dir=None: MV.FetchResult(
                    changed, [], MV.MARGIN_URL, "2026-12-11T09:00:00+08:00")
                result = MV.backfill(db, "2026-12-07", "2026-12-08")
            self.assertEqual(result["margin"]["revisioned"], 1)
            with sqlite3.connect(db) as conn:
                payload = decode_payload_json(conn.execute(
                    "SELECT payload FROM vra_review_close WHERE trade_date='2026-12-07' AND kind='margin_balance'"
                ).fetchone()[0])
            self.assertEqual(payload["revision"], 2)
            self.assertEqual(payload["balance"], 1001.0)
            self.assertEqual(payload["first_fetched_at"], "2026-12-10T23:00:00+08:00")
            self.assertIsNotNone(payload["replaces_digest"])

    def test_one_source_failure_still_archives_the_other(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            db = db_fixture(tmp)
            with mock.patch.multiple(MV, fetch_margin=mock.DEFAULT, fetch_valuation=mock.DEFAULT,
                                     fetch_treasury_10y=mock.DEFAULT) as m:
                m["fetch_margin"].side_effect = lambda days=250, *, raw_dir=None: MV.FetchResult(
                    margin_rows(), [], MV.MARGIN_URL, "2026-12-10T23:00:00+08:00")
                m["fetch_valuation"].side_effect = RuntimeError("csi unavailable")
                m["fetch_treasury_10y"].side_effect = RuntimeError("chinabond unavailable")
                first = MV.backfill(db, "2026-12-07", "2026-12-08")
            self.assertEqual(first["margin"]["written"], 2)
            self.assertEqual(first["valuation"]["written"], 0)
            self.assertIn("valuation", first["errors"])
            # 估值源恢复、国债仍失败:估值要落盘,10Y 留空并标 partial。
            with mock.patch.multiple(MV, fetch_margin=mock.DEFAULT, fetch_valuation=mock.DEFAULT,
                                     fetch_treasury_10y=mock.DEFAULT) as m:
                m["fetch_margin"].side_effect = lambda days=250, *, raw_dir=None: MV.FetchResult(
                    margin_rows(), [], MV.MARGIN_URL, "2026-12-10T23:00:00+08:00")
                m["fetch_valuation"].side_effect = lambda *, raw_dir=None: MV.FetchResult(
                    valuation_rows(), [], MV.VALUATION_URL, "2026-12-10T23:00:01+08:00")
                m["fetch_treasury_10y"].side_effect = RuntimeError("chinabond unavailable")
                second = MV.backfill(db, "2026-12-07", "2026-12-08")
            self.assertEqual(second["valuation"]["written"], 2)
            self.assertIn("treasury_10y", second["errors"])
            with sqlite3.connect(db) as conn:
                payload = decode_payload_json(conn.execute(
                    "SELECT payload FROM vra_review_close WHERE trade_date='2026-12-08' AND kind='index_valuation'"
                ).fetchone()[0])
            self.assertEqual(payload["status"], "partial")
            self.assertIsNone(payload["treasury_10y_percent"])

    def test_bond_failure_retains_same_day_value_while_pe_updates(self):
        with tempfile.TemporaryDirectory() as d:
            db = db_fixture(Path(d))
            with mock.patch.multiple(MV, fetch_margin=mock.DEFAULT, fetch_valuation=mock.DEFAULT,
                                     fetch_treasury_10y=mock.DEFAULT) as m:
                install_mocks(m, margin_rows(), valuation_rows(),
                              [{"date": "2026-12-07", "treasury_10y_percent": 1.5},
                               {"date": "2026-12-08", "treasury_10y_percent": 1.6}],
                              margin_refs=[{"raw_ref": "raw/m-1"}], valuation_refs=[{"raw_ref": "raw/v-1"}],
                              bond_refs=[{"raw_ref": "raw/b-1"}])
                MV.backfill(db, "2026-12-07", "2026-12-08")
                changed = valuation_rows()
                changed[1]["pe_total"] = 13.2
                install_mocks(m, margin_rows(), changed, TimeoutError("中债 timeout"),
                              margin_refs=[{"raw_ref": "raw/m-2"}], valuation_refs=[{"raw_ref": "raw/v-2"}])
                result = MV.backfill(db, "2026-12-08", "2026-12-08")
            self.assertEqual(result["errors"]["treasury_10y"], "中债 timeout")
            payload = fact_payload(db, "2026-12-08", "index_valuation")
            self.assertEqual(payload["status"], "partial")
            self.assertEqual(payload["revision"], 2)
            self.assertEqual(payload["treasury_10y_percent"], 1.6)
            self.assertEqual(payload["treasury_10y_date"], "2026-12-08")
            self.assertEqual(payload["metric_states"]["treasury_10y_percent"], "retained")
            self.assertEqual(payload["metrics"]["treasury_10y_percent"]["revision"], 1)
            self.assertIn("中债 timeout", payload["metrics"]["treasury_10y_percent"]["last_attempt"]["error"])
            self.assertEqual(payload["metrics"]["treasury_10y_percent"]["source_refs"][0]["raw_ref"], "raw/b-1")
            self.assertEqual(payload["pe_total"], 13.2)
            self.assertEqual(payload["metric_states"]["pe_total"], "observed")
            self.assertEqual(payload["metrics"]["pe_total"]["revision"], 2)
            self.assertEqual(payload["metrics"]["pe_total"]["source_refs"][0]["raw_ref"], "raw/v-2")
            self.assertEqual(payload["retained_metrics"], ["treasury_10y_percent"])
            self.assertEqual(payload["errors"], {"treasury_10y_percent": "中债 timeout"})

    def test_first_empty_then_recover(self):
        with tempfile.TemporaryDirectory() as d:
            db = db_fixture(Path(d))
            with mock.patch.multiple(MV, fetch_margin=mock.DEFAULT, fetch_valuation=mock.DEFAULT,
                                     fetch_treasury_10y=mock.DEFAULT) as m:
                install_mocks(m, margin_rows(), valuation_rows(), TimeoutError("no bond"),
                              bond_refs=[])
                MV.backfill(db, "2026-12-08", "2026-12-08")
                payload = fact_payload(db, "2026-12-08", "index_valuation")
                self.assertIsNone(payload["treasury_10y_percent"])
                self.assertEqual(payload["metric_states"]["treasury_10y_percent"], "failed")
                self.assertIn("treasury_10y_percent", payload["missing"])
                self.assertEqual(payload["status"], "partial")
                self.assertEqual(payload["revision"], 1)
                install_mocks(m, margin_rows(), valuation_rows(),
                              [{"date": "2026-12-08", "treasury_10y_percent": 1.55}],
                              bond_refs=[{"raw_ref": "raw/b-recover"}])
                MV.backfill(db, "2026-12-08", "2026-12-08")
            payload = fact_payload(db, "2026-12-08", "index_valuation")
            self.assertEqual(payload["treasury_10y_percent"], 1.55)
            self.assertEqual(payload["metric_states"]["treasury_10y_percent"], "observed")
            self.assertEqual(payload["metrics"]["treasury_10y_percent"]["revision"], 1)
            self.assertEqual(payload["recovered_metrics"], ["treasury_10y_percent"])
            self.assertEqual(payload["errors"], {})
            self.assertEqual(payload["revision"], 2)

    def test_margin_partial_return_retains_missing_field(self):
        with tempfile.TemporaryDirectory() as d:
            db = db_fixture(Path(d))
            with mock.patch.multiple(MV, fetch_margin=mock.DEFAULT, fetch_valuation=mock.DEFAULT,
                                     fetch_treasury_10y=mock.DEFAULT) as m:
                install_mocks(m, margin_rows(), valuation_rows(), [{"date": "2026-12-08", "treasury_10y_percent": 1.6}])
                MV.backfill(db, "2026-12-08", "2026-12-08")
                partial = margin_rows()
                partial[2]["rzjme"] = None
                partial[2]["rzrqye"] = 1011.0
                partial[2]["rzye"] = 911.0
                install_mocks(m, partial, valuation_rows(), [{"date": "2026-12-08", "treasury_10y_percent": 1.6}])
                MV.backfill(db, "2026-12-08", "2026-12-08")
            payload = fact_payload(db, "2026-12-08", "margin_balance")
            self.assertEqual(payload["balance"], 1011.0)
            self.assertEqual(payload["financing_net_buy"], 7.0)
            self.assertEqual(payload["metric_states"]["financing_net_buy"], "retained")
            self.assertEqual(payload["metrics"]["financing_net_buy"]["revision"], 1)
            self.assertEqual(payload["status"], "partial")
            self.assertIn("missing_row", payload["metrics"]["financing_net_buy"]["last_attempt"]["state"])

    def test_margin_source_failure_retains_all_then_recovers(self):
        with tempfile.TemporaryDirectory() as d:
            db = db_fixture(Path(d))
            with mock.patch.multiple(MV, fetch_margin=mock.DEFAULT, fetch_valuation=mock.DEFAULT,
                                     fetch_treasury_10y=mock.DEFAULT) as m:
                install_mocks(m, margin_rows(), valuation_rows(), [{"date": "2026-12-08", "treasury_10y_percent": 1.6}])
                MV.backfill(db, "2026-12-08", "2026-12-08")
                install_mocks(m, margin_rows(), valuation_rows(), [{"date": "2026-12-08", "treasury_10y_percent": 1.6}],
                              margin_error=TimeoutError("margin timeout"))
                MV.backfill(db, "2026-12-08", "2026-12-08")
                retained = fact_payload(db, "2026-12-08", "margin_balance")
                self.assertEqual(retained["balance"], 1010.0)
                self.assertEqual(retained["status"], "partial")
                self.assertEqual(set(retained["retained_metrics"]), set(MV.MARGIN_KEYS))
                self.assertIn("margin timeout", retained["metrics"]["balance"]["last_attempt"]["error"])
                recovered_rows = margin_rows()
                recovered_rows[2]["rzrqye"] = 1012.0
                recovered_rows[2]["rzye"] = 912.0
                install_mocks(m, recovered_rows, valuation_rows(), [{"date": "2026-12-08", "treasury_10y_percent": 1.6}])
                MV.backfill(db, "2026-12-08", "2026-12-08")
            payload = fact_payload(db, "2026-12-08", "margin_balance")
            self.assertEqual(payload["balance"], 1012.0)
            self.assertEqual(payload["metric_states"]["balance"], "observed")
            self.assertEqual(payload["metrics"]["balance"]["revision"], 2)
            self.assertEqual(payload["status"], "observed")

    def test_sync_auto_covers_1127_first_downtime_and_daily(self):
        with tempfile.TemporaryDirectory() as d:
            db, days = calendar_fixture(Path(d))
            margin = synthetic_margin(days)
            valuation = synthetic_valuation(days)
            bond = synthetic_bond(days)
            with mock.patch.multiple(MV, fetch_margin=mock.DEFAULT, fetch_valuation=mock.DEFAULT,
                                     fetch_treasury_10y=mock.DEFAULT) as m:
                install_mocks(m, margin, valuation, bond)
                first = MV.sync(db, "2026-12-10", lookback=10)
                self.assertEqual(first["start"], "2026-11-13")
                self.assertTrue(fact_payload(db, "2026-11-27", "margin_balance"))
                self.assertTrue(fact_payload(db, "2026-11-27", "index_valuation"))
                daily = MV.sync(db, "2026-12-10", lookback=10)
                self.assertEqual(daily["start"], "2026-11-30")
                self.assertEqual(daily["margin"]["written"], 0)
                self.assertEqual(daily["valuation"]["written"], 0)
                # 删掉 11-27,模拟历史空洞;日常 sync 仍应从最早缺口补回。
                with sqlite3.connect(db) as conn:
                    conn.execute("DELETE FROM vra_review_close WHERE trade_date='2026-11-27'")
                repaired = MV.sync(db, "2026-12-10", lookback=10)
                self.assertEqual(repaired["start"], "2026-11-27")
                self.assertTrue(fact_payload(db, "2026-11-27", "margin_balance"))

            # 长期停机:先只归档到 11-20,再恢复全窗口,应自动从 11-20 续起。
            with tempfile.TemporaryDirectory() as d2:
                db2, days2 = calendar_fixture(Path(d2))
                cut = [d for d in days2 if d <= "2026-11-20"]
                with mock.patch.multiple(MV, fetch_margin=mock.DEFAULT, fetch_valuation=mock.DEFAULT,
                                         fetch_treasury_10y=mock.DEFAULT) as m:
                    install_mocks(m, synthetic_margin(cut), synthetic_valuation(cut), synthetic_bond(cut))
                    MV.sync(db2, "2026-11-20", lookback=10)
                    install_mocks(m, synthetic_margin(days2), synthetic_valuation(days2), synthetic_bond(days2))
                    resumed = MV.sync(db2, "2026-12-10", lookback=10)
                self.assertEqual(resumed["start"], "2026-11-20")
                self.assertTrue(fact_payload(db2, "2026-11-27", "margin_balance"))

    def test_repeated_same_day_write_is_noop_and_value_revision_stable(self):
        with tempfile.TemporaryDirectory() as d:
            db = db_fixture(Path(d))
            with mock.patch.multiple(MV, fetch_margin=mock.DEFAULT, fetch_valuation=mock.DEFAULT,
                                     fetch_treasury_10y=mock.DEFAULT) as m:
                install_mocks(m, margin_rows(), valuation_rows(), [{"date": "2026-12-08", "treasury_10y_percent": 1.6}])
                MV.backfill(db, "2026-12-08", "2026-12-08")
                before = fact_payload(db, "2026-12-08", "index_valuation")
                again = MV.backfill(db, "2026-12-08", "2026-12-08")
            after = fact_payload(db, "2026-12-08", "index_valuation")
            self.assertEqual(again["valuation"]["written"], 0)
            self.assertEqual(before["revision"], after["revision"])
            self.assertEqual(before["metrics"]["pe_total"]["revision"], after["metrics"]["pe_total"]["revision"])

    def test_legacy_mixed_provenance_failure_and_same_value_recovery(self):
        with tempfile.TemporaryDirectory() as d:
            db = db_fixture(Path(d))
            day = "2026-12-08"
            vref = {"raw_ref": "raw/csindex_valuation.xls", "url": MV.VALUATION_URL}
            bref = {"raw_ref": "raw/chinabond_curve.html", "url": "https://yield.chinabond.com.cn/old"}
            conn = MV._connect(db)
            legacy = {"date": day, "kind": MV.VALUATION_KIND, "schema": 1,
                      "pe_total": 13.1, "pe_calculation": 14.1, "dividend_yield_total_percent": 3.1,
                      "dividend_yield_calculation_percent": 2.7, "treasury_10y_percent": 1.5461,
                      "treasury_10y_date": day, "source": "csindex+chinabond",
                      "source_url": MV.VALUATION_URL, "source_refs": [vref, bref],
                      "fetched_at": "2026-12-10T22:00:00+08:00", "revision": 1}
            conn.execute("INSERT INTO vra_review_close VALUES(?,?,?)", (day, MV.VALUATION_KIND, json.dumps(legacy)))
            conn.commit(); conn.close()
            with mock.patch.multiple(MV, fetch_margin=mock.DEFAULT, fetch_valuation=mock.DEFAULT,
                                     fetch_treasury_10y=mock.DEFAULT) as m:
                changed = valuation_rows(); changed[1]["pe_total"] = 13.2
                install_mocks(m, margin_rows(), changed, TimeoutError("bond timeout"), valuation_refs=[vref])
                with mock.patch.object(MV, "_sh_now", return_value="2026-12-10T23:00:03+08:00"):
                    MV.backfill(db, day, day)
                    again = MV.backfill(db, day, day)
                self.assertEqual(again["valuation"]["written"], 0)
                p = fact_payload(db, day, MV.VALUATION_KIND)
                self.assertEqual(p["treasury_10y_percent"], 1.5461)
                self.assertEqual(p["metrics"]["treasury_10y_percent"]["source_refs"], [bref])
                self.assertEqual(p["treasury_source_url"], bref["url"])
                self.assertEqual(p["metrics"]["pe_total"]["source_refs"], [vref])
                self.assertEqual(p["metrics"]["treasury_10y_percent"]["revision"], 1)
                self.assertEqual(p["metrics"]["pe_total"]["revision"], 2)
                recovered_ref = {"raw_ref": "raw/chinabond_recovered.html"}
                install_mocks(m, margin_rows(), changed, [{"date": day, "treasury_10y_percent": 1.5461}],
                              valuation_refs=[vref], bond_refs=[recovered_ref], bond_stamp="2026-12-11T09:00:00+08:00")
                MV.backfill(db, day, day)
                recovered = fact_payload(db, day, MV.VALUATION_KIND)["metrics"]["treasury_10y_percent"]
                self.assertEqual(recovered["revision"], 1)
                self.assertEqual(recovered["state"], "observed")
                self.assertEqual(recovered["source_refs"], [recovered_ref])
                self.assertEqual(recovered["observed_at"], "2026-12-11T09:00:00+08:00")

    def test_missing_margin_row_is_not_source_failure_or_revision(self):
        with tempfile.TemporaryDirectory() as d:
            db = db_fixture(Path(d))
            day = "2026-12-08"
            rows = margin_rows()
            rows.append({**rows[-1], "date": "2026-12-09"})
            with mock.patch.multiple(MV, fetch_margin=mock.DEFAULT, fetch_valuation=mock.DEFAULT,
                                     fetch_treasury_10y=mock.DEFAULT) as m:
                install_mocks(m, rows, valuation_rows(), [], margin_refs=[{"raw_ref": "raw/old"}])
                MV.backfill(db, day, day)
                install_mocks(m, [r for r in rows if r["date"] != day], valuation_rows(), [],
                              margin_refs=[{"raw_ref": "raw/missing_day"}])
                MV.backfill(db, day, day)
            p = fact_payload(db, day, MV.MARGIN_KIND)
            item = p["metrics"]["balance"]
            self.assertEqual(item["value"], 1010.0)
            self.assertEqual(item["revision"], 1)
            self.assertEqual(item["state"], "retained")
            self.assertEqual(item["last_attempt"]["state"], "missing_row")
            self.assertEqual(item["source_refs"], [{"raw_ref": "raw/old"}])
            self.assertEqual(item["last_attempt"]["source_refs"], [{"raw_ref": "raw/missing_day"}])

    def test_valuation_missing_row_does_not_block_independent_bond(self):
        with tempfile.TemporaryDirectory() as d:
            db = db_fixture(Path(d))
            day = "2026-12-08"
            rows = valuation_rows()
            rows.append({**rows[-1], "date": "2026-12-09"})
            with mock.patch.multiple(MV, fetch_margin=mock.DEFAULT, fetch_valuation=mock.DEFAULT,
                                     fetch_treasury_10y=mock.DEFAULT) as m:
                install_mocks(m, margin_rows(), rows, [{"date": day, "treasury_10y_percent": 1.5461}])
                MV.backfill(db, day, day)
                install_mocks(m, margin_rows(), [r for r in rows if r["date"] != day],
                              [{"date": day, "treasury_10y_percent": 1.55}])
                MV.backfill(db, day, day)
                p = fact_payload(db, day, MV.VALUATION_KIND)
                self.assertEqual(p["pe_total"], 13.1)
                self.assertEqual(p["metrics"]["pe_total"]["last_attempt"]["state"], "missing_row")
                self.assertEqual(p["metrics"]["treasury_10y_percent"]["revision"], 2)
                self.assertEqual(p["treasury_10y_percent"], 1.55)
                install_mocks(m, margin_rows(), [], TimeoutError("bond timeout"),
                              margin_error=TimeoutError("margin timeout"), valuation_error=TimeoutError("CSI timeout"))
                r = MV.backfill(db, day, day)
            self.assertEqual(set(r["errors"]), {"margin", "valuation", "treasury_10y"})
            p = fact_payload(db, day, MV.VALUATION_KIND)
            self.assertEqual(p["pe_total"], 13.1)
            self.assertEqual(p["treasury_10y_percent"], 1.55)
            self.assertEqual(p["metrics"]["pe_total"]["last_attempt"]["state"], "failed")
            self.assertEqual(p["metrics"]["treasury_10y_percent"]["previous_value"], 1.5461)

    def test_margin_bootstrap_does_not_relabel_expired_valuation_window(self):
        with tempfile.TemporaryDirectory() as d:
            db, days = calendar_fixture(Path(d))
            old = days[0]
            with mock.patch.multiple(MV, fetch_margin=mock.DEFAULT, fetch_valuation=mock.DEFAULT,
                                     fetch_treasury_10y=mock.DEFAULT) as m:
                install_mocks(m, synthetic_margin(days), synthetic_valuation(days), synthetic_bond(days))
                MV.backfill(db, old, old)
                before = fact_payload(db, old, MV.VALUATION_KIND)
                install_mocks(m, synthetic_margin(days), synthetic_valuation(days[7:]), synthetic_bond(days[7:]))
                MV.sync(db, days[-1], lookback=10)
                self.assertEqual(fact_payload(db, old, MV.VALUATION_KIND), before)
                self.assertTrue(fact_payload(db, "2026-11-27", MV.MARGIN_KIND))

    def test_missing_calendar_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            db = db_fixture(tmp)
            with self.assertRaisesRegex(MV.FactError, "交易日"):
                MV.backfill(db, "2026-12-10", "2026-12-12")


class DisclosureGapRegressionTest(unittest.TestCase):
    def test_bond_fills_history_even_with_no_csi_archive_and_leaves_pe_unattempted(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = db_fixture(Path(tmp))
            day = "2026-12-07"
            with mock.patch.multiple(MV, fetch_margin=mock.DEFAULT, fetch_valuation=mock.DEFAULT,
                                     fetch_treasury_10y=mock.DEFAULT) as m:
                install_mocks(m, margin_rows(), [], synthetic_bond([day]), valuation_error=TimeoutError("CSI"))
                MV.backfill(db, day, day)
                fact = fact_payload(db, day, MV.VALUATION_KIND)
                self.assertEqual(fact["treasury_10y_percent"], 1.5)
                self.assertIsNone(fact["pe_total"])
                self.assertEqual(fact["metrics"]["pe_total"]["source_refs"], [])
                before = fact["metrics"]["pe_total"]
                MV.backfill(db, day, day)
                self.assertEqual(fact_payload(db, day, MV.VALUATION_KIND)["metrics"]["pe_total"], before)

    def test_existing_row_with_missing_field_triggers_sync_outside_daily_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, days = calendar_fixture(Path(tmp))
            day = "2026-11-27"
            bonds = synthetic_bond(days)
            valuations = synthetic_valuation(days)
            target = days.index(day)
            partial = [dict(row) for row in valuations]
            partial[target]["pe_calculation"] = None
            with mock.patch.multiple(MV, fetch_margin=mock.DEFAULT, fetch_valuation=mock.DEFAULT,
                                     fetch_treasury_10y=mock.DEFAULT) as m:
                install_mocks(m, synthetic_margin(days), partial, bonds)
                MV.sync(db, days[-1])
                self.assertIsNone(fact_payload(db, day, MV.VALUATION_KIND)["pe_calculation"])
                install_mocks(m, synthetic_margin(days), valuations, bonds)
                MV.sync(db, days[-1])
                self.assertEqual(fact_payload(db, day, MV.VALUATION_KIND)["pe_calculation"],
                                 valuations[target]["pe_calculation"])

    def test_checked_margin_pages_require_count_order_and_row_provenance(self):
        def page(days, count=3):
            return {"success": True, "code": 0, "result": {
                "count": count, "pages": (count + 1) // 2,
                "data": [{"DIM_DATE": day, "RZJME": 0} for day in days],
            }}

        first = page(["2014-12-03", "2014-12-02"]), [{"raw_ref": "raw/page1.json"}]
        second = page(["2014-12-01"]), [{"raw_ref": "raw/page2.json"}]
        first_day, last_day = "2014-12-01", "2014-12-03"
        result = MV._checked_margin_pages([first, second], first_day, last_day, 2)
        self.assertEqual(result.refs_for(first_day), second[1])
        self.assertEqual(result.rows[0]["rzjme"], 0)
        with self.assertRaisesRegex(MV.FactError, "未取全"):
            MV._checked_margin_pages([first], first_day, last_day, 2)
        with self.assertRaisesRegex(MV.FactError, "错日、重复"):
            MV._checked_margin_pages([first, (page(["2014-12-02"]), [])], first_day, last_day, 2)
        with self.assertRaisesRegex(MV.FactError, "记录数或总页数"):
            MV._checked_margin_pages([first, (page(["2014-12-01"], count=4), [])], first_day, last_day, 2)

    def test_invalid_margin_identity_is_not_published_as_a_value(self):
        row = {**margin_rows()[-1], "rzrqye": 2000}
        values, states, errors = MV._margin_data(row, None, 1)
        self.assertIsNone(values["balance"])
        self.assertEqual(states["balance"], "failed")
        self.assertIn("balance_identity", errors["balance"])
        self.assertEqual(values["financing_buy"], row["rzmre"])

    def test_csindex_perf_history_and_never_overwrites_xls(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            db = tmp / "market.sqlite"
            conn = sqlite3.connect(db)
            conn.executescript("""
                CREATE TABLE calendar_day(calendar_code TEXT, day TEXT, session TEXT);
                CREATE TABLE vra_review_close(trade_date TEXT, kind TEXT, payload TEXT, PRIMARY KEY(trade_date, kind));
                INSERT INTO calendar_day VALUES
                  ('SSE','2024-12-30','full'),
                  ('SSE','2024-12-31','full');
            """)
            # Seed 2024-12-31 with official XLS values: perf backfill MUST NOT touch or overwrite it!
            xls_payload = {
                "schema": 2, "kind": MV.VALUATION_KIND, "date": "2024-12-31",
                "pe_total": 13.79, "pe_calculation": 15.12,
                "dividend_yield_total_percent": 2.68, "dividend_yield_calculation_percent": 3.00,
                "treasury_10y_percent": 1.68, "treasury_10y_date": "2024-12-31",
                "metric_states": {"pe_total": "observed"}, "metrics": {}, "source_refs": [],
            }
            conn.execute("INSERT INTO vra_review_close VALUES('2024-12-31', ?, ?)",
                         (MV.VALUATION_KIND, json.dumps(xls_payload)))
            conn.commit()
            conn.close()

            http_calls = 0

            def fake_http(url: str) -> bytes:
                nonlocal http_calls
                http_calls += 1
                if "indexCode=000300" in url:
                    data = [
                        {"tradeDate": "20231229", "indexCode": "000300", "close": 3431.11, "peg": 11.20},
                        {"tradeDate": "20241230", "indexCode": "000300", "close": 3981.03, "peg": 13.10},
                        {"tradeDate": "20241231", "indexCode": "000300", "close": 3934.91, "peg": 12.95},
                    ]
                else:
                    # H00300 grows 2.5% faster than 000300 over 1Y => implied DY = 2.5%
                    data = [
                        {"tradeDate": "20231229", "indexCode": "H00300", "close": 5000.0, "peg": 11.20},
                        {"tradeDate": "20241230", "indexCode": "H00300", "close": 5000.0 * (3981.03 / 3431.11) * 1.025, "peg": 13.10},
                        {"tradeDate": "20241231", "indexCode": "H00300", "close": 5000.0 * (3934.91 / 3431.11) * 1.025, "peg": 12.95},
                    ]
                return json.dumps({"code": "200", "msg": "success", "data": data}).encode("utf-8")

            r1 = MV.backfill_csindex_perf(db, "2024-12-30", "2024-12-31", http_get=fake_http)
            self.assertEqual(r1["missing"], 1)  # Only 2024-12-30 was missing
            self.assertEqual(r1["written"], 1)
            self.assertGreater(http_calls, 0)

            p30 = fact_payload(db, "2024-12-30", MV.VALUATION_KIND)
            self.assertEqual(p30["pe_perf_ttm"], 13.10)
            self.assertAlmostEqual(p30["dividend_yield_tri_1y_percent"], 2.5, places=3)
            self.assertIsNone(p30["pe_total"])
            self.assertEqual(p30["metric_states"]["pe_perf_ttm"], "observed")
            self.assertTrue(len(p30["source_refs"]) >= 1)

            # 2024-12-31 XLS values strictly untouched
            p31 = fact_payload(db, "2024-12-31", MV.VALUATION_KIND)
            self.assertEqual(p31["pe_total"], 13.79)
            self.assertEqual(p31["dividend_yield_total_percent"], 2.68)
            self.assertNotIn("pe_perf_ttm", p31)

            # Second run -> 0 missing, 0 HTTP fetches
            before_calls = http_calls
            r2 = MV.backfill_csindex_perf(db, "2024-12-30", "2024-12-31", http_get=fake_http)
            self.assertTrue(r2["skipped"])
            self.assertEqual(r2["missing"], 0)
            self.assertEqual(r2["fetches"], 0)
            self.assertEqual(http_calls, before_calls)


if __name__ == "__main__":
    unittest.main()

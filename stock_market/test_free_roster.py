"""Tests for the historical roster's publication and trading-state boundaries."""

from datetime import date
from io import BytesIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

import duckdb
import openpyxl

from . import free_roster_bse as bse
from .free_roster import CODE_CHANGES, PIT_QUERY, SCHEMA
from .free_roster_checks import shenzhen_securities
from .free_roster_industry import apply
from .free_roster_tdx import RECORD, canonical, iter_quotes
from .hs_breadth_source import SZSE_HEADER


class FreeRosterTest(unittest.TestCase):
    def test_shenzhen_distinguishes_trade_and_halt_and_rejects_wrong_day(self):
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.append(SZSE_HEADER)
        sheet.append(("2015-01-05", "000001", "平安银行", "9.00", "9.90", "1.20", "5.12"))
        sheet.append(("2015-01-05", "000002", "万科A", None, None, "0", "0"))
        sheet.append(("2015-01-05", "200002", "万科B", "2.20", "2.30", "1.20", "5.12"))
        output = BytesIO()
        book.save(output)
        book.close()

        parsed = shenzhen_securities(output.getvalue(), "2015-01-05")
        self.assertEqual(parsed, {
            "000001": (1, 990, 5_120_000, 900, 10.0, "平安银行"),
            "000002": (0, None, 0, None, None, "万科A"),
        })
        with self.assertRaises(ValueError):
            shenzhen_securities(output.getvalue(), "2015-01-06")

    def test_pit_uses_effective_security_code_and_no_future_snapshot(self):
        with duckdb.connect() as pit:
            pit.execute("""
                CREATE TABLE security_master(security_id VARCHAR, exchange VARCHAR, symbol VARCHAR,
                    list_date DATE, delist_date DATE);
                INSERT INTO security_master VALUES
                  ('CN:SSE:601360','SSE','601360','2012-01-16',NULL),
                  ('CN:SSE:600001','SSE','600001','2012-01-16',NULL),
                  ('CN:SSE:600002','SSE','600002','2012-01-16',NULL);
                CREATE TABLE bars(security_id VARCHAR, trade_date DATE, close DOUBLE, preclose DOUBLE,
                    amount DOUBLE, volume BIGINT, pctChg DOUBLE, isST INTEGER, tradestatus INTEGER,
                    adjustflag VARCHAR);
                INSERT INTO bars VALUES
                  ('CN:SSE:601360','2018-02-27',1.20,1.10,1000,10,9.09,0,1,'3'),
                  ('CN:SSE:601360','2018-02-28',1.30,1.20,1000,10,8.33,0,1,'3'),
                  ('CN:SSE:600001','2018-02-27',NULL,NULL,NULL,NULL,0,0,0,'3');
                CREATE TABLE industry(security_id VARCHAR, snap_date DATE, industry VARCHAR);
                INSERT INTO industry VALUES
                  ('CN:SSE:601360','2018-02-26','C34通用设备制造业'),
                  ('CN:SSE:601360','2018-03-01','I64互联网和相关服务');
                CREATE TABLE amendments(old_symbol VARCHAR, new_symbol VARCHAR, effective_day DATE);
            """)
            pit.executemany("INSERT INTO amendments VALUES(?,?,?)", (change[:3] for change in CODE_CHANGES))
            rows = pit.execute(PIT_QUERY, [[date(2018, 2, 27), date(2018, 2, 28)]]).fetchall()

        by_date_symbol = {(r[0], r[1]): r for r in rows}
        old = by_date_symbol[("2018-02-27", "sh601313")]
        new = by_date_symbol[("2018-02-28", "sh601360")]
        self.assertEqual(old[3], "C34通用设备制造业")
        self.assertEqual(new[3], old[3])
        self.assertEqual(old[12], new[12])
        self.assertEqual(by_date_symbol[("2018-02-27", "sh600001")][5], 0)
        self.assertIsNone(by_date_symbol[("2018-02-27", "sh600002")][5])

    def test_bse_codes_use_old_identifier_and_only_prove_no_trade_on_verified_days(self):
        members = {"920799": ("2020-07-27", None), "920002": ("2024-05-30", None)}
        aliases = {"920799": ("830799", "2020-07-27")}
        bars = {"920799": {}, "920002": {"2024-05-30": (None, 6798, 30_000_000, 2074)}}
        unverified = {row[1]: row for row in bse.rows("2024-05-30", members, aliases, bars, False)}
        verified = {row[1]: row for row in bse.rows("2024-05-30", members, aliases, bars, True)}
        self.assertIsNone(unverified["bj830799"][5])
        self.assertEqual(verified["bj830799"][5], 0)
        self.assertEqual(verified["bj830799"][12], "bj920799")
        self.assertEqual(verified["bj920002"][5], 1)

    def test_tdx_day_archive_reads_windows_member_names_and_dated_code_changes(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)/"hsjday.zip"
            with ZipFile(path, "w") as archive:
                archive.writestr(r"sh\lday\sh601360.day", RECORD.pack(
                    20150217, 940, 1000, 900, 990, 42_000.0, 10_000, 0) + RECORD.pack(
                    20150225, 990, 990, 990, 990, 0.0, 0, 0))
                archive.writestr(r"bj\lday\bj899050.day", RECORD.pack(
                    20150217, 940, 1000, 900, 990, 42_000.0, 10_000, 0))
            bar, = iter_quotes(path, "SSE_A", 20150217, 20150225)
            self.assertEqual(tuple(bar), (20150217, "sh601360", 940, 1000, 900, 990, 4_200_000, 10_000))
            self.assertEqual(list(iter_quotes(path, "BSE_TOTAL", 20150217, 20150225)), [])
            changes = {"sh601360": ("sh601313", "sh601360", 20180228)}
            self.assertEqual(canonical(bar.raw_symbol, bar.day, changes), "sh601313")

    def test_industry_uses_publication_before_market_session(self):
        with sqlite3.connect(":memory:") as db:
            db.executescript(SCHEMA)
            for day in ("2024-02-08", "2024-02-19"):
                db.execute("""
                    INSERT INTO roster (trade_date,symbol,scope_id,list_date,raw_symbol)
                    VALUES (?,'bj830799','BSE_TOTAL','2021-11-15','bj920799')
                """, (day,))
                db.execute("""
                    INSERT INTO coverage VALUES (?, 'BSE_TOTAL', 1, 'test', 1, 0, 0, 1, 0, 0, 0,
                        NULL, NULL, NULL, NULL, 0, 0, 0, 0, NULL, NULL, NULL)
                """, (day,))
            refs = (("https://example.com/notice", "notice.js", "a"*64),
                    ("https://example.com/industry", "industry.pdf", "b"*64))
            filled = apply(db, {"2024-02-08": ({"830799": ("I65软件和信息技术服务业", "艾融软件")}, refs)})
            self.assertEqual(filled, 1)
            self.assertEqual(db.execute("""
                SELECT trade_date,industry_as_of FROM roster ORDER BY trade_date
            """).fetchall(), [("2024-02-08", None), ("2024-02-19", "2024-02-08")])


if __name__ == "__main__":
    unittest.main()

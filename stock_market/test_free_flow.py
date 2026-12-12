from contextlib import closing
from hashlib import sha256
import io
from pathlib import Path
import sqlite3
import tempfile
from unittest import TestCase
from unittest.mock import patch

from . import free_flow
from . import free_observations as obs
from . import objects
from .free_breadth import counts
from .free_sina_stage import SCHEMA as FEED, DAILY_INSERT
from .free_roster import SCHEMA as MEMBERS
from .delisting_evidence import reconcile
from .money_flow import ensure_stock_table, METRICS
from .pipeline import connect_db, snapshot
from .pit_snapshot import RELEASE_SHA
from .sources import Snapshot


def _setup_scheme2_env(
    root: Path,
    day: str,
    scopes: list[str],
    stocks: list[tuple[str, str, int, int, int, float | None, int | None, int, int, int, int, int]],
    official_turnover: dict[str, int],
    bounds: list[tuple[str, str, int, int]],
):
    """Build a synthetic isolated market, stage, and roster for Scheme 2 tests.

    Each stock tuple:
      (symbol, scope_id, traded, close_minor, amount_minor, return_pct,
       sina_trade_minor, super_net, large_net, small_net, retail_net, total_amount)
      If sina_trade_minor is None, omit the Sina daily row (absent).
    """
    market = root / 'data/market.sqlite'
    stage = root / 'stage.sqlite'
    roster = root / 'roster.sqlite'
    history = root / 'free-history.sqlite'
    market.parent.mkdir(parents=True, exist_ok=True)
    digest = sha256(b'raw-sina-page').hexdigest()
    raw_path = f'data/raw/Sina-moneyflow/{digest}.raw'
    with closing(objects.writer(root)) as store, store:
        objects.put(store, raw_path, b'raw-sina-page')
    exchanges = {'SSE_A': 'SSE', 'SZSE_A': 'SZSE', 'BSE_TOTAL': 'BSE'}
    with closing(connect_db(market)) as mdb, mdb:
        ensure_stock_table(mdb)
        mdb.execute('CREATE TABLE IF NOT EXISTS market_money_flow_daily (trade_date TEXT,dimension TEXT,scope_id TEXT,'
                    'stock_count INTEGER,traded_count INTEGER,' + ','.join(c+' INTEGER' for c in METRICS)
                    + ',PRIMARY KEY(trade_date,dimension,scope_id)) WITHOUT ROWID')
        mdb.execute('''CREATE TABLE IF NOT EXISTS sina_flow_quality (
            trade_date TEXT, scope_id TEXT, traded_count INTEGER NOT NULL,
            price_differences INTEGER NOT NULL, tencent_compared INTEGER NOT NULL,
            tencent_differences INTEGER NOT NULL, same_day_sides INTEGER NOT NULL,
            side_amount_differences INTEGER NOT NULL, valuation_snapshot_id INTEGER NOT NULL REFERENCES source_snapshot,
            source_through TEXT NOT NULL, PRIMARY KEY(trade_date,scope_id)) WITHOUT ROWID''')
        for sc in scopes:
            mdb.execute(
                "INSERT OR IGNORE INTO market_scope VALUES(?,?,'test','a_shares','2014-01-01',NULL,'test')",
                (sc, exchanges[sc]),
            )
            listed_n = sum(1 for row in stocks if row[1] == sc)
            sid = snapshot(mdb, Snapshot('exchange-daily', f'https://ex.test/{sc}/{day}', raw_path, digest, '2025-01-01T00:00:00Z'))
            mdb.execute(
                "INSERT INTO calendar_day(calendar_code,day,session,snapshot_id) VALUES(?,?,'full',?)",
                (exchanges[sc], day, sid),
            )
            mdb.execute(
                "INSERT INTO market_daily(trade_date,scope_id,metric,value,status,snapshot_id) VALUES(?,?,'listed_count',?,'observed',?)",
                (day, sc, listed_n, sid),
            )
        for row in stocks:
            sym = row[0]
            snapshot(mdb, Snapshot('Sina-moneyflow', f'https://sina.test/{sym}', raw_path, digest, '2025-01-01T00:00:00Z'))
    with closing(sqlite3.connect(stage)) as sdb, sdb:
        sdb.executescript(FEED)
        for row in stocks:
            sym, _, _, _, _, _, s_trade, s_net, l_net, sm_net, r_net, s_amt = row
            if s_trade is None:
                continue
            sdb.execute(
                "INSERT OR IGNORE INTO sina_raw(sha256,raw_symbol,provider,url,path,fetched_at) VALUES(?,?,'Sina-moneyflow',?,?,'2025-01-01T00:00:00Z')",
                (digest, sym, f'https://sina.test/{sym}', raw_path),
            )
            net = s_net + l_net + sm_net + r_net
            sdb.execute(
                DAILY_INSERT,
                (day, sym, sym, digest, None, s_trade, net, s_net, l_net, sm_net, r_net, s_amt, 0, 0, 0),
            )
    with closing(sqlite3.connect(roster)) as rdb, rdb:
        rdb.executescript(MEMBERS)
        for row in stocks:
            sym, sc, traded, close_m, amt_m, ret_pct, *_ = row
            rdb.execute(
                """INSERT INTO roster(trade_date,symbol,scope_id,industry,return_pct,traded,
                   close_minor,amount_minor,prior_close_minor,industry_as_of,list_date,is_st,raw_symbol,security_name)
                   VALUES(?,?,?,'银行',?,?,?,?,?,'2015-01-01','2014-01-01',0,?,'测试股')""",
                (day, sym, sc, ret_pct if traded else None, traded,
                 close_m if traded else None, amt_m if traded else 0, close_m if traded else None, sym),
            )
        for sc in scopes:
            sc_rows = [r for r in stocks if r[1] == sc]
            listed_n = len(sc_rows)
            traded_n = sum(1 for r in sc_rows if r[2] == 1)
            susp_n = listed_n - traded_n
            turn_m = sum(r[4] for r in sc_rows if r[2] == 1)
            rdb.execute(
                """INSERT INTO coverage VALUES(?,?,1,'exact',?,?,?,0,?,?,?, ?,?,?,NULL, 0,0,0,0, NULL,NULL,NULL)""",
                (day, sc, listed_n, traded_n, susp_n, listed_n, traded_n, turn_m,
                 listed_n, traded_n, official_turnover[sc]),
            )
            rdb.execute(
                "INSERT INTO evidence VALUES(?,?,'security_master_bars_industry','https://pit.test','data/raw/breadth/ashare_pit.duckdb',?)",
                (day, sc, RELEASE_SHA),
            )
    obs.build(history, market, stage, roster, archive_root=root, bounds=bounds)
    return market, roster, history


class FreeHistoryTest(TestCase):
    def test_missing_zero_and_conflicting_observations(self):
        day = '2015-01-05'
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript(obs.SCHEMA)
            db.execute("ATTACH ':memory:' AS feed")
            db.execute("ATTACH ':memory:' AS members")
            db.executescript(FEED.replace('CREATE TABLE IF NOT EXISTS ', 'CREATE TABLE IF NOT EXISTS feed.'))
            db.executescript(MEMBERS.replace('CREATE TABLE ', 'CREATE TABLE members.'))
            db.execute("CREATE TABLE page(digest,symbol,sid)")
            for i in range(6):
                sym=f'sh60000{i}'
                db.execute("""INSERT INTO members.roster(trade_date,symbol,scope_id,traded,close_minor,
                  amount_minor,list_date,raw_symbol) VALUES(?,?,'SSE_A',?,500,100,?,?)""",
                  (day,sym,int(i<4),day,sym))
                if i==1:
                    continue
                db.execute("INSERT INTO page VALUES('abc',?,1)",(sym,))
                total=0 if i in (2,4) else 100
                db.execute(DAILY_INSERT.replace('INTO sina_daily','INTO feed.sina_daily'),
                    (day,sym,sym,'abc',None,501 if i==3 else 500,0,0,0,0,0,total,0,0,0))
            db.execute(obs.LOAD,(day,day))
            self.assertEqual([r[0] for r in db.execute('select status from history order by symbol')],
                ['matched','absent','empty_trade','price_difference','suspended','halt_conflict'])
            self.assertEqual(db.execute('select symbol,net_minor from observed_ranks').fetchall(),[('sh600000',0)])

    def test_scheme2_in_range_price_difference_publishes_and_idempotent_replay(self):
        day = '2020-06-01'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # sh600001 has price_difference (1005 != 1000) within [990, 1020]; turnover diff = +2.5% (<= 3%)
            # sz000001 is matched; sz000002 is suspended
            stocks = [
                ('sh600001', 'SSE_A', 1, 1000, 100_000, 2.5, 1005, 1000, 0, 0, 0, 102_500),
                ('sz000001', 'SZSE_A', 1, 2000, 200_000, -1.25, 2000, -500, 0, 0, 0, 196_000),
                ('sz000002', 'SZSE_A', 0, 0, 0, None, None, 0, 0, 0, 0, 0),
            ]
            bounds = [
                (day, 'sh600001', 990, 1020),
                (day, 'sz000001', 1950, 2050),
            ]
            market, roster, history = _setup_scheme2_env(
                root, day, ['SSE_A', 'SZSE_A'], stocks,
                {'SSE_A': 100_000, 'SZSE_A': 200_000}, bounds,
            )
            with closing(sqlite3.connect(history)) as hdb:
                rows = {r[0]: r[1:] for r in hdb.execute(
                    "SELECT scope_id, ready, matched, price_differences, price_out_of_range, exceptions FROM reconciliation"
                )}
                self.assertEqual(rows['SSE_A'], (1, 0, 1, 0, 1))
                self.assertEqual(rows['SZSE_A'], (1, 1, 0, 0, 0))
            with patch('stock_market.pit_snapshot.verify'):
                res1 = free_flow.publish(root, history, roster, day, day, io.StringIO())
                self.assertEqual(res1['published'], 1)
                self.assertEqual(res1['traded'], 2)
                # Second identical replay must write 0 new rows
                with closing(sqlite3.connect(market)) as mdb:
                    before_stock = mdb.execute("SELECT count(*) FROM stock_money_flow_daily").fetchone()[0]
                    before_market = mdb.execute("SELECT count(*) FROM market_money_flow_daily").fetchone()[0]
                    before_qual = mdb.execute("SELECT count(*) FROM sina_flow_quality").fetchone()[0]
                res2 = free_flow.publish(root, history, roster, day, day, io.StringIO())
                self.assertEqual(res2['existing'], 1)
                self.assertEqual(res2['published'], 0)
                with closing(sqlite3.connect(market)) as mdb:
                    self.assertEqual(mdb.execute("SELECT count(*) FROM stock_money_flow_daily").fetchone()[0], before_stock)
                    self.assertEqual(mdb.execute("SELECT count(*) FROM market_money_flow_daily").fetchone()[0], before_market)
                    self.assertEqual(mdb.execute("SELECT count(*) FROM sina_flow_quality").fetchone()[0], before_qual)
                    # Independent return_pct preserved; Sina amounts unmodified
                    sh_row = mdb.execute(
                        "SELECT return_pct, super_amount_minor, net_minor FROM stock_money_flow_daily WHERE symbol='sh600001'"
                    ).fetchone()
                    self.assertEqual(sh_row, (2.5, 102_500, 1000))
                    # sina_flow_quality records exact price_differences
                    qual = {r[0]: (r[1], r[2]) for r in mdb.execute(
                        "SELECT scope_id, traded_count, price_differences FROM sina_flow_quality WHERE trade_date=?", (day,)
                    )}
                    self.assertEqual(qual, {'SSE_A': (1, 1), 'SZSE_A': (1, 0), 'ALL_A': (2, 1)})

    def test_scheme2_price_out_of_range_blocks_publication(self):
        day = '2021-12-31'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # trade_minor=1050 > high_minor=1020 -> price_out_of_range -> ready=0
            stocks = [
                ('sh600001', 'SSE_A', 1, 1000, 100_000, 1.0, 1050, 1000, 0, 0, 0, 100_000),
            ]
            bounds = [(day, 'sh600001', 990, 1020)]
            market, roster, history = _setup_scheme2_env(
                root, day, ['SSE_A'], stocks, {'SSE_A': 100_000}, bounds,
            )
            with closing(sqlite3.connect(history)) as hdb:
                self.assertEqual(hdb.execute("SELECT status FROM history WHERE symbol='sh600001'").fetchone()[0], 'price_out_of_range')
                self.assertEqual(hdb.execute("SELECT ready, price_out_of_range FROM reconciliation").fetchone(), (0, 1))
            with patch('stock_market.pit_snapshot.verify'):
                res = free_flow.publish(root, history, roster, day, day, io.StringIO())
                self.assertEqual(res['incomplete'], 1)
                self.assertEqual(res['published'], 0)

    def test_scheme2_sse_szse_turnover_over_3pct_blocks_publication(self):
        for observed in (103_100, 96_900):  # +3.1% and -3.1% vs 100_000
            day = '2020-06-02'
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                stocks = [
                    ('sh600001', 'SSE_A', 1, 1000, 100_000, 1.0, 1000, 1000, 0, 0, 0, observed),
                ]
                bounds = [(day, 'sh600001', 990, 1010)]
                _, roster, history = _setup_scheme2_env(
                    root, day, ['SSE_A'], stocks, {'SSE_A': 100_000}, bounds,
                )
                with closing(sqlite3.connect(history)) as hdb:
                    self.assertEqual(hdb.execute("SELECT ready FROM reconciliation").fetchone()[0], 0)
                with patch('stock_market.pit_snapshot.verify'):
                    res = free_flow.publish(root, history, roster, day, day, io.StringIO())
                    self.assertEqual(res['incomplete'], 1)
                    self.assertEqual(res['published'], 0)

    def test_scheme2_bse_turnover_deviation_allowed_but_hard_exceptions_block(self):
        day = '2023-06-01'
        # Case 1: BSE turnover +40% with 100% coverage & in-range prices -> ready=1
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stocks = [
                ('sh600001', 'SSE_A', 1, 1000, 100_000, 1.0, 1000, 100, 0, 0, 0, 100_000),
                ('bj430047', 'BSE_TOTAL', 1, 1000, 100_000, 3.0, 1005, 500, 0, 0, 0, 140_000),
            ]
            bounds = [(day, 'sh600001', 990, 1010), (day, 'bj430047', 980, 1020)]
            market, roster, history = _setup_scheme2_env(
                root, day, ['SSE_A', 'BSE_TOTAL'], stocks, {'SSE_A': 100_000, 'BSE_TOTAL': 100_000}, bounds,
            )
            with closing(sqlite3.connect(history)) as hdb:
                self.assertEqual(
                    hdb.execute(
                        "SELECT ready, observed_minor, official_turnover_minor, independently_traded_minor FROM reconciliation WHERE scope_id='BSE_TOTAL'"
                    ).fetchone(),
                    (1, 140_000, 100_000, 100_000),
                )
            with patch('stock_market.pit_snapshot.verify'):
                res = free_flow.publish(root, history, roster, day, day, io.StringIO())
                self.assertEqual(res['published'], 1)
                with closing(sqlite3.connect(market)) as mdb:
                    cov = mdb.execute(
                        "SELECT ready, observed_minor, official_turnover_minor, independently_traded_minor FROM free_flow_coverage WHERE scope_id='BSE_TOTAL'"
                    ).fetchone()
                    self.assertEqual(cov, (1, 140_000, 100_000, 100_000))

        # Case 2: Missing BSE stock (absent) -> ready=0
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stocks = [
                ('bj430047', 'BSE_TOTAL', 1, 1000, 100_000, 3.0, 1000, 500, 0, 0, 0, 100_000),
                ('bj430090', 'BSE_TOTAL', 1, 1000, 100_000, 1.0, None, 0, 0, 0, 0, 0),
            ]
            bounds = [(day, 'bj430047', 980, 1020), (day, 'bj430090', 980, 1020)]
            _, _, history = _setup_scheme2_env(root, day, ['BSE_TOTAL'], stocks, {'BSE_TOTAL': 200_000}, bounds)
            with closing(sqlite3.connect(history)) as hdb:
                self.assertEqual(hdb.execute("SELECT ready, absent FROM reconciliation").fetchone(), (0, 1))

        # Case 3: BSE price_out_of_range -> ready=0
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stocks = [
                ('bj430047', 'BSE_TOTAL', 1, 1000, 100_000, 3.0, 950, 500, 0, 0, 0, 100_000),
            ]
            bounds = [(day, 'bj430047', 980, 1020)]
            _, _, history = _setup_scheme2_env(root, day, ['BSE_TOTAL'], stocks, {'BSE_TOTAL': 100_000}, bounds)
            with closing(sqlite3.connect(history)) as hdb:
                self.assertEqual(hdb.execute("SELECT ready, price_out_of_range FROM reconciliation").fetchone(), (0, 1))

        # Case 4: BSE invalid_amounts (abs(super_net) > super_amount + 1) -> build raises ValueError
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stocks = [
                ('bj430047', 'BSE_TOTAL', 1, 1000, 100_000, 3.0, 1000, 200_000, 0, 0, 0, 100_000),
            ]
            bounds = [(day, 'bj430047', 980, 1020)]
            with self.assertRaises(ValueError):
                _setup_scheme2_env(root, day, ['BSE_TOTAL'], stocks, {'BSE_TOTAL': 100_000}, bounds)

    def test_suspension_and_direction_checks(self):
        records={'000001':(1,500,100,499,.2,'平安银行'),'000002':(0,None,0,None,None,'万科A')}
        expected={'sz000001':(True,.2),'sz000002':(False,None)}
        prices={'000001.SZ':{'CLOSE_PRICE':5}}
        result=counts('2026-12-08',records,expected,prices,2,100)
        self.assertEqual((result['suspended_count'],result['up_count'],result['flat_count']),(1,1,0))
        for value in [(True,-.2),(False,None)]:
            with self.assertRaises(ValueError):
                counts('2026-12-08',records,{**expected,'sz000001':value},prices,2,100)

    def test_no_general_listing_tolerance(self):
        self.assertIsNone(reconcile(None,None,'2025-07-25',{'sh600000'},1))
        for day,count in [('2025-07-25',3),('2025-07-24',2)]:
            with self.assertRaises(ValueError):
                reconcile(None,None,day,{'sh600000'},count)

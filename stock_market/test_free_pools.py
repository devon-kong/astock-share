from datetime import date

import duckdb
import pytest

from stock_market.free_pools import replay
from stock_market.free_pools_dabanke import parse_close


def test_replay_distinguishes_price_touches_streaks_and_unavailable_days():
    with duckdb.connect() as db:
        db.execute("ATTACH ':memory:' AS pit")
        db.execute("CREATE TABLE pit.trade_calendar (calendar_date DATE, is_trading_day INTEGER)")
        db.execute("""
            INSERT INTO pit.trade_calendar VALUES
              ('2014-12-31', 1), ('2015-01-05', 1), ('2015-01-06', 1)
        """)
        db.execute("""
            CREATE TABLE pit.security_master (security_id VARCHAR, symbol VARCHAR, exchange VARCHAR,
                                              list_date DATE, delist_date DATE);
            INSERT INTO pit.security_master VALUES
              ('CN:SSE:600000', '600000', 'SSE', '1999-01-01', NULL),
              ('CN:SZSE:000001', '000001', 'SZSE', '1999-01-01', NULL),
              ('CN:SZSE:000002', '000002', 'SZSE', '1999-01-01', NULL),
              ('CN:SZSE:000003', '000003', 'SZSE', '2015-01-05', NULL);
            CREATE TABLE pit.bars (security_id VARCHAR, trade_date DATE, adjustflag VARCHAR,
                                   tradestatus INTEGER, isST INTEGER, volume BIGINT, amount DOUBLE,
                                   pctChg DOUBLE, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
                                   preclose DOUBLE);
            INSERT INTO pit.bars VALUES
              ('CN:SSE:600000','2014-12-31','3',1,0,200,2200,10,10.3,11,10.3,11,10),
              ('CN:SSE:600000','2015-01-05','3',1,0,200,2400,10,11.7,12.1,11.7,12.1,11),
              ('CN:SSE:600000','2015-01-06','3',1,0,200,2600,7.4380,13,13.31,13,13,12.1),
              ('CN:SZSE:000001','2015-01-05','3',1,1,200,2100,5,10.5,10.5,10.5,10.5,10),
              ('CN:SZSE:000002','2015-01-05','3',1,0,200,160,-20,.04,.05,.04,.04,.05),
              ('CN:SZSE:000002','2015-01-06','3',1,0,200,170,25,.05,.05,.05,.05,.04),
              ('CN:SZSE:000003','2015-01-05','3',1,0,200,80,44,14.4,14.4,14.4,14.4,10);
        """)
        sessions = [("2015-01-05", "2014-12-31"), ("2015-01-06", "2015-01-05"), ("2015-01-07", "2015-01-06")]
        listings = [(day, market, n) for day, _ in sessions for market, n in (("SSE", 1), ("SZSE", 3))]
        replay(db, sessions, listings)

        assert db.execute("""
            SELECT day, limit_up, limit_down, broken, highest_board FROM daily_pools ORDER BY day
        """).fetchall() == [
            (date(2015, 1, 5), 1, 1, 0, 2),
            (date(2015, 1, 6), 1, 0, 1, 1),
            (date(2015, 1, 7), None, None, None, None),
        ]
        assert db.execute("""
            SELECT symbol, upper_cent, lower_cent FROM pool_members WHERE day = '2015-01-05' ORDER BY symbol
        """).fetchall() == [("000002", 6, 4), ("600000", 1210, 990)]
        assert db.execute("""
            SELECT day, previous_board, advanced, return_pct
            FROM yesterday_members WHERE day >= '2015-01-06' ORDER BY day
        """).fetchall() == [(date(2015, 1, 6), 2, False, 7.438), (date(2015, 1, 7), 1, None, None)]
        assert db.execute("""
            SELECT promotion_rate, unresolved FROM promotion
            WHERE day = '2015-01-07' AND previous_board IS NULL
        """).fetchone() == (None, 1)


def dabanke_page() -> bytes:
    return """
    <h1 id="page-title">2026-12-11 连板梯队</h1>
    <section class="home-market-overview"><header>2026-12-11 收盘 更新时间：16:30</header></section>
    <section class="home-limit-up-ecosystem">
      <header><span>2026-12-11 · 短线池不含 ST</span></header>
      <article class="is-sealed"><strong>1/3只</strong></article>
      <article class="is-first-board"><strong>0/1只</strong></article>
      <article class="is-promotion"><strong>1/2只</strong></article>
      <article class="is-one-to-two"><strong>1/2只</strong></article>
      <article class="is-higher"><strong>0/0只</strong></article>
      <article class="is-height"><strong>2板</strong></article>
    </section>
    <section class="home-market-distribution">
      <div class="home-market-meta">2026-12-11 沪深京 A 股 · 含 ST 收盘数据</div>
      <div><span class="short-pool-bar-label">跌停</span><strong>12</strong></div>
    </section>
    <section class="ladder-view-tier">
      <header><h3>1进2</h3><p>晋级 1 / 2 只</p></header>
      <div class="stock-line status-success" data-symbol="000001.SZ"><span class="stock-change">+10.00%</span></div>
      <div class="stock-line status-opened" data-symbol="000002.SZ"><span class="stock-change">+4.10%</span></div>
    </section>
    <section class="ladder-view-tier">
      <header><h3>首板</h3><p>封住 0 / 1 只</p></header>
      <div class="stock-line status-failed" data-symbol="000003.SZ"><span class="stock-change">+2.70%</span></div>
    </section>
    """.encode()


def test_dabanke_first_board_failed_rows_are_touch_attempts():
    close = parse_close(dabanke_page(), "2026-12-11")
    assert (close["limit_up_non_st"], close["broken_non_st"], close["limit_down_all_with_st"]) == (1, 2, 12)
    assert (close["promotion_first_base"], close["promotion_first_promoted"], close["yesterday_returns"]) == (2, 1, 2)


def test_dabanke_rejects_an_incomplete_or_wrong_date_page():
    with pytest.raises(ValueError, match="requested date"):
        parse_close(dabanke_page(), "2026-12-10")
    with pytest.raises(ValueError, match="counters disagree"):
        parse_close(dabanke_page().replace(b"1/3", b"1/4"), "2026-12-11")

"""Replay a pinned public BaoStock daily archive in a standalone DuckDB.

The output is deliberately named for the archive's non-ST Shanghai/Shenzhen
scope.  It can be inspected independently of live Eastmoney facts.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from hashlib import file_digest
import os
from pathlib import Path
import sqlite3
import tempfile

import duckdb

from .breadth import BREADTH_RELEASE, RELEASE_SHA

START = "2015-01-01"
END = "2026-12-11"
SCOPE = "沪深 A 股普通涨跌幅，按日排除 ST、首日或前五日及超出模型价界的记录"
CODE_TRANSITIONS = (
    ("SZSE", "000022", "001872", "2018-12-26", True,
     "https://static.cninfo.com.cn/finalpage/2018-12-26/1205690369.PDF"),
    ("SZSE", "000043", "001914", "2019-12-16", True,
     "https://www.szse.cn/disclosure/notice/general/t20191211_572534.html"),
    ("SZSE", "300114", "302132", "2025-02-17", True,
     "https://disc.static.szse.cn/disc/disk03/finalpage/2025-02-15/cedb693a-f5ee-4463-9682-ea33d406b569.PDF"),
    ("SSE", "601313", "601360", "2018-02-28", False,
     "https://static.cninfo.com.cn/finalpage/2018-02-13/1204419027.PDF"),
)

# The IPO regimes take effect on the first listings of each registration
# system. The left join to session numbers also handles pre-archive listings.
CLASSIFY = """
CREATE TEMP TABLE classified AS
WITH cents AS (
    SELECT coalesce('CN:' || alias.exchange || ':' || alias.new_code, b.security_id) AS security_id,
           CASE WHEN b.trade_date < alias.start_date THEN alias.old_code ELSE m.symbol END AS symbol,
           m.exchange, b.trade_date AS day,
           current_session.seq, ipo.seq AS ipo_seq, m.list_date, m.delist_date,
           b.adjustflag, b.tradestatus, b.isST, b.volume, b.amount, b.pctChg,
           CASE WHEN m.exchange = 'SSE' AND left(m.symbol, 3) IN ('688', '689') THEN 5
                WHEN m.exchange = 'SZSE' AND left(m.symbol, 2) = '30' THEN
                     CASE WHEN m.list_date >= DATE '2020-08-24' THEN 5 ELSE 1 END
                WHEN m.list_date >= DATE '2023-04-10' THEN 5 ELSE 1 END AS ipo_exclusion,
           CASE WHEN m.exchange = 'SSE' AND left(m.symbol, 3) IN ('688', '689') THEN 20
                WHEN m.exchange = 'SZSE' AND m.symbol IN ('300216', '300156', '300090')
                        AND b.trade_date >= DATE '2020-08-24' THEN 10
                WHEN m.exchange = 'SZSE' AND left(m.symbol, 2) = '30'
                        AND b.trade_date >= DATE '2020-08-24' THEN 20
                ELSE 10 END AS rate_pct,
           try_cast(round(b.open * 100) AS INTEGER) AS open_cent,
           try_cast(round(b.high * 100) AS INTEGER) AS high_cent,
           try_cast(round(b.low * 100) AS INTEGER) AS low_cent,
           try_cast(round(b.close * 100) AS INTEGER) AS close_cent,
           try_cast(round(b.preclose * 100) AS INTEGER) AS prior_cent,
           greatest(abs(b.open * 100 - round(b.open * 100)),
                    abs(b.high * 100 - round(b.high * 100)),
                    abs(b.low * 100 - round(b.low * 100)),
                    abs(b.close * 100 - round(b.close * 100)),
                    abs(b.preclose * 100 - round(b.preclose * 100))) AS tick_error
    FROM pit.bars AS b
    LEFT JOIN pit.security_master AS m USING (security_id)
    JOIN historical_sessions AS current_session ON current_session.day = b.trade_date
    LEFT JOIN historical_sessions AS ipo ON ipo.day = m.list_date
    LEFT JOIN code_transitions AS alias
           ON m.exchange = alias.exchange AND m.symbol IN (alias.old_code, alias.new_code)
    WHERE alias.old_code IS NULL
       OR NOT alias.has_parallel_bars
       OR (b.trade_date < alias.start_date AND m.symbol = alias.old_code)
       OR (b.trade_date >= alias.start_date AND m.symbol = alias.new_code)
),
limits AS (
    SELECT *,
           greatest(prior_cent + 1, (prior_cent * (100 + rate_pct) + 50) // 100) AS upper_cent,
           greatest(1, least(prior_cent - 1, (prior_cent * (100 - rate_pct) + 50) // 100)) AS lower_cent
    FROM cents
)
SELECT security_id, symbol, exchange, day, seq, close_cent, high_cent, low_cent,
       prior_cent, upper_cent, lower_cent, pctChg, amount, tradestatus, isST,
       CASE
           WHEN exchange IS NULL OR list_date IS NULL OR day < list_date
                 OR day > delist_date THEN 'outside_master_interval'
           WHEN adjustflag IS DISTINCT FROM '3' THEN 'adjustment_unknown'
           WHEN tradestatus = 0 AND coalesce(volume, 0) = 0
                 AND coalesce(amount, 0) = 0 THEN 'suspended'
           WHEN tradestatus IS DISTINCT FROM 1 OR volume IS NULL OR volume <= 0
                 OR amount IS NULL OR NOT isfinite(amount) OR amount <= 0 THEN 'trade_state_unknown'
           WHEN isST IS DISTINCT FROM 0 AND isST IS DISTINCT FROM 1 THEN 'risk_state_unknown'
           WHEN isST = 1 THEN 'st'
           WHEN seq - ipo_seq < ipo_exclusion THEN 'ipo_window'
           WHEN close_cent IS NULL OR open_cent IS NULL OR high_cent IS NULL OR low_cent IS NULL
                 OR prior_cent IS NULL OR low_cent <= 0 OR prior_cent <= 0
                 OR tick_error > .000001 OR high_cent < greatest(close_cent, open_cent, low_cent)
                 OR low_cent > least(close_cent, open_cent) THEN 'price_invalid'
           WHEN high_cent > upper_cent OR low_cent < lower_cent THEN 'outside_standard_price_band'
           ELSE 'classified'
       END AS status
FROM limits
"""

POOL = """
CREATE TEMP TABLE calculated_pool AS
WITH members AS (
    SELECT *, close_cent = upper_cent AS upper_close, close_cent = lower_cent AS lower_close,
           high_cent = upper_cent AND close_cent < upper_cent AS opened_upper
    FROM classified
    WHERE status = 'classified'
), up_streak AS (
    SELECT security_id, day, seq,
           row_number() OVER (
               PARTITION BY security_id, seq - consecutive_index ORDER BY seq
           ) AS streak
    FROM (
        SELECT security_id, day, seq,
               row_number() OVER (PARTITION BY security_id ORDER BY seq) AS consecutive_index
        FROM members WHERE upper_close
    )
)
SELECT m.day, m.security_id, m.symbol, m.exchange,
       m.upper_close, m.lower_close, m.opened_upper, up_streak.streak,
       m.close_cent, m.high_cent, m.low_cent, m.prior_cent, m.upper_cent, m.lower_cent
FROM members m
LEFT JOIN up_streak USING (security_id, day, seq)
WHERE upper_close OR lower_close OR opened_upper
"""

# A separately labelled day table preserves both the archive values and the
# evidence for whether the coverage can be reconciled to the exchange counts.
AUDIT = """
CREATE TABLE daily_roster_audit AS
WITH observed AS (
    SELECT day, exchange, count(*) AS quotes, count(DISTINCT security_id) AS unique_quotes,
           count(*) FILTER (WHERE status = 'classified') AS comparable,
           count(*) FILTER (WHERE status = 'suspended') AS suspended,
           count(*) FILTER (WHERE status = 'st') AS st_excluded,
           count(*) FILTER (WHERE status = 'ipo_window') AS ipo_excluded,
           count(*) FILTER (WHERE status = 'outside_standard_price_band') AS price_band_excluded,
           count(*) FILTER (WHERE status = 'outside_master_interval') AS outside_master,
           count(*) FILTER (WHERE status IN ('adjustment_unknown', 'price_invalid',
                          'trade_state_unknown', 'risk_state_unknown')) AS invalid
    FROM classified GROUP BY day, exchange
)
SELECT c.day, c.exchange, c.listed AS official_listed, o.*
       EXCLUDE (day, exchange),
       CASE WHEN o.quotes IS NULL THEN 'daily_bars_unavailable'
            WHEN o.quotes <> o.unique_quotes THEN 'duplicate_bar_keys'
            WHEN o.invalid <> 0 OR o.outside_master <> 0 THEN 'price_status_or_listing_discrepancy'
            WHEN c.listed IS NULL THEN 'exchange_listed_count_unavailable'
            WHEN o.quotes <> c.listed THEN 'exchange_listed_count_discrepancy'
            ELSE 'count_reconciled'
       END AS result
FROM official_listings c
LEFT JOIN observed o USING (day, exchange)
ORDER BY c.day, c.exchange
"""

YESTERDAY = """
CREATE TABLE yesterday_members AS
SELECT official.day, p.day AS previous_day, p.security_id, p.symbol, p.exchange, p.streak AS previous_board,
       CASE WHEN today.status = 'classified' THEN (today.close_cent = today.upper_cent)
            WHEN today.status IN ('suspended', 'st', 'ipo_window') THEN false
            ELSE NULL END AS advanced,
       CASE WHEN today.tradestatus = 1 AND today.prior_cent > 0 AND today.close_cent > 0
                    AND isfinite(today.pctChg)
                    AND abs(today.pctChg - (today.close_cent - today.prior_cent) * 100.0 / today.prior_cent)
                        <= .00011
            THEN today.pctChg END AS return_pct,
       coalesce(today.status, 'daily_bar_unavailable') AS current_bar_status
FROM calculated_pool p
JOIN official_sessions official ON official.previous_day = p.day
LEFT JOIN classified today ON today.day = official.day AND today.security_id = p.security_id
WHERE p.upper_close
ORDER BY official.day, p.security_id
"""

SUMMARY = """
CREATE TABLE daily_pools AS
WITH classified_totals AS (
    SELECT day, count(*) FILTER (WHERE status = 'classified') AS comparable_count
    FROM classified GROUP BY day
), pools AS (
    SELECT day, count(*) FILTER (WHERE upper_close) AS limit_up,
           count(*) FILTER (WHERE lower_close) AS limit_down,
           count(*) FILTER (WHERE opened_upper) AS broken,
           coalesce(max(streak), 0) AS highest_board
    FROM pool_members GROUP BY day
), settled AS (
    SELECT day, count(*) AS yesterday_size, count(return_pct) AS returned_size,
           avg(return_pct) AS mean_return_pct, median(return_pct) AS median_return_pct,
           count(*) FILTER (WHERE return_pct <= -5) AS deep_loss5
    FROM yesterday_members GROUP BY day
), audit AS (
    SELECT day, bool_and(result = 'count_reconciled') AS exchange_counts_reconciled
    FROM daily_roster_audit GROUP BY day
)
SELECT o.day, o.previous_day, t.comparable_count, audit.exchange_counts_reconciled,
       CASE WHEN t.comparable_count > 0 THEN coalesce(p.limit_up, 0) END AS limit_up,
       CASE WHEN t.comparable_count > 0 THEN coalesce(p.limit_down, 0) END AS limit_down,
       CASE WHEN t.comparable_count > 0 THEN coalesce(p.broken, 0) END AS broken,
       CASE WHEN t.comparable_count > 0 THEN coalesce(p.highest_board, 0) END AS highest_board,
       p.broken / nullif(p.broken + p.limit_up, 0) AS broken_rate,
       CASE WHEN prior.comparable_count > 0 THEN coalesce(y.yesterday_size, 0) END AS yesterday_size,
       y.returned_size, y.mean_return_pct, y.median_return_pct,
       CASE WHEN y.returned_size > 0 THEN y.deep_loss5 END AS deep_loss5
FROM official_sessions o
LEFT JOIN classified_totals t ON t.day = o.day
LEFT JOIN classified_totals prior ON prior.day = o.previous_day
LEFT JOIN pools p ON p.day = o.day
LEFT JOIN settled y ON y.day = o.day
LEFT JOIN audit ON audit.day = o.day
ORDER BY o.day
"""


def official_calendar(database: Path) -> tuple[list[tuple[str, str | None]], list[tuple[str, str, int | None]]]:
    with closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)) as db:
        sessions = db.execute("""
            SELECT day, previous_day FROM (
                SELECT day, lag(day) OVER (ORDER BY day) AS previous_day FROM calendar_day
                WHERE calendar_code = 'SSE' AND session IN ('full', 'half')
            ) WHERE day BETWEEN ? AND ? ORDER BY day
        """, (START, END)).fetchall()
        listed = db.execute("""
            SELECT day, e.exchange, CASE
                WHEN e.exchange = 'SSE' AND s.provider = 'SSE' THEN m.value
                WHEN e.exchange = 'SZSE' AND s.provider IN ('SZSE', 'SZSE-day-xlsx') THEN m.value
            END
            FROM calendar_day c CROSS JOIN (SELECT 'SSE' AS exchange UNION ALL SELECT 'SZSE') e
            LEFT JOIN market_daily m ON m.trade_date = c.day
                   AND m.scope_id = e.exchange || '_A' AND m.metric = 'listed_count'
            LEFT JOIN source_snapshot s ON s.snapshot_id = m.snapshot_id
            WHERE c.calendar_code = 'SSE' AND c.session IN ('full', 'half')
                  AND c.day BETWEEN ? AND ?
            ORDER BY day, e.exchange
        """, (START, END)).fetchall()
    if not sessions:
        raise ValueError("Missing official Shanghai trading calendar")
    return sessions, listed


def replay(db: duckdb.DuckDBPyConnection, sessions: list[tuple[str, str | None]],
           listings: list[tuple[str, str, int | None]]) -> None:
    db.execute("CREATE TEMP TABLE official_sessions (day DATE PRIMARY KEY, previous_day DATE)")
    db.executemany("INSERT INTO official_sessions VALUES (?, ?)", sessions)
    db.execute("CREATE TEMP TABLE official_listings (day DATE, exchange VARCHAR, listed BIGINT, PRIMARY KEY(day, exchange))")
    db.executemany("INSERT INTO official_listings VALUES (?, ?, ?)", listings)
    db.execute("""
        CREATE TABLE code_transitions (exchange VARCHAR, old_code VARCHAR, new_code VARCHAR,
                                       start_date DATE, has_parallel_bars BOOLEAN, source_url VARCHAR)
    """)
    db.executemany("INSERT INTO code_transitions VALUES (?, ?, ?, ?, ?, ?)", CODE_TRANSITIONS)
    db.execute("""
        CREATE TEMP TABLE historical_sessions AS
        SELECT calendar_date AS day, row_number() OVER (ORDER BY calendar_date) AS seq
        FROM pit.trade_calendar WHERE is_trading_day = 1 AND calendar_date <= ?
    """, [END])
    mismatch = db.execute("""
        SELECT count(*) FROM official_sessions s
        FULL JOIN historical_sessions h ON s.day = h.day
        WHERE coalesce(s.day, h.day) BETWEEN ? AND (SELECT max(day) FROM historical_sessions)
          AND (s.day IS NULL OR h.day IS NULL)
    """, [START]).fetchone()
    if mismatch != (0,):
        raise ValueError(f"Archive and official trading calendars disagree: {mismatch}")
    db.execute(CLASSIFY)
    duplicate = db.execute("""
        SELECT day, security_id FROM classified GROUP BY day, security_id
        HAVING count(*) > 1 LIMIT 1
    """).fetchone()
    if duplicate is not None:
        raise ValueError(f"Duplicate archive bar: {duplicate}")
    db.execute(POOL)
    db.execute(AUDIT)
    db.execute("""
        CREATE TABLE excluded_price_evidence AS
        SELECT day, security_id, symbol, exchange, status, close_cent, high_cent, low_cent,
               prior_cent, upper_cent, lower_cent, tradestatus, isST
        FROM classified JOIN official_sessions USING (day)
        WHERE status NOT IN ('classified', 'suspended', 'st', 'ipo_window')
        ORDER BY day, symbol
    """)
    db.execute("""
        CREATE TABLE pool_members AS
        SELECT p.* FROM calculated_pool p JOIN official_sessions USING (day)
        ORDER BY day, security_id
    """)
    db.execute(YESTERDAY)
    db.execute("""
        CREATE TABLE promotion AS
        SELECT day, previous_board, count(*) AS cohort_size,
               count(*) FILTER (WHERE advanced IS NULL) AS unresolved,
               count(*) FILTER (WHERE advanced) AS promoted,
               CASE WHEN count(*) FILTER (WHERE advanced IS NULL) = 0
                    THEN count(*) FILTER (WHERE advanced) / count(*) END AS promotion_rate
        FROM yesterday_members
        GROUP BY day, GROUPING SETS ((previous_board), ())
        ORDER BY day, previous_board
    """)
    db.execute("""
        CREATE TABLE boards AS
        SELECT day, streak AS board, count(*) AS members FROM pool_members
        WHERE upper_close GROUP BY day, streak ORDER BY day, streak
    """)
    db.execute(SUMMARY)


def build(archive: Path, database: Path, output: Path) -> None:
    with archive.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    if digest != RELEASE_SHA:
        raise ValueError("Archive SHA-256 disagrees with the pinned public release")
    if output.exists():
        raise FileExistsError(output)
    sessions, listings = official_calendar(database)
    with tempfile.TemporaryDirectory(prefix="pools-", dir=output.parent) as temporary:
        staged = Path(temporary) / "pools.duckdb"
        with duckdb.connect(str(staged)) as db:
            path_literal = str(archive.resolve()).replace("'", "''")
            db.execute(f"ATTACH '{path_literal}' AS pit (READ_ONLY)")
            replay(db, sessions, listings)
            db.execute("CREATE TABLE provenance (label VARCHAR PRIMARY KEY, value VARCHAR NOT NULL)")
            db.executemany("INSERT INTO provenance VALUES (?, ?)", [
                ("source_url", BREADTH_RELEASE),
                ("source_sha256", digest),
                ("method", SCOPE),
                ("status", "隔离的日线复算，历史特殊价格管制事件仅按输入行情识别"),
                ("range", f"{START} 至 {END}"),
            ])
        os.link(staged, output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="Pinned public archive DuckDB")
    parser.add_argument("market_db", type=Path, help="Read-only SQLite trading calendar and listed counts")
    parser.add_argument("output", type=Path, help="New standalone DuckDB")
    args = parser.parse_args()
    build(args.archive, args.market_db, args.output)


if __name__ == "__main__":
    main()

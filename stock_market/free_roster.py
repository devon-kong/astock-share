"""Build a read-only-source historical A-share roster into a separate SQLite file."""

import argparse
from collections import defaultdict
from contextlib import closing
from datetime import date
from functools import partial
from hashlib import file_digest, sha256
from pathlib import Path
import json
import sqlite3
import tempfile

import duckdb

from . import free_roster_bse as bse
from . import free_roster_checks as checks
from .breadth import BREADTH_RELEASE, RELEASE_SHA
from .objects import lookup
from .sources import ROOT

SCOPES = {"SSE": "SSE_A", "SZSE": "SZSE_A", "BSE": "BSE_TOTAL"}
SCHEMA = """
CREATE TABLE roster (
    trade_date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    scope_id TEXT NOT NULL CHECK (scope_id IN ('SSE_A', 'SZSE_A', 'BSE_TOTAL')),
    industry TEXT,
    return_pct REAL,
    traded INTEGER CHECK (traded IN (0, 1)),
    close_minor INTEGER,
    amount_minor INTEGER,
    prior_close_minor INTEGER,
    industry_as_of TEXT CHECK (industry_as_of <= trade_date),
    list_date TEXT NOT NULL CHECK (list_date <= trade_date),
    is_st INTEGER CHECK (is_st IN (0, 1)),
    raw_symbol TEXT NOT NULL,
    security_name TEXT,
    PRIMARY KEY (trade_date, symbol),
    CHECK (traded IS 1 OR return_pct IS NULL),
    CHECK (industry IS NULL OR industry_as_of IS NOT NULL)
) WITHOUT ROWID;

CREATE TABLE coverage (
    trade_date TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    verified INTEGER NOT NULL CHECK (verified IN (0, 1)),
    verification TEXT NOT NULL,
    listed_count INTEGER NOT NULL,
    traded_count INTEGER NOT NULL,
    suspended_count INTEGER NOT NULL,
    unknown_count INTEGER NOT NULL,
    industry_count INTEGER NOT NULL,
    comparable_count INTEGER NOT NULL,
    turnover_minor INTEGER NOT NULL,
    official_listed_count INTEGER,
    official_traded_count INTEGER,
    official_turnover_minor INTEGER,
    reason TEXT,
    up_count INTEGER NOT NULL,
    down_count INTEGER NOT NULL,
    flat_count INTEGER NOT NULL,
    unclassified_count INTEGER NOT NULL,
    official_up_count INTEGER,
    official_down_count INTEGER,
    official_flat_count INTEGER,
    PRIMARY KEY (trade_date, scope_id)
) WITHOUT ROWID;

CREATE TABLE evidence (
    trade_date TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    url TEXT NOT NULL,
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
    PRIMARY KEY (trade_date, scope_id, kind, path)
) WITHOUT ROWID;

CREATE TABLE code_change (
    old_symbol TEXT NOT NULL,
    new_symbol TEXT NOT NULL,
    effective_day TEXT NOT NULL,
    source_url TEXT NOT NULL,
    PRIMARY KEY (old_symbol, new_symbol, effective_day)
) WITHOUT ROWID;
"""
INSERT_ROSTER = "INSERT INTO roster VALUES(" + ",".join(["?"] * 14) + ")"
INSERT_EVIDENCE = "INSERT OR IGNORE INTO evidence VALUES(?, ?, ?, ?, ?, ?)"
CODE_CHANGES = (
    ("sh600849", "sh601607", "2010-03-05",
     "https://static.sse.com.cn/cs/zhs/scfw/gg/ssgs/2011-03-09/601607_2010_n.pdf"),
    ("sh601313", "sh601360", "2018-02-28",
     "https://static.cninfo.com.cn/finalpage/2018-02-13/1204419027.PDF"),
    ("sz000022", "sz001872", "2018-12-26",
     "https://www.cnindex.com.cn/zh_information/notices_news/2018/201812/P020191213349118816996.pdf"),
    ("sz000043", "sz001914", "2019-12-16",
     "https://www.szse.cn/disclosure/notice/general/t20191211_572534.html"),
    ("sz300114", "sz302132", "2025-02-17",
     "https://static.cninfo.com.cn/finalpage/2025-02-07/1222485220.PDF"),
)

PIT_QUERY = """
WITH days AS (
    SELECT unnest(?::DATE[]) AS day
), membership AS (
    SELECT day, s.*, CASE WHEN exchange = 'SSE' THEN 'sh' ELSE 'sz' END || symbol AS vendor_code
    FROM security_master s CROSS JOIN days
    WHERE list_date <= day AND (delist_date IS NULL OR day < delist_date)
      AND ((exchange = 'SSE' AND regexp_full_match(symbol, '6[0-9]{5}'))
        OR (exchange = 'SZSE' AND regexp_full_match(symbol, '(00|30)[0-9]{4}')))
), dated AS (
    SELECT m.*,
        CASE WHEN m.vendor_code = 'sh601360' AND m.day < DATE '2018-02-28'
             THEN 'sh601313' ELSE m.vendor_code END AS dated_code,
        CASE WHEN m.vendor_code = 'sz001872' AND m.day < DATE '2019-01-31'
             THEN 'CN:SZSE:000022'
             WHEN m.vendor_code = 'sz001914' AND m.day < DATE '2019-12-31'
             THEN 'CN:SZSE:000043'
             ELSE m.security_id END AS industry_security_id
    FROM membership m
    WHERE NOT EXISTS (
        SELECT 1 FROM amendments c
        WHERE (c.new_symbol=m.vendor_code AND m.day<c.effective_day AND c.old_symbol<>'sh601313')
           OR (c.old_symbol=m.vendor_code AND m.day>=c.effective_day)
    )
), last_industry_snapshots AS (
    SELECT day, snap_date FROM days d
    ASOF LEFT JOIN (SELECT DISTINCT snap_date FROM industry) i ON d.day>=i.snap_date
), status AS (
    SELECT d.*, b.close, b.preclose, b.amount, b.pctChg, b.isST,
        CASE WHEN b.tradestatus=1 AND b.volume>0 AND b.amount>0 THEN 1
             WHEN b.tradestatus=0 AND coalesce(b.volume, 0)=0 AND coalesce(b.amount, 0)=0 THEN 0
        END AS traded
    FROM dated d LEFT JOIN bars b ON d.security_id=b.security_id AND d.day=b.trade_date AND b.adjustflag='3'
)
SELECT CAST(d.day AS VARCHAR), dated_code, CASE WHEN exchange='SSE' THEN 'SSE_A' ELSE 'SZSE_A' END,
       nullif(trim(i.industry), ''),
       CASE WHEN traded=1 AND d.day>d.list_date AND isfinite(pctChg) AND preclose>0 THEN pctChg END,
       traded, CASE WHEN traded=1 AND isfinite(close) AND close>0 THEN CAST(round(close*100) AS BIGINT) END,
       CASE WHEN traded IS NOT NULL THEN CAST(round(amount*100) AS BIGINT) END,
       CASE WHEN traded=1 AND isfinite(preclose) AND preclose>0 THEN CAST(round(preclose*100) AS BIGINT) END,
       CASE WHEN nullif(trim(i.industry), '') IS NOT NULL THEN CAST(p.snap_date AS VARCHAR) END,
       CAST(d.list_date AS VARCHAR),
       CASE WHEN traded=1 AND isST IN (0,1) THEN isST END, d.vendor_code, NULL
FROM status d JOIN last_industry_snapshots p ON p.day=d.day
LEFT JOIN industry i ON i.security_id=d.industry_security_id AND i.snap_date=p.snap_date
ORDER BY d.day, dated_code
"""


def checked_capture(root, path, digest):
    body = lookup(root, path)
    if sha256(body).hexdigest() != digest:
        raise ValueError(f"source SHA-256 mismatch: {path}")
    return body


def read_local(database):
    return sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)


def read_sessions(source, start, end):
    sessions = defaultdict(list)
    for exchange, day in source.execute("""
        SELECT calendar_code, day FROM calendar_day
        WHERE calendar_code IN ('SSE', 'SZSE', 'BSE') AND day BETWEEN ? AND ?
          AND session IN ('full','half') ORDER BY day
    """, (start, end)):
        sessions[exchange].append(day)
    if not sessions["SSE"] or sessions["SSE"] != sessions["SZSE"]:
        raise ValueError("Mainland session calendars are missing or disagree")
    return sessions


def build_pit(out, path, dates, archive_root):
    with path.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != RELEASE_SHA:
            raise ValueError("Historical PIT DuckDB digest differs from pinned public release")
    with duckdb.connect(str(path), read_only=True) as pit:
        pit.execute("SET threads=4")
        pit.execute("CREATE TEMP TABLE amendments (old_symbol VARCHAR, new_symbol VARCHAR, effective_day DATE)")
        pit.executemany("INSERT INTO amendments VALUES (?, ?, ?)", (x[:3] for x in CODE_CHANGES))
        original_days = [str(row[0]) for row in pit.execute("""
            SELECT calendar_date FROM trade_calendar WHERE is_trading_day=1 AND calendar_date BETWEEN ? AND ?
            ORDER BY calendar_date
        """, (dates[0], dates[-1])).fetchall()]
        if original_days != dates:
            raise ValueError("Official mainland calendar differs from the public PIT calendar")
        query = pit.execute(PIT_QUERY, [dates])
        while batch := query.fetchmany(40_000):
            out.executemany(INSERT_ROSTER, batch)
    resolved = path.resolve()
    evidence_path = resolved.relative_to(archive_root) if resolved.is_relative_to(archive_root) else resolved
    out.executemany(INSERT_EVIDENCE, (
        (day, scope, "security_master_bars_industry", BREADTH_RELEASE, str(evidence_path), RELEASE_SHA)
        for day in dates for scope in ("SSE_A", "SZSE_A")
    ))
    out.executemany("INSERT INTO code_change VALUES (?, ?, ?, ?)", CODE_CHANGES)


def aggregate_roster(out):
    return {(day, scope): tuple(counts) for day, scope, *counts in out.execute("""
        SELECT trade_date, scope_id, count(*),
            sum(traded IS 1), sum(traded IS 0), sum(traded IS NULL),
            count(industry), count(return_pct), coalesce(sum(amount_minor), 0),
            sum(coalesce(return_pct>0, 0)), sum(coalesce(return_pct<0, 0)), sum(coalesce(return_pct=0, 0))
        FROM roster GROUP BY trade_date, scope_id
    """)}


def build_bse(source, output, days, official, open_file):
    if not days:
        return {}
    ref = source.execute("""
        SELECT source_url, raw_path, sha256 FROM source_snapshot
        WHERE provider='BSE-breadth-reconciliation' ORDER BY fetched_at DESC LIMIT 1
    """).fetchone()
    if ref is None:
        raise ValueError("Missing BSE reconciliation archive manifest")
    manifest = json.loads(open_file(ref[1], ref[2]))
    members, aliases, bars = bse.collect(manifest, set(days), open_file)
    bse_codes = [bse.code_change(old, new) for new, (old, _) in aliases.items()]
    output.executemany("INSERT INTO code_change VALUES(?, ?, ?, ?)", bse_codes)
    exact = {}
    for day in days:
        output.execute(INSERT_EVIDENCE, (day, "BSE_TOTAL", "archived_roster_bars_and_returns", *ref))
        anchor = official.get((day, "BSE_TOTAL"))
        exchange_ref = manifest["exchange_daily"].get(day)
        try:
            if anchor is None or anchor[3] or exchange_ref is None or not any(
                    tuple(exchange_ref) == tuple(item[1:]) for item in anchor[2]):
                raise ValueError("unverified BSE exchange daily report")
            official_traded, _ = bse.checked_day(day, anchor[0], anchor[1],
                                                 open_file(exchange_ref[1], exchange_ref[2]), members, bars)
            exact[day] = official_traded, None
        except (OSError, ValueError, KeyError, TypeError) as e:
            exact[day] = None, f"bse_roster_reconciliation: {e}"
        output.executemany(INSERT_ROSTER, bse.rows(day, members, aliases, bars, exact[day][1] is None))
    return exact


def build(root, database, pit_path, destination, start, end):
    start = date.fromisoformat(start).isoformat()
    end = date.fromisoformat(end).isoformat()
    if start > end or destination.resolve() == database.resolve():
        raise ValueError("Invalid date interval or output path")
    with closing(read_local(database)) as source:
        sessions = read_sessions(source, start, end)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=destination.parent) as work:
            temporary = Path(work) / "roster.sqlite"
            with closing(sqlite3.connect(temporary)) as out, out:
                out.execute("PRAGMA journal_mode=OFF")
                out.execute("PRAGMA synchronous=OFF")
                out.executescript(SCHEMA)
                open_file = partial(checked_capture, root)
                build_pit(out, pit_path, sessions["SSE"], root)
                print("沪深证券日期、PIT 日线与行业快照已读入", flush=True)
                official = checks.anchors(source, root, sessions, open_file)
                print("交易所日报原件已核验", flush=True)
                bse_exact = build_bse(source, out, sessions["BSE"], official, open_file)
                print("北交所逐日证券清单与对账已完成", flush=True)
                sz_exact = checks.shenzhen_workbooks(source, out, root, sessions, official, open_file)
                checks.write_coverage(source, out, official, aggregate_roster(out), bse_exact, sz_exact, sessions)
                out.commit()
            temporary.replace(destination)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--archive-root", type=Path, default=ROOT)
    p.add_argument("--database", type=Path)
    p.add_argument("--pit", type=Path)
    p.add_argument("--start", default="2015-01-01")
    p.add_argument("--end", default="2024-12-31")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    root = a.archive_root.resolve()
    build(root, a.database or root/"data/market.sqlite",
          a.pit or root/"data/raw/breadth/ashare_pit.duckdb", a.out, a.start, a.end)


if __name__ == "__main__":
    main()

"""Reconcile free history without exposing an incomplete ranking as a market total."""
from __future__ import annotations

from collections.abc import Iterable
from contextlib import closing
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

import duckdb

from . import objects
from .free_sina_stage import START, END
from .money_flow import NET_COLUMNS, TOTAL_COLUMNS
from .pit_snapshot import RELEASE_BYTES, RELEASE_SHA, verify
from .sources import from_cny

FIELDS = NET_COLUMNS + TOTAL_COLUMNS
PAID = '+'.join(TOTAL_COLUMNS)
INVALID = ' OR '.join(f'abs({net})>{amount}+1' for net,amount in zip(NET_COLUMNS[1:],TOTAL_COLUMNS))
SCHEMA = f"""
CREATE TABLE history(
 trade_date TEXT NOT NULL CHECK(trade_date BETWEEN '{START}' AND '{END}'),
 symbol TEXT NOT NULL, scope_id TEXT NOT NULL, security_name TEXT, industry TEXT, industry_as_of TEXT,
 traded INTEGER, close_minor INTEGER, amount_minor INTEGER, return_pct REAL,
 snapshot_id INTEGER, trade_minor INTEGER, {','.join(k+' INTEGER' for k in FIELDS)},
 status TEXT NOT NULL, PRIMARY KEY(trade_date,symbol),
 CHECK(industry_as_of<=trade_date),
 CHECK(status NOT IN ('matched','price_difference') OR snapshot_id IS NOT NULL)
) WITHOUT ROWID;
CREATE TEMP TABLE IF NOT EXISTS price_bounds(
 trade_date TEXT NOT NULL,
 raw_symbol TEXT NOT NULL,
 low_minor INTEGER NOT NULL,
 high_minor INTEGER NOT NULL,
 PRIMARY KEY(trade_date, raw_symbol)
) WITHOUT ROWID;
CREATE VIEW observed_ranks AS
 SELECT trade_date,symbol,scope_id,industry,net_minor,return_pct,
 rank() OVER (PARTITION BY trade_date ORDER BY net_minor DESC) inflow_rank,
 rank() OVER (PARTITION BY trade_date ORDER BY net_minor ASC) outflow_rank
 FROM history WHERE status='matched';
CREATE VIEW observed_industries AS
 SELECT trade_date,industry,count(*) members,sum(net_minor) net_minor
 FROM history WHERE status='matched' AND industry IS NOT NULL AND trim(industry) NOT IN ('','未分类')
 GROUP BY trade_date,industry;
"""
# A price match alone does not prove that classified turnover covers the entire
# trading session. Verify intraday [low, high] bounds and compare against
# independent turnover separately.
LOAD = f"""
INSERT INTO history
SELECT r.trade_date,r.symbol,r.scope_id,r.security_name,r.industry,r.industry_as_of,r.traded,
 r.close_minor,r.amount_minor,r.return_pct,p.sid,s.trade_minor,{','.join('s.'+k for k in FIELDS)},
 CASE
 WHEN r.traded IS NULL THEN 'unknown_status'
 WHEN r.traded=0 THEN CASE WHEN {PAID}>0 OR net_minor<>0 THEN 'halt_conflict' ELSE 'suspended' END
 WHEN s.raw_sha256 IS NULL THEN 'absent'
 WHEN p.sid IS NULL THEN 'missing_proof'
 WHEN {PAID}=0 OR trade_minor<=0 THEN 'empty_trade'
 WHEN min({','.join(TOTAL_COLUMNS)})<0 OR {INVALID}
 OR abs(net_minor-({'+'.join(NET_COLUMNS[1:])}))>4 THEN 'invalid_amounts'
 WHEN r.close_minor IS NULL OR r.close_minor<=0 THEN 'missing_close'
 WHEN b.low_minor IS NOT NULL AND (s.trade_minor<b.low_minor OR s.trade_minor>b.high_minor) THEN 'price_out_of_range'
 WHEN s.trade_minor<>r.close_minor THEN 'price_difference'
 ELSE 'matched' END
 FROM members.roster r LEFT JOIN feed.sina_daily s USING(trade_date,symbol)
 LEFT JOIN page p ON p.digest=s.raw_sha256 AND p.symbol=s.raw_symbol
 LEFT JOIN price_bounds b ON b.trade_date=r.trade_date AND b.raw_symbol=r.raw_symbol
 WHERE r.trade_date BETWEEN ? AND ?
"""
SUMMARY = f"""
CREATE TABLE reconciliation AS
WITH stats AS (
 SELECT trade_date,scope_id,count(*) listed,sum(traded=1) active,
 sum(status='matched') matched, sum(status='absent') absent,
 sum(status='price_difference') price_differences,
 sum(status='price_out_of_range') price_out_of_range,
 sum(status='empty_trade') empty_trades,
 sum(status NOT IN ('matched','suspended')) exceptions,
 sum(CASE WHEN status IN ('matched','price_difference') THEN {PAID} END) observed_minor,
 sum(CASE WHEN traded=1 THEN amount_minor END) independently_traded_minor
 FROM history GROUP BY trade_date,scope_id
)
SELECT s.*, c.verification,c.verified,c.official_listed_count,c.official_turnover_minor,
 c.reason,CASE WHEN c.verified=1 AND c.listed_count=s.listed AND c.traded_count=s.active
 AND s.active>0 AND s.absent=0 AND s.empty_trades=0 AND s.price_out_of_range=0
 AND s.exceptions=s.price_differences AND s.active=s.matched+s.price_differences
 AND (
  s.scope_id='BSE_TOTAL'
  OR (
   c.official_turnover_minor>0 AND s.independently_traded_minor>0
   AND abs(s.observed_minor-c.official_turnover_minor)<=c.official_turnover_minor*0.03
   AND abs(s.observed_minor-s.independently_traded_minor)<=s.independently_traded_minor*0.03
  )
 )
 THEN 1 ELSE 0 END ready
 FROM stats s JOIN members.coverage c USING(trade_date,scope_id);
CREATE UNIQUE INDEX coverage_key ON reconciliation(trade_date,scope_id);
"""
PIT_BOUNDS_QUERY = """
SELECT CAST(trade_date AS VARCHAR),
 CASE WHEN starts_with(security_id, 'CN:SSE:') THEN 'sh' || substr(security_id, 8)
      WHEN starts_with(security_id, 'CN:SZSE:') THEN 'sz' || substr(security_id, 9) END,
 CAST(round(low * 100) AS BIGINT),
 CAST(round(high * 100) AS BIGINT)
FROM bars
WHERE adjustflag='3'
  AND trade_date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
  AND (starts_with(security_id, 'CN:SSE:') OR starts_with(security_id, 'CN:SZSE:'))
  AND isfinite(low) AND isfinite(high) AND low > 0 AND high >= low
"""


def _load_bse_bounds(db: sqlite3.Connection, root: Path) -> dict[int, list[tuple[str, str, int, int]]]:
    by_year: dict[int, list[tuple[str, str, int, int]]] = {}
    if not db.execute("SELECT 1 FROM members.roster WHERE scope_id='BSE_TOTAL' AND traded=1 LIMIT 1").fetchone():
        return by_year
    ref = db.execute("""
        SELECT raw_path, sha256 FROM catalog.source_snapshot
        WHERE provider='BSE-breadth-reconciliation' ORDER BY fetched_at DESC LIMIT 1
    """).fetchone()
    if ref is None:
        raise ValueError('缺少北交所日内价格区间归档')
    raw_manifest = objects.lookup(root, ref[0])
    if sha256(raw_manifest).hexdigest() != ref[1]:
        raise ValueError('北交所日内价格区间清单摘要不符')
    manifest = json.loads(raw_manifest)
    for code, (_, rel_path, digest) in manifest['bars'].items():
        raw_bar = objects.lookup(root, rel_path)
        if sha256(raw_bar).hexdigest() != digest:
            raise ValueError(f'北交所行情原件摘要不符: {code}')
        data = json.loads(raw_bar)['data']
        if data is None:
            continue
        if data['code'] != code:
            raise ValueError(f'北交所行情代码不符: {code}')
        raw_symbol = 'bj' + code
        for line in data['klines']:
            day, _, _, raw_high, raw_low, *_ = line.split(',')
            if not (START <= day <= END):
                continue
            lo = from_cny(Decimal(raw_low))
            hi = from_cny(Decimal(raw_high))
            if lo <= 0 or hi < lo:
                raise ValueError(f'北交所日内价格区间异常: {day} {code}')
            by_year.setdefault(int(day[:4]), []).append((day, raw_symbol, lo, hi))
    return by_year


def build(
    path: Path,
    market: Path,
    source: Path,
    roster: Path,
    *,
    archive_root: Path | None = None,
    pit_path: Path | None = None,
    bounds: Iterable[tuple[str, str, int, int]] | None = None,
):
    """Build a new, versioned SQLite artifact. Original snapshots remain in the market catalog."""
    root = (archive_root or market.resolve().parent.parent).resolve()
    pit = pit_path or (root / 'data/raw/breadth/ashare_pit.duckdb')
    if bounds is None:
        verify(pit, RELEASE_BYTES, RELEASE_SHA)
    path.touch(exist_ok=False)
    with closing(sqlite3.connect(path,uri=True)) as db:
        for alias, file in [('catalog',market),('feed',source),('members',roster)]:
            db.execute(f'ATTACH ? AS {alias}',(file.resolve().as_uri()+'?mode=ro',))
        db.executescript('PRAGMA cache_size=-131072; PRAGMA temp_store=MEMORY;'+SCHEMA)
        db.executescript("""
          CREATE TABLE page AS SELECT s.snapshot_id sid,s.sha256 digest,r.raw_symbol symbol,
           s.raw_path,s.source_url,s.fetched_at FROM feed.sina_raw r JOIN catalog.source_snapshot s
           ON s.source_url=r.url AND s.sha256=r.sha256 AND s.provider=r.provider
           WHERE r.provider='Sina-moneyflow';
          CREATE UNIQUE INDEX page_key ON page(digest,symbol);
          CREATE UNIQUE INDEX page_id ON page(sid);
          CREATE TABLE evidence AS SELECT * FROM members.evidence;
          CREATE TABLE rejected AS SELECT * FROM feed.sina_rejected;
        """)
        if bounds is not None:
            db.executemany("INSERT OR REPLACE INTO price_bounds VALUES(?,?,?,?)", bounds)
            if db.execute("""
                SELECT 1 FROM members.roster r
                LEFT JOIN price_bounds b ON b.trade_date=r.trade_date AND b.raw_symbol=r.raw_symbol
                WHERE r.trade_date BETWEEN ? AND ? AND r.traded=1 AND b.low_minor IS NULL LIMIT 1
            """, (START, END)).fetchone():
                raise ValueError('缺少独立日内价格区间')
            for year in range(int(START[:4]),int(END[:4])+1):
                with db:
                    n=db.execute(LOAD,(f'{year}-01-01',f'{year}-12-31')).rowcount
                    if n:
                        print(year,n,flush=True)
        else:
            bse_bounds = _load_bse_bounds(db, root)
            with duckdb.connect(str(pit), read_only=True) as con:
                con.execute("SET threads=4")
                for year in range(int(START[:4]),int(END[:4])+1):
                    y_start, y_end = f'{year}-01-01', f'{year}-12-31'
                    db.execute("DELETE FROM price_bounds")
                    query = con.execute(PIT_BOUNDS_QUERY, [y_start, y_end])
                    while batch := query.fetchmany(50_000):
                        db.executemany("INSERT OR REPLACE INTO price_bounds VALUES(?,?,?,?)", batch)
                    if year in bse_bounds:
                        db.executemany("INSERT OR REPLACE INTO price_bounds VALUES(?,?,?,?)", bse_bounds[year])
                    if db.execute("""
                        SELECT 1 FROM members.roster r
                        LEFT JOIN price_bounds b ON b.trade_date=r.trade_date AND b.raw_symbol=r.raw_symbol
                        WHERE r.trade_date BETWEEN ? AND ? AND r.traded=1 AND b.low_minor IS NULL LIMIT 1
                    """, (y_start, y_end)).fetchone():
                        raise ValueError(f'{year} 缺少独立日内价格区间')
                    with db:
                        n=db.execute(LOAD,(y_start,y_end)).rowcount
                        print(year,n,flush=True)
        db.executescript(SUMMARY)
        if db.execute("SELECT count(*) FROM reconciliation").fetchone()!=db.execute(
                "SELECT count(*) FROM members.coverage").fetchone():
            raise ValueError('分所日期缺失')
        if db.execute("SELECT 1 FROM history WHERE status IN ('missing_proof','invalid_amounts') LIMIT 1").fetchone():
            raise ValueError('资金明细缺少原件或分档无法对账')
        if db.execute("PRAGMA quick_check").fetchall()!=[('ok',)]:
            raise ValueError('明细库校验失败')

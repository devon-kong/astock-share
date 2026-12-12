"""Publish separate public evidence and coverage. Never replace provider-specific close facts."""
from contextlib import closing
from hashlib import file_digest, sha256
from pathlib import Path
import sqlite3

from . import objects
from .pit_snapshot import RELEASE_SHA


def pack_external(root, db, external, table, column, provider):
    """Resolve only explicitly staged, content-verified public originals."""
    if (table,column) not in [('dabanke_sources','raw_path'),('evidence','path')]:
        raise ValueError('无效证据表')
    refs = db.execute(f'SELECT DISTINCT {column},sha256 FROM {table}').fetchall()
    with closing(objects.writer(root)) as store, store, db:
        for path,digest in refs:
            if path=='data/raw/breadth/ashare_pit.duckdb':
                if digest!=RELEASE_SHA:
                    raise ValueError('行情快照版本不符')
                continue
            if path.endswith('/hsjday.zip'):
                src=Path(path).resolve()
                if not src.is_relative_to(external.resolve()):
                    raise ValueError('通达信包路径越界')
                import shutil
                key=f'data/raw/tdx/{digest}.zip'
                target=root/key
                target.parent.mkdir(parents=True,exist_ok=True)
                if not target.exists():
                    with src.open('rb') as f,target.open('xb') as dest:
                        shutil.copyfileobj(f,dest)
                with target.open('rb') as f:
                    if file_digest(f,'sha256').hexdigest()!=digest:
                        raise ValueError('通达信包摘要不一致')
                db.execute(f'UPDATE {table} SET {column}=? WHERE {column}=? AND sha256=?',(key,path,digest))
                continue
            if path.startswith('data/raw/'):
                body=objects.lookup(root,path)
            else:
                src=Path(path).resolve()
                if not src.is_relative_to(external.resolve()) or not src.is_file():
                    raise ValueError('外部文件越出暂存区')
                body=src.read_bytes()
            if sha256(body).hexdigest()!=digest:
                raise ValueError('公开数据 SHA-256 不一致')
            if not path.startswith('data/raw/'):
                key=f'data/raw/{provider}/{digest}.raw'
                objects.put(store,key,body)
                db.execute(f'UPDATE {table} SET {column}=? WHERE {column}=? AND sha256=?',(key,path,digest))


FREE_POOL_SUMMARY_EXTRA_COLUMNS = (
    ("multi_board_count", "INTEGER"),
    ("yesterday_size", "INTEGER"),
    ("returned_size", "INTEGER"),
    ("mean_return_pct", "REAL"),
    ("median_return_pct", "REAL"),
    ("deep_loss5", "INTEGER"),
)


def ensure_free_pool_summary_schema(db: sqlite3.Connection) -> None:
    """Create or migrate free_pool_summary with extended shortline fields."""
    db.execute("""CREATE TABLE IF NOT EXISTS free_pool_summary(
        trade_date TEXT NOT NULL,provider TEXT NOT NULL CHECK(provider IN ('BaoStock','Dabanke')),
        limit_up INTEGER NOT NULL,limit_down INTEGER NOT NULL,broken INTEGER NOT NULL,highest_board INTEGER,
        first_base INTEGER,first_promoted INTEGER,listed_match INTEGER,artifact_sha256 TEXT NOT NULL,
        multi_board_count INTEGER,yesterday_size INTEGER,returned_size INTEGER,
        mean_return_pct REAL,median_return_pct REAL,deep_loss5 INTEGER,
        PRIMARY KEY(trade_date,provider),CHECK(first_promoted<=first_base)
        ) WITHOUT ROWID""")
    existing = {row[1] for row in db.execute("PRAGMA table_info(free_pool_summary)").fetchall()}
    for col, typ in FREE_POOL_SUMMARY_EXTRA_COLUMNS:
        if col not in existing:
            db.execute(f"ALTER TABLE free_pool_summary ADD COLUMN {col} {typ}")


def _baostock_multi_board_map(pools_conn: sqlite3.Connection) -> dict[str, int]:
    tables = {row[0] for row in pools_conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if "baostock_boards" in tables:
        return {
            str(day): int(total)
            for day, total in pools_conn.execute(
                "SELECT day, sum(members) FROM baostock_boards WHERE board >= 2 GROUP BY day"
            ).fetchall()
            if total is not None
        }
    if "baostock_pool_members" in tables:
        return {
            str(day): int(total)
            for day, total in pools_conn.execute(
                "SELECT day, count(*) FROM baostock_pool_members WHERE upper_close = 1 AND streak >= 2 GROUP BY day"
            ).fetchall()
        }
    return {}


def _dabanke_multi_board_map(pools_conn: sqlite3.Connection) -> dict[str, int]:
    tables = {row[0] for row in pools_conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if "dabanke_members" not in tables:
        return {}
    return {
        str(day): int(total)
        for day, total in pools_conn.execute(
            "SELECT day, count(*) FROM dabanke_members WHERE board >= 2 AND status = 'success' GROUP BY day"
        ).fetchall()
    }


def backfill_pool_summary_fields(market_db, pools_db) -> dict[str, int]:
    """Idempotently upgrade existing free_pool_summary rows from pools SQLite."""
    close_market = not isinstance(market_db, sqlite3.Connection)
    close_pools = not isinstance(pools_db, sqlite3.Connection)
    mdb = sqlite3.connect(market_db) if close_market else market_db
    pdb = sqlite3.connect(Path(pools_db).resolve().as_uri() + "?mode=ro", uri=True) if close_pools else pools_db
    try:
        ensure_free_pool_summary_schema(mdb)
        bs_multi = _baostock_multi_board_map(pdb)
        dbk_multi = _dabanke_multi_board_map(pdb)
        pools_tables = {row[0] for row in pdb.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        updated = 0
        with mdb:
            if "baostock_daily_pools" in pools_tables:
                cols = {row[1] for row in pdb.execute("PRAGMA table_info(baostock_daily_pools)").fetchall()}
                has_yest = {"yesterday_size", "returned_size", "mean_return_pct", "median_return_pct", "deep_loss5"} <= cols
                if has_yest:
                    rows = pdb.execute(
                        "SELECT day, yesterday_size, returned_size, mean_return_pct, median_return_pct, deep_loss5 "
                        "FROM baostock_daily_pools WHERE limit_up IS NOT NULL"
                    ).fetchall()
                    for day, y_size, r_size, mean_r, med_r, deep5 in rows:
                        day_s = str(day)
                        mb = bs_multi.get(day_s, 0)
                        cur = mdb.execute(
                            """UPDATE free_pool_summary
                               SET multi_board_count=?, yesterday_size=?, returned_size=?,
                                   mean_return_pct=?, median_return_pct=?, deep_loss5=?
                               WHERE trade_date=? AND provider='BaoStock'
                                 AND (multi_board_count IS NOT ? OR yesterday_size IS NOT ?
                                      OR returned_size IS NOT ? OR mean_return_pct IS NOT ?
                                      OR median_return_pct IS NOT ? OR deep_loss5 IS NOT ?)""",
                            (mb, y_size, r_size, mean_r, med_r, deep5,
                             day_s, mb, y_size, r_size, mean_r, med_r, deep5),
                        )
                        updated += cur.rowcount
                else:
                    for day_s, mb in bs_multi.items():
                        cur = mdb.execute(
                            """UPDATE free_pool_summary SET multi_board_count=?
                               WHERE trade_date=? AND provider='BaoStock' AND multi_board_count IS NOT ?""",
                            (mb, day_s, mb),
                        )
                        updated += cur.rowcount
            if "dabanke_daily" in pools_tables:
                dbk_cols = {row[1] for row in pdb.execute("PRAGMA table_info(dabanke_daily)").fetchall()}
                if {"yesterday_members", "yesterday_returns"} <= dbk_cols:
                    for day, y_mem, y_ret in pdb.execute(
                        "SELECT day, yesterday_members, yesterday_returns FROM dabanke_daily"
                    ).fetchall():
                        day_s = str(day)
                        mb = dbk_multi.get(day_s)
                        cur = mdb.execute(
                            """UPDATE free_pool_summary
                               SET multi_board_count=COALESCE(?, multi_board_count),
                                   yesterday_size=COALESCE(?, yesterday_size),
                                   returned_size=COALESCE(?, returned_size)
                               WHERE trade_date=? AND provider='Dabanke'
                                 AND ((? IS NOT NULL AND multi_board_count IS NOT ?)
                                      OR (? IS NOT NULL AND yesterday_size IS NOT ?)
                                      OR (? IS NOT NULL AND returned_size IS NOT ?))""",
                            (mb, y_mem, y_ret, day_s, mb, mb, y_mem, y_mem, y_ret, y_ret),
                        )
                        updated += cur.rowcount
        return {"updated": updated}
    finally:
        if close_pools:
            pdb.close()
        if close_market:
            mdb.close()


def publish_pools(root, db, source, output):
    """Pin the alternative scopes and keep the upstream drill-down evidence locally."""
    output.touch(exist_ok=False)
    with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True)) as src, closing(
            sqlite3.connect(output)) as dst:
        src.backup(dst)
        pack_external(root,dst,source.parent/'dabanke','dabanke_sources','raw_path','free-dabanke')
        if dst.execute('PRAGMA integrity_check').fetchall()!=[('ok',)]:
            raise ValueError('短线候选库损坏')
    with output.open('rb') as f:
        digest=file_digest(f,'sha256').hexdigest()
    db.execute('ATTACH ? AS pools',(output.resolve().as_uri()+'?mode=ro',))
    try:
        with db:
            ensure_free_pool_summary_schema(db)
            db.execute("""INSERT INTO free_pool_summary(
                trade_date,provider,limit_up,limit_down,broken,highest_board,
                first_base,first_promoted,listed_match,artifact_sha256,
                multi_board_count,yesterday_size,returned_size,mean_return_pct,median_return_pct,deep_loss5)
                SELECT d.day,'BaoStock',d.limit_up,d.limit_down,d.broken,d.highest_board,
                 p.cohort_size,CASE WHEN p.unresolved=0 THEN p.promoted END,d.exchange_counts_reconciled,?,
                 coalesce((SELECT sum(b.members) FROM pools.baostock_boards b WHERE b.day=d.day AND b.board>=2), 0),
                 d.yesterday_size,d.returned_size,d.mean_return_pct,d.median_return_pct,d.deep_loss5
                FROM pools.baostock_daily_pools d LEFT JOIN pools.baostock_promotion p
                 ON p.day=d.day AND p.previous_board=1 WHERE d.limit_up IS NOT NULL
                UNION ALL SELECT d.day,'Dabanke',d.limit_up_non_st,d.limit_down_all_with_st,d.broken_non_st,
                 d.highest_board,d.promotion_first_base,d.promotion_first_promoted,NULL,?,
                 (SELECT count(*) FROM pools.dabanke_members m WHERE m.day=d.day AND m.board>=2 AND m.status='success'),
                 d.yesterday_members,d.yesterday_returns,NULL,NULL,NULL
                FROM pools.dabanke_daily d""",(digest,digest))
            if db.execute("""SELECT 1 FROM free_pool_summary f LEFT JOIN calendar_day c
                    ON c.calendar_code='SSE' AND c.day=f.trade_date AND c.session IN ('full','half')
                    WHERE c.day IS NULL OR f.trade_date<'2015-01-01' LIMIT 1""").fetchone():
                raise ValueError('历史候选交易日异常')
    finally:
        try:
            db.execute('DETACH pools')
        except sqlite3.Error:
            pass


def export_names(root, history, market):
    """Materialize dated Shenzhen names only for the days used in the money-flow ranking."""
    import json
    from datetime import datetime, timezone
    with closing(sqlite3.connect(history.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        days=market.execute("""SELECT DISTINCT trade_date FROM sina_flow_quality
            WHERE trade_date BETWEEN '2015-01-01' AND '2024-12-31' ORDER BY trade_date""")
        count=0
        for day, in days:
            destination=root/'data/raw/dated-names'/f'{day}.json'
            if destination.exists():
                continue
            url,path,digest=db.execute("""SELECT url,path,sha256 FROM evidence WHERE trade_date=?
                AND scope_id='SZSE_A' AND kind='exchange_security_file'""",(day,)).fetchone()
            if sha256(objects.lookup(root,path)).hexdigest()!=digest:
                raise ValueError('深市简称原件不一致')
            names={s[2:]:name for s,name in db.execute("""SELECT symbol,security_name FROM history
                WHERE trade_date=? AND scope_id='SZSE_A'""",(day,))}
            n,=db.execute("SELECT listed FROM reconciliation WHERE scope_id='SZSE_A' AND trade_date=?",(day,)).fetchone()
            if len(names)!=n or not all(names.values()):
                raise ValueError('深市历史简称不完整')
            source=dict(provider='SZSE-security-daily',url=url,path=path,digest=digest,
                        fetched=datetime.now(timezone.utc).isoformat())
            objects.atomic_bytes(destination,json.dumps(dict(day=day,source=source,names=names),
                                sort_keys=True,ensure_ascii=False).encode(),durable=True)
            count+=1
    return count

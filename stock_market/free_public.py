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
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS free_pool_summary(
            trade_date TEXT NOT NULL,provider TEXT NOT NULL CHECK(provider IN ('BaoStock','Dabanke')),
            limit_up INTEGER NOT NULL,limit_down INTEGER NOT NULL,broken INTEGER NOT NULL,highest_board INTEGER,
            first_base INTEGER,first_promoted INTEGER,listed_match INTEGER,artifact_sha256 TEXT NOT NULL,
            PRIMARY KEY(trade_date,provider),CHECK(first_promoted<=first_base)
            ) WITHOUT ROWID""")
        db.execute("""INSERT INTO free_pool_summary
            SELECT d.day,'BaoStock',d.limit_up,d.limit_down,d.broken,d.highest_board,
             p.cohort_size,CASE WHEN p.unresolved=0 THEN p.promoted END,d.exchange_counts_reconciled,?
            FROM pools.baostock_daily_pools d LEFT JOIN pools.baostock_promotion p
             ON p.day=d.day AND p.previous_board=1 WHERE d.limit_up IS NOT NULL
            UNION ALL SELECT day,'Dabanke',limit_up_non_st,limit_down_all_with_st,broken_non_st,
             highest_board,promotion_first_base,promotion_first_promoted,NULL,?
            FROM pools.dabanke_daily""",(digest,digest))
        if db.execute("""SELECT 1 FROM free_pool_summary f LEFT JOIN calendar_day c
                ON c.calendar_code='SSE' AND c.day=f.trade_date AND c.session IN ('full','half')
                WHERE c.day IS NULL OR f.trade_date<'2015-01-01' LIMIT 1""").fetchone():
            raise ValueError('历史候选交易日异常')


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

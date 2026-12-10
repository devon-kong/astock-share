from datetime import datetime
from contextlib import closing
import hashlib
import json
import sqlite3

import pytest

from stock_market import flow_quality, money_flow as flow, sina_incremental as inc
from stock_market.pipeline import connect_db
from stock_market.sources import Snapshot

D1, D2, D3 = '2026-12-07', '2026-12-08', '2026-12-09'
STOCK, IPO, HALT = 'sh600001', 'sz000001', 'sh600002'


def row(day, net=1):
    return dict(opendate=day, trade='10', netamount=4*net,
                **{f'r{i}':10 for i in range(4)}, **{f'r{i}_net':net for i in range(4)})


def side(net=1):
    return dict(trade='10', **{f'r{i}':10 for i in range(4)},
                **{f'r{i}_in':5+net/2 for i in range(4)}, **{f'r{i}_out':5-net/2 for i in range(4)})


def test_pagination_short_sorted_pages_and_missing_date():
    batch = {1:[row(D3)], 2:[row(D1)]}
    calls = []
    def get(provider, url, params, *, refresh, pointer):
        assert refresh and not pointer
        calls.append(params['page'])
        assert params['num'] == 3
        return json.dumps(batch[params['page']]).encode(), params['page']
    assert inc.history(STOCK,{D1,D2,D3},2,get) == {D1:(row(D1),2), D3:(row(D3),1)}
    assert calls == [1,2]
    batch[2] = batch[1]
    with pytest.raises(inc.IncompleteHistory,match='重复') as error:
        inc.history(STOCK,{D1,D3},2,get)
    assert error.value.found == {D3:(row(D3),1)}


def test_audit_backfill_requires_existing_database_and_rolls_back(tmp_path, monkeypatch):
    database = tmp_path / 'market.sqlite'
    with pytest.raises(sqlite3.OperationalError):
        flow_quality.audit_published(database, tmp_path, D1, D2)
    assert not database.exists()
    with closing(sqlite3.connect(database)) as db, db:
        db.execute('CREATE TABLE calendar_day(calendar_code,day,session)')
        db.executemany("INSERT INTO calendar_day VALUES('SSE',?,'full')", [(D1,), (D2,)])

    def audit(db, raw, day):
        if day == D2:
            raise ValueError('缺独立日行情')
        db.execute('CREATE TABLE audit_marker(day TEXT)')
        db.execute('INSERT INTO audit_marker VALUES(?)', (day,))
        return {'price_differences':1}

    monkeypatch.setattr(flow_quality, 'audit_day', audit)
    with pytest.raises(ValueError, match='缺独立日行情'):
        flow_quality.audit_published(database, tmp_path, D1, D2)
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT 1 FROM sqlite_schema WHERE name='audit_marker'").fetchone() is None
    assert flow_quality.audit_published(database, tmp_path, D1, D1) == [(D1, {'price_differences':1})]
    with closing(sqlite3.connect(database)) as db:
        assert db.execute('SELECT day FROM audit_marker').fetchall() == [(D1,)]


def test_resume_no_cross_day_sides_revisions_and_transaction(tmp_path, monkeypatch):
    db = connect_db(tmp_path / 'market.sqlite')
    def rec(kind, payload, stamp, symbol=STOCK):
        body = json.dumps(payload).encode()
        digest = hashlib.sha256(body).hexdigest()
        p = tmp_path / (digest+'-'+symbol)
        p.write_bytes(body)
        return body, Snapshot(kind,'https://sample.invalid/'+kind+'?daima='+symbol,str(p),digest,stamp)
    stamp = D2+'T16:20:00+08:00'
    history = {(D1,STOCK):row(D1),(D2,STOCK):row(D2),(D2,IPO):row(D2)}
    dates = {D1:{STOCK:(True,1), HALT:(False,None)}, D2:{IPO:(True,None),STOCK:(True,2)}, D3:{IPO:(True,3)}}
    def universe(db, raw, d, **kw):
        prices = {s[2:]+'.'+s[:2].upper(): {'CLOSE_PRICE':11 if s==STOCK else 10} for s in dates[d]}
        valuation = rec('Eastmoney',prices,stamp)[1]
        return dates[d],prices,{'valuations':vars(valuation)}
    monkeypatch.setattr(inc,'universe_evidence',universe)
    monkeypatch.setattr(inc,'sessions',lambda db, lo, hi:[d for d in dates if lo<=d<=hi])
    read = lambda r: open(r['path'],'rb').read()
    monkeypatch.setattr(flow,'read_record',read)
    monkeypatch.setattr(inc,'read_record',read)
    monkeypatch.setattr(flow_quality,'read_record',read)
    aggregate = flow.aggregate
    db.execute('CREATE TABLE IF NOT EXISTS market_daily(trade_date,scope_id,metric,value)')
    # On the first attempt the newest listing is missing, and an undated
    # side response received after midnight must never be assigned to D2.
    attempts = []
    iso_side = D3+'T00:00:01+08:00'
    def get(*args, **kwargs):
        attempts.append(args[2]['daima'])
        # Same-source total and net match history even when the side sum does not.
        return rec(inc.SIDES,dict(side(),r0_in=6.5,r0_out=5.5),iso_side,args[2]['daima'])
    def fetch(symbol, wanted, depth):
        return {d:(history[d,symbol],rec(inc.HISTORY,[history[d,symbol]],stamp,symbol)[1])
                for d in wanted if (d,symbol) in history and symbol != IPO}
    monkeypatch.setattr(inc,'get',get)
    monkeypatch.setattr(inc,'history',fetch)
    _, errors, _, failed, gaps = inc.capture(db,tmp_path,D1,D2,clock=lambda:datetime.fromisoformat(stamp))
    assert gaps == {D2}
    assert failed==2 and errors
    assert attempts==[STOCK] and not inc.observations(db,D2)[STOCK].get('sides')
    with pytest.raises(ValueError,match='1/2'):
        with db:
            flow.ingest_incremental_day(db,D2,{D1:{}})
    with db:
        assert flow.ingest_incremental_day(db,D1,{D1:{}})==(0,1)
    # Reattempt the missing symbol; retain successes and patch in same-day sides.
    iso_side = D2+'T16:25:00+08:00'
    requests = []
    def retry(symbol, wanted, depth):
        requests.append(symbol)
        return {d:(history[d,symbol],rec(inc.HISTORY,[history[d,symbol]],stamp,symbol)[1]) for d in wanted}
    monkeypatch.setattr(inc,'history',retry)
    inc.capture(db,tmp_path,D1,D2,clock=lambda:datetime.fromisoformat(stamp))
    assert requests == [IPO]
    with db:
        assert flow.ingest_incremental_day(db,D2,{D1:{}})==(2,2)
    assert db.execute('SELECT symbol,return_pct FROM stock_money_flow_daily WHERE trade_date=? ORDER BY symbol',(D2,)).fetchall()==[(STOCK,2.0),(IPO,None)]
    def audit():
        return db.execute("SELECT traded_count,price_differences,tencent_compared,same_day_sides,side_amount_differences "
                          "FROM sina_flow_quality WHERE trade_date=? AND scope_id='ALL_A'",(D2,)).fetchone()
    assert audit()==(2,1,0,2,2)
    assert db.execute("SELECT super_in_minor,super_out_minor,super_amount_minor FROM stock_money_flow_daily "
                      "WHERE trade_date=? AND symbol=?",(D2,STOCK)).fetchone() == (650,550,1000)
    with db:
        inc.add(db,D2,STOCK,'history',rec(inc.HISTORY,[row(D2,2)],D3+'T08:00:00+08:00')[1])
    with db:
        assert flow.ingest_incremental_day(db,D2,{D1:{}})==(1,2)
    assert db.execute("SELECT count(*) FROM sina_flow_observation WHERE symbol=? AND trade_date=? AND kind='history'",(STOCK,D2)).fetchone()==(2,)
    prev = db.execute('SELECT * FROM stock_money_flow_daily ORDER BY trade_date,symbol').fetchall()
    monkeypatch.setattr(inc,'history',fetch)
    inc.capture(db,tmp_path,D2,D2,force=True,clock=lambda:datetime.fromisoformat(iso_side))
    assert db.execute('SELECT completed,retry_for FROM sina_flow_session WHERE trade_date=?',(D2,)).fetchone() == (1,D2)
    assert D2 in inc.pending_sessions(db,D3)
    assert db.execute('SELECT * FROM stock_money_flow_daily ORDER BY trade_date,symbol').fetchall()==prev
    quality_before = audit()
    assert quality_before == (2,1,0,1,1)
    # refresh() skips publication when even one required overlap request fails,
    # despite a saved row still existing for that symbol.
    def fail(*a, **kw):
        raise ValueError('synthetic failure after update')
    monkeypatch.setattr(flow,'RAW',tmp_path)
    clock = lambda:datetime.fromisoformat(D3+'T16:00:00+08:00')
    monkeypatch.setattr(flow,'industries',lambda:{D1:{}})
    with pytest.raises(ValueError,match='缺少成交日'):
        flow.refresh(db,D2,D2,clock=clock)
    assert audit() == quality_before
    assert db.execute('SELECT * FROM stock_money_flow_daily ORDER BY trade_date,symbol').fetchall()==prev
    monkeypatch.setattr(inc,'history',retry)
    requests.clear()
    monkeypatch.setattr(flow,'aggregate',fail)
    with pytest.raises(ValueError,match='synthetic'):
        flow.refresh(db,D2,D2,clock=clock)
    assert requests == [IPO]
    assert db.execute('SELECT completed,retry_for FROM sina_flow_session WHERE trade_date=?',(D2,)).fetchone() == (1,D2)
    assert db.execute('SELECT * FROM stock_money_flow_daily ORDER BY trade_date,symbol').fetchall()==prev
    requests.clear()
    monkeypatch.setattr(flow,'aggregate',aggregate)
    flow.refresh(db,D2,D2,clock=clock)
    assert not requests
    assert db.execute('SELECT completed,retry_for FROM sina_flow_session WHERE trade_date=?',(D2,)).fetchone() == (1,None)
    assert audit() == quality_before

    # A same-session revision invalidates a previous side. It is retried even
    # though the old side observation remains in the immutable inventory.
    monkeypatch.setattr(flow,'archive_beijing_industry',lambda **kw:None)
    history[D3,IPO] = row(D3,2)
    stamp = D3+'T15:40:00+08:00'
    iso_side = D3+'T15:45:00+08:00'
    with db:
        inc.add(db,D3,IPO,'sides',rec(inc.SIDES,side(),D3+'T15:30:00+08:00',IPO)[1])
    with pytest.raises(ValueError,match='当日单边尚缺 1 只'):
        flow.refresh(db,D3,D3,clock=clock)
    assert db.execute('SELECT completed,retry_for FROM sina_flow_session WHERE trade_date=?',(D3,)).fetchone()==(1,D3)
    assert db.execute('SELECT close_snapshot_id,super_in_minor FROM stock_money_flow_daily WHERE trade_date=?',(D3,)).fetchone()==(None,None)
    requests.clear()
    monkeypatch.setattr(inc,'get',lambda *_args, **_kw:rec(inc.SIDES,side(2),iso_side,IPO))
    flow.refresh(db,D3,D3,clock=clock)
    assert requests==[]
    assert db.execute('SELECT completed,retry_for,sides_verified FROM sina_flow_session WHERE trade_date=?',(D3,)).fetchone()==(1,None,1)
    db.close()

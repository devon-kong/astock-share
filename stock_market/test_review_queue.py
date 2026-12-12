from datetime import datetime
from types import SimpleNamespace
import sqlite3
import unittest

from stock_market.review_queue import SCHEMA, reconcile, pick, CN
from stock_market.dragon_history import verify


def sample(day, status='missing_row', family='market_daily', key='turnover'):
    return SimpleNamespace(trade_date=day, group=family, scope='SSE_A', entity='', metric=key, definition='CNY',
                           status=status, detail='test', due_at='')


class QueueTest(unittest.TestCase):
    def test_retry_and_atomic_retirement(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript(SCHEMA)
        first, last = '2025-01-02','2026-12-11'
        now = datetime(2026,12,11,18,30,tzinfo=CN)
        errors = [sample(first),sample(last),sample(last,'not_due','margin_balance')]
        reconcile(db,errors,first,last,now.isoformat(),True)
        self.assertEqual(list(pick(db,last,now)),[(last,'market_daily',0),(first,'market_daily',0)])
        def broken():
            yield sample(last,'valid')
            raise ValueError('interrupted')
        with self.assertRaises(ValueError):
            reconcile(db,broken(),last,last,now.isoformat())
        self.assertEqual(db.execute('SELECT count(*) FROM gap').fetchone()[0],3)
        reconcile(db,[sample(last,'valid'),errors[2]],last,last,now.isoformat())
        self.assertEqual(list(pick(db,last,now)),[(first,'market_daily',0)])
        db.execute("INSERT INTO attempt VALUES (?, 'market_daily',1,?,'2026-12-12T09:00:00+08:00','timeout')",
                   (first,now.isoformat()))
        self.assertEqual(list(pick(db,last,now)),[])
        reconcile(db,[sample(first,'valid')],first,first,now.isoformat())
        self.assertEqual(db.execute('SELECT count(*) FROM attempt').fetchone()[0],0)

    def test_dragon_pages_and_reasons(self):
        day = '2026-12-11'
        def page(i):
            return str(i), dict(success=True,code=0,result=dict(pages=2,count=2,data=[
                dict(TRADE_DATE=day,SECURITY_CODE='600000',TRADE_ID=i,EXPLANATION=str(i))]))
        self.assertEqual(len(verify([page(1),page(2)],day,day)[day]),2)
        for rows in [[page(1)],[page(1),page(1)]]:
            with self.assertRaises(ValueError):
                verify(rows,day,day)
        with self.assertRaises(ValueError):
            verify([page(1),page(2)],'2026-12-10','2026-12-10')

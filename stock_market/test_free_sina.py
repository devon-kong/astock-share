import gzip
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from stock_market.free_sina_capture import HISTORY, original_path, page_url, receipt_path, rows_from
from stock_market.free_sina_stage import aliases, canonical_symbol, setup, stage, verify


class SinaHistoricalStagingTest(unittest.TestCase):
    def make_receipt(self, symbol, page, rows):
        root = self.root
        body = json.dumps(rows).encode()
        digest = sha256(body).hexdigest()
        target = original_path(root, digest)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(gzip.compress(body))
        receipt = receipt_path(root, symbol, page)
        receipt.parent.mkdir(parents=True, exist_ok=True)
        record = dict(sha256=digest, provider=HISTORY, url=page_url(symbol, page),
                      path=target.relative_to(root).as_posix(), fetched_at='2026-12-12T10:42:00+00:00')
        receipt.write_text(json.dumps(record))
        return target

    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.db = setup(self.root)
        self.addCleanup(self.db.close)
        self.rules = aliases({'920946': '830946'})
        self.calendar = {'2024-12-30', '2024-12-31'}

    def row(self, day, close='8.50', net='0.01', total='0.05', ratio='0.0104'):
        row = dict(opendate=day, trade=close, netamount=net, changeratio=ratio)
        row.update({f'r{i}':total if i == 0 else '0' for i in range(4)})
        row.update({f'r{i}_net':net if i == 0 else '0' for i in range(4)})
        return row

    def test_resume_alias_choice_zero_and_provenance(self):
        fresh = '2024-12-31'
        prior = '2024-12-30'
        alternate = self.row(fresh, close='8.52')
        historical = self.row(fresh)
        real_zero = self.row(prior, net='0', total='0', ratio='0')
        self.make_receipt('bj920946', 1, [alternate, real_zero])
        self.assertEqual(stage(self.root,self.db,self.rules,self.calendar), 1)
        self.make_receipt('bj830946', 1, [historical])
        self.assertEqual(stage(self.root,self.db,self.rules,self.calendar), 1)
        self.assertEqual(stage(self.root,self.db,self.rules,self.calendar), 0)
        rows = self.db.execute('SELECT trade_date,symbol,raw_symbol,trade_minor,net_minor,return_pct '
                               'FROM sina_daily ORDER BY trade_date DESC').fetchall()
        self.assertEqual(rows, [(fresh,'bj830946','bj830946',850,1,1.04), (prior,'bj830946','bj920946',850,0,0)])
        self.assertEqual(verify(self.root,self.db,self.rules,self.calendar)['staged_rows'], 3)
        self.db.execute("UPDATE sina_daily SET net_minor=2 WHERE trade_date='2024-12-31'")
        self.db.commit()
        with self.assertRaisesRegex(ValueError, 'preferred alias differs'):
            verify(self.root,self.db,self.rules,self.calendar)

    def test_retains_rejected_row_and_fails_tampered_body(self):
        path = self.make_receipt('sz000001', 1, [self.row('2024-12-31'), self.row('2024-12-29')])
        self.assertEqual(stage(self.root,self.db,self.rules,self.calendar), 1)
        self.assertEqual(verify(self.root,self.db,self.rules,self.calendar)['rejected_rows'], 1)
        path.write_bytes(gzip.compress(b'[]'))
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            verify(self.root,self.db,self.rules,self.calendar)

    def test_pagination_and_pit_code_boundary(self):
        sample = json.dumps([self.row('2024-12-30')]).encode()
        with self.assertRaisesRegex(ValueError, 'unordered or repeated'):
            rows_from(sample, '2024-12-30')
        self.assertEqual(rows_from(b'null'), [])
        self.assertEqual(canonical_symbol('sz001914','2019-12-15',self.rules), 'sz000043')
        self.assertEqual(canonical_symbol('sz000043','2019-12-16',self.rules), 'sz001914')
        self.assertEqual(canonical_symbol('sh601360','2018-02-27',self.rules), 'sh601313')
        self.assertEqual(canonical_symbol('sh601313','2018-02-28',self.rules), 'sh601360')


if __name__ == '__main__':
    unittest.main()

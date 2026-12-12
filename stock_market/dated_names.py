"""Extract dated Shenzhen security names from the exchange daily workbook."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
import re
import sqlite3
import warnings

import openpyxl

from .sources import ROOT, SZSE, get, read_archive, atomic_bytes


def extract(body,day,count):
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore",category=UserWarning,module="openpyxl")
        book = openpyxl.load_workbook(BytesIO(body),read_only=True)
    try:
        sheet = book.active
        sheet.reset_dimensions()
        rows = iter(sheet.values)
        titles = next(rows)
        cols = [titles.index(k) for k in ('交易日期','证券代码','证券简称')]
        names = {}
        for row in rows:
            stamp,code,name = (row[i] for i in cols)
            if stamp != day or not isinstance(code,str):
                raise ValueError("日期或代码不符")
            if not re.fullmatch(r'(?:00|30)\d{4}', code):
                continue
            if code in names or not isinstance(name,str) or not name.strip():
                raise ValueError("重复代码或空名称")
            names[code] = name.strip()
        if len(names)!=count:
            raise ValueError(f'上市家数不符 {len(names)}/{count}')
        return names
    finally:
        book.close()


def backfill(start,end,acquire):
    with closing(sqlite3.connect((ROOT/'data/market.sqlite').as_uri()+'?mode=ro',uri=True)) as db:
        jobs = db.execute("""SELECT trade_date,value FROM market_daily WHERE scope_id='SZSE_A' AND metric='listed_count'
            AND trade_date BETWEEN ? AND ? AND value IS NOT NULL ORDER BY trade_date DESC""",(start,end)).fetchall()
    directory = ROOT/'data/raw'
    local = directory/'hs-breadth/manifest.json'
    legacy = json.loads(local.read_bytes())['shenzhen'] if local.exists() else {}
    def one(job):
        day,count = job
        dest = directory/'dated-names'/(day+'.json')
        try:
            if dest.exists():
                record = json.loads(dest.read_bytes())['source']
            elif day in legacy:
                record = legacy[day]
            elif acquire:
                _,s = get('SZSE-security-daily','https://www.szse.cn/api/report/ShowReport',
                         dict(SHOWTYPE='xlsx',CATALOGID='1815_stock_snapshot' if day>='2025-12-01' else '1815_stock',TABKEY='tab1',
                              txtBeginDate=day,txtEndDate=day),SZSE)
                record = vars(s)
            else:
                raise ValueError('缺原件')
            body = read_archive(record['path'])
            if sha256(body).hexdigest()!=record['digest']:
                raise ValueError('原件哈希不符')
            names = extract(body,day,count)
            payload = json.dumps(dict(day=day,source=record,names=names),ensure_ascii=False,sort_keys=True).encode()
            if not dest.exists() or dest.read_bytes()!=payload:
                atomic_bytes(dest,payload)
            print(day,len(names),flush=True)
            return True
        except Exception as exc:
            print(day,'FAIL',str(exc)[:130],flush=True)
            return False
    with ThreadPoolExecutor(3) as pool:
        return sum(pool.map(one,jobs))==len(jobs) and bool(jobs)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for flag in ('--start','--end'):
        parser.add_argument(flag,type=date.fromisoformat,required=True)
    parser.add_argument('--acquire',action='store_true')
    args=parser.parse_args()
    raise SystemExit(int(not backfill(args.start.isoformat(),args.end.isoformat(),args.acquire)))

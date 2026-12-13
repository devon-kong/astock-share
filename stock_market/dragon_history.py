"""Backfill only verified daily Dragon/Tiger disclosures. Keep every contributing page."""
import argparse
from collections import defaultdict
from contextlib import closing
from datetime import date
from hashlib import sha256
import json
import re
import sqlite3

from .payload_codec import decode_payload_json
from .review_facts import build_close_package, publish
from .sources import ROOT, get, atomic_bytes

URL = 'https://datacenter-web.eastmoney.com/api/data/v1/get'


def verify(pages, start, end):
    result = defaultdict(list)
    seen = set()
    counts = set()
    for ref, data in pages:
        report = data.get('result')
        if not data.get('success') or data.get('code') != 0 or not report or report['pages'] != len(pages):
            raise ValueError('龙虎榜返回页数或状态不符')
        counts.add(report['count'])
        for row in report['data']:
            day = row['TRADE_DATE'][:10]
            code = row['SECURITY_CODE']
            key = (day,row['TRADE_ID'])
            if (not start <= day <= end or not re.fullmatch(r'[0-9]{6}',code)
                    or not row['TRADE_ID'] or key in seen or not row.get('EXPLANATION')):
                raise ValueError(f'{day} 日期、证券、上榜原因或记录唯一性不符')
            result[day].append((code,ref))
            seen.add(key)
    if counts != {len(seen)}:
        raise ValueError('龙虎榜跨页条数不符')
    return result


def history(start,end,offline=False):
    base = ROOT/'data'
    manifest = base/'raw'/'dragon-history'/f'{start}_{end}.json'
    if not offline:
        refs = []
        for page in range(1,201):
            body, source = get('Eastmoney-dragon', URL, dict(reportName='RPT_DAILYBILLBOARD_DETAILSNEW',
                columns='ALL',filter=f"(TRADE_DATE>='{start}')(TRADE_DATE<='{end}')",
                pageNumber=page,pageSize=500,sortColumns='TRADE_DATE,TRADE_ID',sortTypes='1,1',source='WEB',client='WEB'),
                refresh=True,pointer=False)
            p = manifest.parent/(source.digest+'.json')
            if not p.exists():
                atomic_bytes(p,body)
            refs.append([source.digest,source.fetched,source.url])
            info = json.loads(body)['result']
            if not info or page>=info['pages']:
                break
    else:
        refs = json.loads(manifest.read_bytes())
    pages = []
    for digest,stamp,url in refs:
        if not re.fullmatch('[a-f0-9]{64}',digest) or not url.startswith(URL+'?'):
            raise ValueError('龙虎榜原件索引不符')
        p = manifest.parent/(digest+'.json')
        body = p.read_bytes()
        if sha256(body).hexdigest() != digest:
            raise ValueError('龙虎榜原件校验失败')
        pages.append((p.relative_to(base).as_posix(),json.loads(body)))
    result = verify(pages,start,end)
    if not offline:
        atomic_bytes(manifest,json.dumps(refs).encode())
    return result,max(x[1] for x in refs)


def backfill(start,end,offline=False):
    path = ROOT/'data/market.sqlite'
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
        days = [r[0] for r in db.execute("""SELECT day FROM calendar_day WHERE calendar_code='SSE'
            AND session IN ('full','half') AND day BETWEEN ? AND ? ORDER BY day""",(start,end))]
        existing = {d:decode_payload_json(p) for d,p in db.execute("SELECT trade_date,payload FROM vra_review_close WHERE kind='shortline_facts'")}
    if not days:
        raise ValueError('无交易日历')
    missing = []
    for year in sorted({d[:4] for d in days},reverse=True):
        block = [d for d in days if d.startswith(year)]
        try:
            batches,stamp = history(block[0],block[-1],offline)
            if batches.keys()-set(block):
                raise ValueError('出现非交易日')
        except Exception as exc:
            print(year,str(exc)[:180],flush=True)
            missing.extend(block)
            continue
        written = 0
        for day in block:
            old = existing.get(day,{})
            rows = batches.get(day)
            if not rows:
                missing.append(day)
                continue
            n, stocks = len(rows),len({r[0] for r in rows})
            if old.get('dragon_rows') not in (None,n) or old.get('dragon_stocks') not in (None,stocks):
                missing.append(day)
                continue
            if old.get('dragon_detail_available') and old.get('dragon_detail_pointer') and old.get('dragon_stocks')==stocks and old.get('dragon_rows')==n:
                continue
            evidence = [dict(field='dragon_tiger_market_'+field,value=v,period=day,raw_ref=ref)
                        for ref in sorted({r[1] for r in rows}) for field,v in [('count',n),('stocks',stocks)]]
            env = dict(status='ok',script='em_daily_dragon_tiger',fetched_at=stamp,evidence=evidence)
            facts = build_close_package(dict(saved_at=stamp,page=dict(blocks=[dict(id='dragon',status='ok',envelope=env)])),day)
            written += publish(path,facts,content_only=True,fill_only=True)['written']
        print(year,len(block),'written',written,'unresolved',len([d for d in missing if d.startswith(year)]),flush=True)
    print('missing_or_conflicting',missing)
    return bool(missing)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('--start','--end'):
        parser.add_argument(flag,type=date.fromisoformat,required=True)
    parser.add_argument('--offline',action='store_true')
    args = parser.parse_args()
    raise SystemExit(int(backfill(args.start.isoformat(),args.end.isoformat(),args.offline)))

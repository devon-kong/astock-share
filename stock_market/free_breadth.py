"""Fill missing SZSE breadth from the official daily workbook and the independent roster."""
from collections import Counter
from datetime import date, datetime, timezone
from hashlib import sha256

from . import objects
from .breadth import insert_missing_count
from .free_roster_checks import shenzhen_securities
from .pipeline import snapshot
from .sina_incremental import universe_evidence
from .sources import Snapshot


def counts(day, securities, expected, prices, listed, turnover):
    roster = {k[2:]:v for k,v in expected.items() if k.startswith('sz')}
    if listed != len(roster) or securities.keys() != roster.keys():
        raise ValueError(f'{day} 深市挂牌范围不一致')
    if not turnover or abs(sum(r[2] for r in securities.values()) - turnover) > listed * 10_000:
        raise ValueError(f'{day} 深市成交额不一致')
    out = Counter()
    for code,(active,close,_,previous,rate,name) in securities.items():
        traded, change = roster[code]
        if active != traded:
            raise ValueError(f'{day} {code} 停牌状态不一致')
        if not active:
            out['suspended_count'] += 1
        elif prices[code+'.SZ']['CLOSE_PRICE']*100 != close:
            raise ValueError(f'{day} {code} 收盘不一致')
        elif change is None and name.startswith('N'):
            out['unclassified_count'] += 1
        elif previous is None or rate is None or change is None or (rate>0)-(rate<0)!=(change>0)-(change<0):
            raise ValueError(f'{day} {code} 涨跌方向不一致')
        else:
            out['up_count' if rate>0 else 'down_count' if rate<0 else 'flat_count'] += 1
    return {k:out[k] for k in ('up_count','down_count','flat_count','suspended_count','unclassified_count')}


def apply(db, root, record, body):
    day = record['day']
    url = ('https://www.szse.cn/api/report/ShowReport?SHOWTYPE=xlsx&CATALOGID=1815_stock_snapshot'
           f'&TABKEY=tab1&txtBeginDate={day}&txtEndDate={day}')
    digest = sha256(body).hexdigest()
    if (date.fromisoformat(day).isoformat()!=day or day<'2015-01-01' or record['url']!=url
            or digest!=record['sha256']):
        raise ValueError('深交所逐股快照标识不一致')
    metrics = dict(db.execute("SELECT metric,value FROM market_daily WHERE trade_date=? AND scope_id='SZSE_A'",(day,)))
    expected, prices, _ = universe_evidence(db,root/'data/raw',day)
    values = counts(day,shenzhen_securities(body,day),expected,prices,metrics['listed_count'],metrics['turnover'])
    if any(metrics.get(k) not in (None,v) for k,v in values.items()):
        raise ValueError('已有广度事实与新原件冲突')
    if all(metrics.get(k) is not None for k in values):
        return 0
    path = f'data/raw/SZSE-security-daily/{digest}.raw'
    objects.write_capture(root,root/path,body,None,b'')
    sid = snapshot(db,Snapshot('SZSE-security-daily',url,path,digest,datetime.now(timezone.utc).isoformat()))
    for metric,value in values.items():
        insert_missing_count(db,'SZSE_A',day,metric,value,sid,'深交所逐股日报与挂牌家数、成交额、东财收盘、停牌及涨跌方向交叉核验，首日单列。')
    return sum(metrics.get(k) is None for k in values)


def apply_tdx(db, root, archive, days, digest, url):
    """Cross-check Eastmoney same-day returns with public unadjusted TDX bars."""
    from hashlib import file_digest
    from pathlib import PureWindowsPath
    from struct import iter_unpack
    from zipfile import ZipFile
    import re
    import json

    with archive.open('rb') as f:
        if file_digest(f,'sha256').hexdigest()!=digest:
            raise ValueError('通达信行情包校验失败')
    selected={int(day.replace('-','')):day for day in days}
    bars={day:{} for day in days}
    with ZipFile(archive) as z:
        for item in z.namelist():
            symbol=PureWindowsPath(item).stem.lower()
            if not re.fullmatch(r'(?:sh6|bj9)[0-9]{5}',symbol) or not item.endswith('.day'):
                continue
            for stamp,_,_,_,close,amount,volume,_ in iter_unpack('<5If2I',z.read(item)):
                if stamp in selected:
                    rows=bars[selected[stamp]]
                    if symbol in rows or min(close,amount,volume)<=0:
                        raise ValueError('通达信同日代码重复或无有效报价')
                    rows[symbol]=(close,amount,volume)
    written=0
    for day in days:
        if not '2025-10-09'<=day or date.fromisoformat(day).isoformat()!=day:
            raise ValueError('仅适用于北交所换码后')
        expected,prices,refs=universe_evidence(db,root/'data/raw',day)
        for venue,scope in [('sh','SSE_A'),('bj','BSE_TOTAL')]:
            metrics=dict(db.execute('SELECT metric,value FROM market_daily WHERE trade_date=? AND scope_id=?',(day,scope)))
            securities={k:v for k,v in expected.items() if k.startswith(venue)}
            traded={k for k,(t,_) in securities.items() if t}
            observed={k:v for k,v in bars[day].items() if k.startswith(venue)}
            if traded!=observed.keys() or len(securities)!=metrics['listed_count']:
                raise ValueError('通达信与独立交易集合不符')
            turnover=metrics['turnover']
            if not turnover or not .995<=sum(x[1] for x in observed.values())*100/turnover<=1.005:
                raise ValueError('通达信分所日成交不符')
            values=dict(up_count=0,down_count=0,flat_count=0,suspended_count=len(securities)-len(traded),unclassified_count=0)
            for code,(close,_,_) in observed.items():
                if prices[code[2:]+'.'+venue.upper()]['CLOSE_PRICE']*100!=close:
                    raise ValueError('通达信与独立收盘价不符')
                change=securities[code][1]
                if change is None:
                    raise ValueError('成交股票缺少可比涨跌幅')
                values['up_count' if change>0 else 'down_count' if change<0 else 'flat_count']+=1
            if any(metrics.get(k) not in (None,v) for k,v in values.items()):
                raise ValueError('已有事实冲突')
            if all(metrics.get(k) is not None for k in values):
                continue
            proof=dict(trade_date=day,scope=scope,archive_url=url,archive_sha256=digest,
                       bars=observed,valuations=refs['valuations'],counts=values)
            raw=json.dumps(proof,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
            key=sha256(raw).hexdigest()
            path=f'data/raw/TDX-breadth/{key}.raw'
            objects.write_capture(root,root/path,raw,None,b'')
            sid=snapshot(db,Snapshot('TDX-breadth',f'{url}#{day}-{scope}',path,key,datetime.now(timezone.utc).isoformat()))
            for k,v in values.items():
                insert_missing_count(db,scope,day,k,v,sid,'东财同日涨跌幅，通达信逐股收盘与成交名单一致，交易所挂牌和成交额核验。')
                written+=metrics.get(k) is None
    return written

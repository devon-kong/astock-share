"""Load official daily channel totals when the merged Connect archive lags."""
import argparse
import json

from .pipeline import calendar_dates, connect_db, seed
from .sources import CHANNELS, ROOT, from_cny, get


def channel_total(code, day, refresh=False):
    south = code.endswith('SOUTH')
    currency = CHANNELS[code][1]
    if code.startswith('SH'):
        if south:
            body, source = get('SSE-connect','https://query.sse.com.cn/ggt/getQuatationInfo.do',
                               {'tradeDate':day.replace('-','')},'https://www.sse.com.cn/',refresh)
        else:
            body, source = get('SSE-connect','https://query.sse.com.cn/commonSoaQuery.do',
                               {'sqlId':'FW_HGTZL_HGTSCSJ_HGTCJGK_MRTJ','tradeDate':day.replace('-','')},
                               'https://www.sse.com.cn/',refresh)
        rows = json.loads(body)['result']
        if len(rows)!=1:
            raise ValueError(f'{day} {code} 未取得交易所日表')
        row, = rows
        observed = row['TRADE_DATE'] if south else row['tradeDate']
        if observed.replace('-','') != day.replace('-',''):
            raise ValueError(f'{code} 日期不符 {observed}')
        fields = [row['BUY_AMOUNT'],row['SELL_AMOUNT'],row['TOTAL_AMOUNT']] if south else [None,None,row['totalAmount']]
    else:
        catalog = 'SGT_GGTJYRB' if south else 'SGT_SGTJYRB'
        body, source = get('SZSE-connect','https://www.szse.cn/api/report/ShowReport/data',
                           dict(SHOWTYPE='JSON',CATALOGID=catalog,TABKEY='tab1',txtDate=day),
                           'https://www.szse.cn/',refresh)
        report, = json.loads(body)
        meta = report['metadata']
        if meta['catalogid']!=catalog or meta['subname']!=day:
            raise ValueError(f'{day} {code} 报表标识或日期不符')
        values = {r['label']:r['je' if south else 'total'] for r in report['data']}
        fields = ([values['当日买入交易金额（亿元港币）'],values['当日卖出交易金额（亿元港币）'],values['当日交易总额（亿元港币）']]
                  if south else [None,None,values['当日交易总额（亿元人民币）']])
    buy,sell,total = [from_cny(v,10**8) for v in fields]
    # Each field is separately displayed to 0.01 hundred million.
    if total is None or total<=0 or (south and (min(buy,sell)<0 or abs(total-buy-sell)>100_000_000)):
        raise ValueError(f'{code} 交易所买卖额与成交额不符')
    return [((code,day,'channel_total',currency,buy,sell,total,'available' if south else 'not_disclosed'),source)]


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('day')
    args=parser.parse_args()
    if args.day<'2024-08-19':
        parser.error('适用于 2024-08-19 起的新披露口径')
    records = {code:channel_total(code,args.day,True) for code in CHANNELS}
    with connect_db(ROOT/'data/market.sqlite') as db:
        seed(db,{},records,calendar_dates(args.day),args.day,{args.day})

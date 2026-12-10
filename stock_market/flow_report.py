"""Export paired trading-day observations and descriptive flow/return correlations."""
import argparse
import sqlite3

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from .money_flow import BUCKETS, gross_sql
from .industry_flow import industry_payload, industry_csv
from .sources import ROOT, atomic_bytes

INDICES = [
    ('ALL_A','全国 A 股','399317','国证 A 指'),
    ('SSE_A','沪市 A 股','000001.SH','上证综指'),
    ('SZSE_A','深市 A 股','399001.SZ','深证成指'),
    ('BSE_TOTAL','北交所','899050.BJ','北证 50'),
]
OUT = ROOT / 'output/money-flow'
NET = '全单净流入（亿元）'
BUY = '单边流入（亿元）'
SELL = '单边流出（亿元）'
MARGIN = '融资买入（亿元）'
MNET = '融资净买入（亿元）'
RATE = '指数当日涨跌幅（%）'
TOMORROW = '指数次日涨跌幅（%）'
SHARE = '净流入占交易所成交额（%）'
CONNECT = ('北向成交额（亿元人民币）','南向买入额（亿港元）','南向净买入额（亿港元）')
BINS = ['超大单','大单','小单','散单']


def gross_coverage(db, start, end):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='stock_money_flow_daily'").fetchone():
        return pd.DataFrame(columns=['trade_date','scope_id','stocks','snapshots','complete','buckets','gross'])
    known = [f'({b}_in_minor IS NOT NULL AND {b}_out_minor IS NOT NULL)' for b in BUCKETS]
    ranked = 'rank_in_minor' in {r[1] for r in db.execute('PRAGMA table_info(stock_money_flow_daily)')}
    gross = gross_sql('in','rank' if ranked else None)
    counts = pd.read_sql_query(f"""SELECT trade_date,scope_id,count(*) AS stocks,
        count(close_snapshot_id) AS snapshots,sum({' AND '.join(known)}) AS complete,
        sum({'+'.join(known)}) AS buckets,count({gross}) AS gross
        FROM stock_money_flow_daily NOT INDEXED WHERE trade_date BETWEEN ? AND ?
        GROUP BY trade_date,scope_id""", db, params=(start,end))
    venues = counts.groupby('trade_date')
    complete_days = venues.scope_id.nunique().eq(3)
    national = venues[['stocks','snapshots','complete','buckets','gross']].sum().loc[complete_days].reset_index()
    national['scope_id'] = 'ALL_A'
    return pd.concat([counts,national],ignore_index=True)


def data(db, start, end):
    dates = pd.Index([r[0] for r in db.execute("SELECT day FROM calendar_day WHERE calendar_code='SSE' "
                     "AND session IN ('full','half') AND day BETWEEN ? AND ? ORDER BY day",(start,end))],name='trade_date')
    flow = pd.read_sql_query("SELECT * FROM market_money_flow_daily WHERE dimension IN ('national','market') "
                             "AND trade_date BETWEEN ? AND ?",db,params=(start,end))
    indices = pd.read_sql_query("""SELECT index_id,trade_date,100*(close_points/previous_close_points-1) ret
        FROM index_daily UNION ALL SELECT benchmark_code,trade_date,
        100*(close_points/lag(close_points) over(partition by benchmark_code order by trade_date)-1)
        FROM benchmark_close_daily""",db)
    financing = pd.read_sql_query('SELECT * FROM margin_flow_daily',db)
    channels = pd.read_sql_query("""SELECT trade_date,channel,turnover_minor,buy_minor,net_buy_minor
        FROM connect_daily_analysis WHERE product_scope='channel_total' AND trade_date BETWEEN ? AND ?""",
        db,params=(start,end))
    venue = pd.read_sql_query("""SELECT trade_date,scope_id,value FROM market_daily WHERE metric='turnover'
        AND scope_id IN ('SSE_A','SZSE_A','BSE_TOTAL')""",db)
    tables = []
    for scope,name,idx,benchmark in INDICES:
        f = flow[flow.scope_id==scope].set_index('trade_date').reindex(dates)
        ret = indices[indices.index_id==idx].set_index('trade_date').ret.reindex(dates)
        national = scope=='ALL_A'
        v = venue if national else venue[venue.scope_id==scope]
        turn = v.groupby('trade_date').value.sum(min_count=3 if national else 1)
        part = financing if national else financing[financing.scope_id==scope.split('_')[0]]
        margin = part.groupby('trade_date')[['buy_minor','net_minor']].sum(min_count=3 if national else 1)
        out = pd.DataFrame(index=dates)
        out['市场'],out['指数'] = name,benchmark
        out[RATE],out[TOMORROW] = ret,ret.shift(-1)
        out[BUY] = gross_series(f,'in')
        out[SELL] = gross_series(f,'out')
        out[NET],out[SHARE] = f.net_minor/1e10,100*f.net_minor/turn
        for b,label in zip(BUCKETS,BINS):
            out[label+'净流入（亿元）'] = f[b+'_net_minor']/1e10
        out['超大单与大单合计净流入（亿元）'] = (f.super_net_minor+f.large_net_minor)/1e10
        out[MARGIN],out[MNET] = margin.buy_minor/1e10,margin.net_minor/1e10
        prefixes = {'ALL_A':['SH','SZ'], 'SSE_A':['SH'], 'SZSE_A':['SZ'], 'BSE_TOTAL':[]}[scope]
        for name,direction,field in zip(CONNECT,('NORTH','SOUTH','SOUTH'),('turnover_minor','buy_minor','net_buy_minor')):
            eligible = channels[channels.channel.isin([p+'_'+direction for p in prefixes])]
            out[name] = eligible.groupby('trade_date')[field].sum(min_count=max(1,len(prefixes)))/1e10
        out['有成交记录的股票数'] = f.traded_count
        out['分档成交合计与交易所成交额之比'] = f[[b+'_amount_minor' for b in BUCKETS]].sum(axis=1,min_count=4)/turn
        tables.append(out)
    return pd.concat(tables).rename_axis('日期').reset_index()


def gross_series(frame, side):
    four = frame[[b+'_'+side+'_minor' for b in BUCKETS]].sum(axis=1,min_count=4)
    direct = 'gross_'+side+'_minor'
    return (frame[direct].fillna(four) if direct in frame else four)/1e10


def statistics(daily):
    statistics = []
    signals = [BUY,NET,SHARE,'超大单与大单合计净流入（亿元）',*[label+'净流入（亿元）' for label in BINS],MARGIN,MNET,*CONNECT]
    for market, venue in daily.groupby('市场',sort=False):
        years = venue['日期'].str[:4]
        windows = [('全期',venue),*((y,venue[years==y]) for y in sorted(years.unique()))]
        if market in ('全国 A 股','北交所'):
            windows.append(('剔除北交所异常日',venue[venue['日期']!='2026-04-15']))
        for window,subset in windows:
            for signal in signals:
                for target in (RATE,TOMORROW):
                    paired = subset[[signal,target]].dropna()
                    if target==TOMORROW and window.isdigit():
                        # Both signal and outcome must belong to the same year.
                        paired = paired.drop(subset.index[-1],errors='ignore')
                    n = len(paired)
                    x,y = paired[signal],paired[target]
                    statistics.append([market,window,signal,target,n,x.corr(y) if n>1 else None,
                                       x.rank().corr(y.rank()) if n>1 else None])
    return pd.DataFrame(statistics,columns=['市场','区间','资金指标','收益区间','配对天数','Pearson','Spearman'])


def dashboard_payload(db, industry_output=None):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='market_money_flow_daily'").fetchone():
        return None
    start, end = db.execute("SELECT min(trade_date),max(trade_date) FROM market_money_flow_daily").fetchone()
    if not start:
        return None
    daily = data(db,start,end)
    measures = [NET, BUY, SELL, RATE, TOMORROW, MARGIN, MNET, SHARE, *[b+'净流入（亿元）' for b in BINS]]
    by_market = {}
    for scope, name, _, benchmark in INDICES:
        market = daily[daily['市场']==name].set_index('日期')[measures].round(8)
        rows = market.astype(object).where(market.notna(),None)
        margin_dates = market[MARGIN].dropna().index
        by_market[scope] = dict(name=name,benchmark=benchmark,rows=dict(zip(rows.index,rows.values.tolist())),
                                marginThrough=max(margin_dates,default=None),buckets={},grossCoverage={})
    for row in gross_coverage(db,start,end).itertuples(index=False):
        by_market[row.scope_id]['grossCoverage'][row.trade_date] = [row.stocks,row.complete,row.buckets,row.gross]
    bucket_columns = [f'{b}_{measure}_minor' for b in BUCKETS for measure in ('in','out','amount')]
    for day,scope,*amounts in db.execute('SELECT trade_date,scope_id,'+','.join(bucket_columns)+
            " FROM market_money_flow_daily WHERE dimension IN ('market','national') ORDER BY trade_date"):
        by_market[scope]['buckets'][day] = [None if v is None else round(v/1e10,6) for v in amounts]
    stats = statistics(daily)
    summary = stats[(stats['资金指标'].isin([NET,BUY,MARGIN])) & (stats['区间']=='全期')]
    correlations = {}
    for _,name,_,_ in INDICES:
        correlations[name] = {signal: {target:[int(n),None if pd.isna(r) else round(r,6)]
            for target,n,r in summary.loc[(summary['市场']==name)&(summary['资金指标']==signal),
                                           ['收益区间','配对天数','Pearson']].itertuples(index=False,name=None)}
            for signal in (NET,BUY,MARGIN)}
    groups = {'board':{}}
    names = {}
    direct = 'gross' if 'gross_in_minor' in {r[1] for r in db.execute('PRAGMA table_info(market_money_flow_daily)')} else None
    for day,dimension,scope,net,buy,sell in db.execute(f"""SELECT trade_date,dimension,scope_id,net_minor,
            {gross_sql('in',direct)},{gross_sql('out',direct)}
            FROM market_money_flow_daily WHERE dimension='board' ORDER BY trade_date,scope_id"""):
        key = names.setdefault(scope,len(names))
        amounts = [None if v is None else round(v/1e10,4) for v in (net,buy,sell)]
        groups[dimension].setdefault(day,[]).append([key,*amounts])
    industry = industry_payload(db, start, end)
    if industry_output is not None:
        atomic_bytes(industry_output, industry_csv(industry).to_csv(index=False, float_format='%.8f').encode('utf-8-sig'))
    return dict(start=start,end=end,markets=by_market,stats=correlations,groups=groups,names=list(names),industry=industry)


def write_csv(frame, filename):
    atomic_bytes(OUT/filename,frame.to_csv(index=False,float_format='%.8f').encode('utf-8-sig'))


def historical_gross_rows(db, start, end):
    ranked = 'rank_snapshot_id' in {r[1] for r in db.execute('PRAGMA table_info(stock_money_flow_daily)')}
    direct = 'rank' if ranked else None
    rank_id = 'f.rank_snapshot_id' if ranked else 'NULL'
    known = '+'.join(f'({b}_in_minor IS NOT NULL)' for b in BUCKETS)
    return pd.read_sql_query(f"""SELECT trade_date AS 日期,symbol AS 股票代码,industry AS 行业,
        printf('%.2f',({gross_sql('in',direct)})/100.0) AS '全单流入（元）',
        printf('%.2f',({gross_sql('out',direct)})/100.0) AS '全单流出（元）',
        {known} AS 已确定分档数,
        CASE WHEN close_snapshot_id IS NOT NULL THEN '个股收盘归档'
             WHEN {rank_id} IS NOT NULL THEN '收盘排行归档' ELSE '成交额与净额唯一确定' END AS 依据,
        s.source_url AS 来源
        FROM stock_money_flow_daily AS f
        JOIN source_snapshot AS s ON s.snapshot_id=coalesce(close_snapshot_id,{rank_id},f.snapshot_id)
        WHERE trade_date BETWEEN ? AND ? AND (close_snapshot_id IS NULL OR s.provider='Sina-moneyflow-close-Wayback')
        AND ({gross_sql('in',direct)}) IS NOT NULL AND ({gross_sql('out',direct)}) IS NOT NULL
        ORDER BY trade_date,symbol""", db, params=(start,end))


def report(start,end):
    OUT.mkdir(parents=True,exist_ok=True)
    with sqlite3.connect((ROOT/'data/market.sqlite').as_uri()+'?mode=ro',uri=True) as db:
        daily = data(db,start,end)
        dims = pd.read_sql_query("SELECT * FROM market_money_flow_daily WHERE trade_date BETWEEN ? AND ? "
                                 "ORDER BY trade_date,dimension,scope_id",db,params=(start,end))
        industry = industry_payload(db, start, end)
        coverage = gross_coverage(db,start,end)
        recovered = historical_gross_rows(db,start,end)
    write_csv(recovered,'历史单边资金回补明细.csv')
    write_csv(coverage.rename(columns=dict(trade_date='日期',scope_id='市场',stocks='记录股票数',
              snapshots='有完整收盘快照股票数',complete='四档完整股票数',buckets='买卖双边已确定档数',gross='全单买卖总额已确定股票数')),
              '历史单边资金覆盖.csv')
    write_csv(industry_csv(industry),'行业资金与价格逐日.csv')
    output = dims[['trade_date','dimension','scope_id','stock_count','traded_count']].copy()
    output.columns = ['日期','维度','范围','记录股票数','有成交记录的股票数']
    output['维度'] = output['维度'].map(dict(market='市场',national='全国',board='板块',industry='行业'))
    output[NET] = dims.net_minor/1e10
    for side,column in [('in',BUY),('out',SELL)]:
        output[column] = gross_series(dims,side)
    for bucket,label in zip(BUCKETS,BINS):
        for side,title in [('net','净流入'),('in','流入'),('out','流出'),('amount','成交额')]:
            output[label+title+'（亿元）'] = dims[bucket+'_'+side+'_minor']/1e10
    write_csv(output,'各维度逐日资金.csv')
    results = statistics(daily)
    write_csv(daily,'逐日资金与收益.csv')
    write_csv(results,'相关系数.csv')
    same = results[(results['区间']=='全期') & (results['收益区间']==RATE)]
    nets = same[same['资金指标']==NET].set_index('市场')
    summary = nets[['配对天数','Pearson','Spearman']].copy()
    summary.columns = ['净额样本','净额同期 r','净额同期秩相关']
    for col, key, lag in [('净额与次日 r',NET,TOMORROW),('融资买入同期 r',MARGIN,RATE),('融资净买入同期 r',MNET,RATE)]:
        selected = results[(results['区间']=='全期') & (results['收益区间']==lag) & (results['资金指标']==key)]
        summary[col] = selected.set_index('市场').Pearson
    chart = make_subplots(rows=2,cols=2,subplot_titles=[v[3] for v in INDICES],
                          horizontal_spacing=.10,vertical_spacing=.16)
    latest = daily[daily['日期']==daily['日期'].max()][['市场','指数',BUY,SELL,NET,RATE]].set_index('市场')
    for i,(_,market,_,_) in enumerate(INDICES):
        v = daily[daily['市场']==market]
        row,col = i//2+1,i%2+1
        for yr,g in v.groupby(v['日期'].str[:4]):
            chart.add_trace(go.Scatter(x=g[NET],y=g[RATE],text=g['日期'],name=yr,legendgroup=yr,
                    showlegend=i==0,mode='markers',marker=dict(color='#096a78' if yr=='2025' else '#c57236',
                    opacity=.62,size=5),hovertemplate='%{text}<br>净额 %{x:.2f} 亿元<br>涨跌 %{y:.2f}%<extra></extra>'),row=row,col=col)
        chart.update_xaxes(title='净流入（亿元）',row=row,col=col)
        chart.update_yaxes(title='日涨跌幅（%）',row=row,col=col)
    chart.update_layout(height=650,template='plotly_white',margin=dict(l=50,r=20,t=45,b=35),legend=dict(orientation='h'))
    def table(frame):
        return frame.to_html(float_format=lambda x:f'{x:,.3f}',border=0,na_rep='未披露')
    y = results[(results['区间'].str.fullmatch(r'\d{4}')) & (results['资金指标']==NET) & (results['收益区间']==RATE)]
    adjusted = results[(results['区间']=='剔除北交所异常日') & (results['资金指标']==NET) & (results['收益区间']==RATE)]
    finance_n = same[same['资金指标']==MARGIN]['配对天数']
    gross = same[same['资金指标']==BUY]
    gross_n = int(gross['配对天数'].min())
    summary['单边流入样本'] = gross.set_index('市场')['配对天数']
    summary['单边流入同期 r'] = gross.set_index('市场').Pearson
    html = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>沪深京资金流向与指数涨跌</title><style>body{{font:16px/1.7 system-ui,sans-serif;color:#182d37;max-width:1040px;margin:36px auto;padding:0 18px}}
    h1,h2{{line-height:1.35}}h2{{margin-top:2em}} .tbl{{overflow:auto}}table{{border-collapse:collapse;white-space:nowrap;font-variant-numeric:tabular-nums}}
    th,td{{padding:7px 13px;border-bottom:1px solid #dae4e7;text-align:right}}th:first-child{{text-align:left}}thead{{background:#edf4f4}}
    a{{color:#096a78}}</style><h1>沪深京资金流向与指数涨跌</h1><p>{daily['日期'].min()} 至 {daily['日期'].max()}，人民币亿元。</p>
    <p>四个市场的全单净流入与当日指数涨跌均呈正相关，同期 Pearson 为 {nets.Pearson.min():.2f} 至 {nets.Pearson.max():.2f}。
    将收益移至下一交易日，相关系数为 {summary['净额与次日 r'].min():.2f} 至 {summary['净额与次日 r'].max():.2f}。当日资金和价格都来自当日成交，不能据此推断资金领先价格。</p>
    <h2>同日与次日的关系</h2><div class="tbl">{table(summary)}</div>
    <p>指数收益按收盘相对上一交易日收盘计算。Spearman 使用平均秩，降低极端金额对结果的影响。融资统计按交易所融资标的口径，包含符合条件的 ETF。
    融资买入额为单边金额，融资净买入额扣除偿还。各市场融资与当日收益有 {int(finance_n.min())} 个配对日。</p>
    {chart.to_html(full_html=False,include_plotlyjs=True,config=dict(displaylogo=False,responsive=True))}
    <h2>分年复核</h2><div class="tbl">{table(y.pivot(index='市场',columns='区间',values='Pearson').reindex(summary.index))}</div>
    <p>2026-04-15 北交所新浪分档成交合计比交易所日成交额高 56.55%。保留原值，剔除该日后全国同期 r 为
    {adjusted.set_index('市场').loc['全国 A 股','Pearson']:.3f}，北交所为 {adjusted.set_index('市场').loc['北交所','Pearson']:.3f}。</p>
    <h2>{daily['日期'].max()} 收盘资金</h2><div class="tbl">{table(latest)}</div>
    <p>单边流入和流出取新浪逐股收盘的四档原值，或取当档成交额等于净额绝对值时可唯一确定的买卖额。
    历史收盘排行另提供部分股票的全单金额。市场汇总要求范围内每只有记录股票的全单金额齐备。各市场与当日收益配对的最少样本为 {gross_n} 日。
    <a href="历史单边资金覆盖.csv">逐日单边覆盖明细</a></p>
    <h2>样本与来源</h2><p>全国包含沪深京 A 股。沪市含主板 A 股和科创板，深市含主板 A 股和创业板。
    股票按上市、退市和代码生效日纳入。指数按各自编制范围计算，北证 50 和深证成指均为样本指数。各市场每日有成交资金记录的股票数与项目行情库逐日核对。
    所有相关均使用有数值的配对日。全国融资额仅在三所齐备时汇总。逐日表另列北向成交额和南向港元买入、净买入额，按沪深相应通道及双通道合计统计。北交所无对应通道，休市或缺失值留空。</p>
    <p>分档沿用新浪的超大单、大单、小单、散单。行业采用当日及以前项目已存档的最近分类，北交所自 2026-11-30 起使用交易所当日名录的行业，之前缺少对应日期分类的股票单列“未分类”。</p>
    <p><a href="https://vip.stock.finance.sina.com.cn/moneyflow/">新浪资金流向</a> ·
    <a href="https://data.eastmoney.com/rzrq/">沪深京融资融券</a> ·
    <a href="https://www.cnindex.com.cn/docs/gz_399317.pdf">国证 A 指编制方案</a> ·
    <a href="各维度逐日资金.csv">全国、市场、板块及行业逐日资金</a> · <a href="逐日资金与收益.csv">逐日金额及收益</a> · <a href="相关系数.csv">全部样本量、分档和相关系数</a></p></html>"""
    atomic_bytes(OUT/'相关性分析.html',html.encode())


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start',default='2025-01-01')
    parser.add_argument('--end',required=True)
    args=parser.parse_args()
    report(args.start,args.end)

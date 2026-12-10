"""Export the database and build the self-contained research dashboard."""
from collections import defaultdict
from hashlib import file_digest, sha256
from math import isfinite, prod
from pathlib import Path
import json

import duckdb
from plotly.offline import get_plotlyjs

from .breadth import RELEASE_SHA
from .daily_structure import load_daily_structure
from .flow_report import dashboard_payload
from .national_index import benchmark_quotes

from .pipeline import START, MARKETS, BREADTH, BREADTH_VIEW, connect_db, sample_values, verify_db, write_csv
from .sources import ROOT, INDEXES, CHANNELS, BSE_START, CONNECT_CUT, atomic_bytes, METRICS, read_archive

LABELS = {'SSE': '上海', 'SZSE': '深圳', 'BSE': '北京'}
PHASES = {'open': '开盘', 'intraday': '盘中', 'uncertain': '时段未核实'}
STATUSES = {'missing': '来源缺失', 'not_disclosed': '官方未披露', 'not_launched': '尚未开通',
            'closed': '休市', 'unknown': '开市状态待核实'}


def ensure_breadth_reader(db):
    # A read-only connection to an older archive can still produce the same report.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='market_breadth_daily'").fetchone():
        db.execute(BREADTH_VIEW.read_text().replace('CREATE VIEW', 'CREATE TEMP VIEW', 1))


def export_database(db, output):
    ensure_breadth_reader(db)
    queries = {
        'market-daily': '''SELECT trade_date, scope_id, metric, value,
           CASE WHEN metric IN ('turnover','total_cap','float_cap') THEN 'CNY_cent' ELSE 'count' END AS unit,
           status, method_note, source_url FROM market_daily LEFT JOIN source_snapshot USING(snapshot_id)
           WHERE trade_date >= '2015-01-01' ORDER BY 1,2,3''',
        'market-breadth-daily': '''SELECT * FROM market_breadth_daily
           WHERE trade_date >= '2015-01-01' ORDER BY trade_date,scope_id''',
        'index-daily': '''SELECT index_id,trade_date,open_points,high_points,low_points,close_points,
           previous_close_points,history_type,source_url FROM index_daily JOIN source_snapshot USING(snapshot_id)
           WHERE trade_date >= '2015-01-01' ORDER BY 1,2''',
        'connect-daily': '''SELECT channel,trade_date,product_scope,currency,buy_minor,sell_minor,
           turnover_minor,net_buy_minor,buy_sell_status,source_url
           FROM connect_daily_analysis JOIN source_snapshot USING(snapshot_id)
           WHERE trade_date >= '2015-01-01' ORDER BY 1,2''',
        'events': '''SELECT calendar_code,reaction_date,reaction_phase,title,category,issuer,
           published_local_date,published_timezone,published_at_utc,effective_date,summary,source_url
           FROM market_event JOIN event_market USING(event_id) JOIN source_snapshot USING(snapshot_id)
           ORDER BY published_local_date,event_id,calendar_code''',
        'calendar': '''SELECT calendar_code,day,session,reason FROM calendar_day
           WHERE day >= '2015-01-01' ORDER BY 1,2''',
    }
    for name, query in queries.items():
        cursor = db.execute(query)
        write_csv(output / (name + '.csv'), [d[0] for d in cursor.description], cursor)


def national_index(db, calendar):
    """SQLite anchors each close. Supplement OHLC only from its exact publisher snapshot."""
    code = '399317'
    result = {'code': code, 'label': '国证A指', 'exchange': 'SZSE', 'first': '2002-12-31',
              'published': '2005-02-03', 'rows': {}}
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='benchmark_close_daily'").fetchone():
        return result
    snapshots = {}
    dates = [day for day, (session, _) in calendar.items() if session in ('full', 'half')]
    prior = dict(zip(dates[1:], dates))
    for day, close, path, digest in db.execute("""
            SELECT trade_date,close_points,raw_path,sha256 FROM benchmark_close_daily
            JOIN source_snapshot USING(snapshot_id) WHERE benchmark_code=? ORDER BY trade_date
            """, (code,)):
        if path not in snapshots:
            snapshots[path] = {}
            try:
                body = read_archive(path)
            except FileNotFoundError:
                pass
            else:
                if sha256(body).hexdigest() != digest:
                    raise ValueError(f'国证A指快照摘要不符 {path}')
                snapshots[path] = benchmark_quotes(json.loads(body))
        previous = result['rows'].get(prior.get(day))
        opening = high = low = None
        record = snapshots[path].get(day)
        if record:
            if record[0] != close:
                raise ValueError(f'国证A指原表与入库收盘不符 {day}')
            values = record[1:]
            if all(isinstance(x, (int, float)) and isfinite(x) and x > 0 for x in values):
                opening, high, low = values
                if not (low <= min(opening, close) <= max(opening, close) <= high):
                    raise ValueError(f'国证A指开高低收关系异常 {day}')
        result['rows'][day] = [close, opening, previous[0] if previous else None, 'published', high, low]
    return result


def review_breadth(source, data, official_anchors):
    """Reconcile individual returns before using them for breadth and distributions."""
    source.execute("""
        CREATE TEMP VIEW review_bars AS
        SELECT b.security_id, exchange, trade_date, amount, tradestatus,
               CASE WHEN tradestatus=1 AND volume>0 AND trade_date>list_date AND isfinite(pctChg)
                    THEN pctChg END AS ret
        FROM bars b JOIN security_master USING(security_id)
        WHERE adjustflag='3' AND (list_date IS NULL OR trade_date>=list_date)
          -- SZSE daily rosters verified for the 2025 code change.
          AND NOT (symbol='302132' AND trade_date BETWEEN DATE '2025-01-01' AND DATE '2025-02-16')
          AND NOT (symbol='300114' AND trade_date>=DATE '2025-02-17')
          AND (delist_date IS NULL OR trade_date<=delist_date)
          AND ((exchange='SSE' AND LEFT(symbol,1)='6') OR
               (exchange='SZSE' AND LEFT(symbol,1) IN ('0','3')))
    """)
    results = source.execute("""
        SELECT CAST(trade_date AS VARCHAR),exchange,count(*),sum(amount) FILTER (WHERE tradestatus=1),
               count(*) FILTER (WHERE ret>0),count(*) FILTER (WHERE ret<0),count(*) FILTER (WHERE ret=0),
               median(ret),count(*) FILTER (WHERE ret>3),count(*) FILTER (WHERE ret< -3)
        FROM review_bars WHERE trade_date BETWEEN ? AND ?
        GROUP BY GROUPING SETS ((trade_date,exchange),(trade_date))
    """, (START, data['end'])).fetchall()
    accepted, medians = {}, {}
    for day, market, covered, amount, up, down, flat, median, above, below in results:
        if median is None:
            continue
        if market is None:
            medians[day] = median
            continue
        official = data['markets'].get(market + '_A', {}).get(day, {})
        listed, turnover = official.get('listed_count'), official.get('turnover')
        known = tuple(official.get(k) for k in ('up_count', 'down_count', 'flat_count'))
        # Existing verified counts must agree exactly. Newly displayed samples require both anchors.
        if any(x is not None for x in known):
            if known != (up, down, flat):
                continue
            method = 'stored'
        elif ((day, market + '_A') in official_anchors and listed and turnover and amount
              and up+down+flat <= listed and .99 <= covered/listed <= 1.01
              and .995 <= amount/1e8/turnover <= 1.005):
            method = 'reconciled'
        else:
            continue
        accepted.setdefault(day, {})[market] = {
            'up': up, 'down': down, 'flat': flat, 'median': round(median, 6),
            'above3': above, 'below3': below, 'covered': covered, 'listed': listed,
            'method': method}
    for day, entries in accepted.items():
        if 'SSE' in entries and 'SZSE' in entries:
            entries['combinedMedian'] = round(medians[day], 6)
    return accepted


def review_sectors(source, data, breadth):
    # Pick one dated roster for the whole market. A share missing from that snapshot stays unclassified.
    grouped = source.execute("""
        WITH dates AS (
            SELECT d.trade_date,s.snap_date FROM (SELECT DISTINCT trade_date FROM review_bars
                WHERE trade_date BETWEEN ? AND ?) d
            ASOF LEFT JOIN (SELECT DISTINCT snap_date FROM industry) s ON d.trade_date>=s.snap_date
        )
        SELECT CAST(b.trade_date AS VARCHAR),CAST(d.snap_date AS VARCHAR),coalesce(i.industry,''),
               count(*),avg(ret),sum(amount)
        FROM review_bars b JOIN dates d USING(trade_date)
        LEFT JOIN industry i ON i.security_id=b.security_id AND i.snap_date=d.snap_date
        WHERE ret IS NOT NULL GROUP BY 1,2,3
    """, (START, data['end'])).fetchall()
    return rank_review_sectors(grouped, data, breadth)


def rank_review_sectors(grouped, data, breadth):
    """Rank the same verified industry aggregates for historical and daily sources."""
    groups = defaultdict(dict)
    snapshots = {}
    for day, snapshot, industry, count, ret, amount in grouped:
        if 'combinedMedian' in breadth.get(day, {}):
            groups[day][industry] = (count, ret, amount)
            snapshots[day] = snapshot
    dates = [day for day, (session, _) in data['calendar']['SSE'].items() if session in ('full', 'half')]
    benchmark = data['nationalIndex']['rows']
    output, recent = {}, []
    for idx, day in enumerate(dates):
        groups_today = groups.get(day, {})
        total = sum(row[0] for row in groups_today.values())
        classified = total - groups_today.get('', (0,))[0]
        n_eligible = sum(sum(breadth[day][m][k] for k in ('up', 'down', 'flat'))
                         for m in ('SSE', 'SZSE')) if groups_today else 0
        amount = sum(row[2] or 0 for row in groups_today.values())
        if not amount or not total or total != n_eligible or classified/total < .90:
            recent.clear()
            continue
        today = {name: (count, ret, traded/amount) for name, (count, ret, traded) in groups_today.items()
                 if name and count >= 5 and traded is not None}
        recent = (recent + [today])[-5:]
        compounded = {}
        if len(recent) == 5:
            for name in set.intersection(*(set(group) for group in recent)):
                compounded[name] = 100*(prod(1+group[name][1]/100 for group in recent)-1)
        market_return = None
        if idx >= 5 and dates[idx-5] in benchmark and day in benchmark:
            market_return = (benchmark[day][0] / benchmark[dates[idx-5]][0] - 1)*100

        def extremes(returns):
            ordered = sorted(returns, key=lambda name: (returns[name], name))
            if len(ordered) < 2:
                return []
            rows = []
            for name in (ordered[-1], ordered[0]):
                count, _, share = today[name]
                excess = (round(compounded[name]-market_return, 5)
                          if name in compounded and market_return is not None else None)
                share_change = (round((share-recent[-2][name][2])*100, 5)
                                if len(recent) >= 2 and name in recent[-2] else None)
                rows.append([name, round(returns[name], 5), round(share, 6), count, excess, share_change])
            return rows

        daily_rank = extremes({name: row[1] for name, row in today.items()})
        if not daily_rank:
            continue
        biggest = max(today, key=lambda name: (today[name][2], name))
        output[day] = {'asOf': snapshots[day], 'tagged': classified, 'total': total,
                       'day': daily_rank, 'five': extremes(compounded),
                       'turnover': [biggest, round(today[biggest][2], 6)]}
    return output


def review_style(source, data):
    """Daily and trailing five-session price returns. Keep publisher backtests out of the comparison."""
    indexes = [('sh.000300', '2005-04-08'), ('sh.000852', '2014-10-17')]
    dates = [day for day, (session, _) in data['calendar']['SSE'].items() if session in ('full', 'half')]
    if not dates:
        return {}
    output = {}
    for column, (code, published) in enumerate(indexes):
        bars = {day: (close, preclose) for day, close, preclose in source.execute("""
            SELECT CAST(trade_date AS VARCHAR),close,preclose FROM index_daily
            WHERE baostock_code=? AND trade_date BETWEEN ? AND ?
            """, (code, max(dates[0], published), dates[-1])).fetchall()}
        streak = 0
        for idx in range(1, len(dates)):
            day = dates[idx]
            close, preclose = bars.get(day, (None, None))
            previous = bars.get(dates[idx-1], (None, None))[0]
            if (not all(x is not None and isfinite(x) and x > 0 for x in (close, preclose, previous))
                    or abs(preclose-previous) > .010001):
                streak = 0
                continue
            streak += 1
            if day >= START:
                row = output.setdefault(day, [None]*4)
                row[2*column] = round(100*(close/preclose-1), 6)
                if streak >= 5:
                    row[2*column+1] = round(100*(close/bars[dates[idx-5]][0]-1), 6)
    return output


def review_structure(db, data):
    pit = ROOT / 'data/raw/breadth/ashare_pit.duckdb'
    if not pit.is_file():
        return {}, {}, {}
    with pit.open('rb') as stream:
        if file_digest(stream, 'sha256').hexdigest() != RELEASE_SHA:
            raise ValueError('个股行情快照摘要与发布版不符')
    anchors = set(db.execute("""
        SELECT trade_date,scope_id FROM market_daily JOIN source_snapshot USING(snapshot_id)
        WHERE ((scope_id='SSE_A' AND provider='SSE') OR
               (scope_id='SZSE_A' AND provider IN ('SZSE','SZSE-day-xlsx')))
          AND metric IN ('listed_count','turnover') AND value IS NOT NULL
        GROUP BY trade_date,scope_id HAVING count(*)=2
    """))
    with duckdb.connect(str(pit), read_only=True) as source:
        breadth = review_breadth(source, data, anchors)
        return breadth, review_sectors(source, data, breadth), review_style(source, data)


def collect(db):
    ensure_breadth_reader(db)
    data = {'markets': {}, 'indexes': {}, 'connect': {}, 'calendar': {}, 'events': {},
            'labels': LABELS, 'phases': PHASES, 'statuses': STATUSES,
            'start': START, 'northCut': CONNECT_CUT, 'bseStart': BSE_START}
    for calendar, day, session, reason in db.execute('SELECT calendar_code,day,session,reason FROM calendar_day ORDER BY day'):
        data['calendar'].setdefault(calendar, {})[day] = [session, reason]
    latest = max(data['calendar']['SSE'])
    data['end'] = latest
    for scope, day, metric, value, status, reason in db.execute('''SELECT scope_id,trade_date,metric,value,status,method_note
            FROM market_daily WHERE scope_id IN ('SSE_TOTAL','SSE_A','SZSE_TOTAL','SZSE_A','BSE_TOTAL') ORDER BY trade_date'''):
        slot = data['markets'].setdefault(scope, {}).setdefault(day, {})
        slot[metric] = value if value is None or metric not in METRICS[:3] else value / 10**10
        if metric == 'up_count' and reason:
            slot['breadth_note'] = reason
        if status == 'missing' and reason:
            slot['gap'] = '来源缺失'
    fields = ('listed_count','up_count','down_count','flat_count','comparable_count','up_ratio')
    for day, scope, *counts in db.execute(
            'SELECT trade_date,scope_id,'+','.join(fields)+' FROM market_breadth_daily'):
        if scope == 'SHSZ_A':
            continue
        slot = data['markets'].setdefault(scope, {}).setdefault(day, {})
        slot.update(zip(fields, counts))
    bse_days = data['markets'].get('BSE_TOTAL', {})
    data['bseGaps'] = []
    for day, (session, _) in data['calendar']['BSE'].items():
        if day < BSE_START or session not in ('full', 'half'):
            continue
        facts = bse_days.get(day, {})
        missing = {metric: facts.get(metric) is None for metric in ('turnover', 'total_cap')}
        if any(missing.values()):
            data['bseGaps'].append({'day': day, **missing})
    for symbol, label, exchange, history_start, publish_start in db.execute(
            'SELECT index_id,name,exchange,official_history_from,publication_from FROM index_definition'):
        rows = {row[0]: list(row[1:]) for row in db.execute(
            'SELECT trade_date,close_points,open_points,previous_close_points,history_type,high_points,low_points '
            'FROM index_daily WHERE index_id=? ORDER BY trade_date', (symbol,))}
        data['indexes'][symbol] = {'label': label, 'exchange': exchange, 'first': history_start,
                                    'published': publish_start, 'rows': rows}
    data['nationalIndex'] = national_index(db, data['calendar']['SZSE'])
    data['reviewBreadth'], data['reviewSectors'], data['reviewStyle'] = review_structure(db, data)
    load_daily_structure(data)
    for ch, day, ccy, amount, net, status in db.execute('SELECT channel,trade_date,currency,turnover_minor,'
                                                       'net_buy_minor,buy_sell_status FROM connect_daily_analysis'):
        data['connect'].setdefault(ch, {})[day] = [amount/10**10 if amount is not None else None,
                                                 net/10**10 if net is not None else None, status, ccy]
    for m, reacted, phase, title, category, issuer, pub, tz, utc, effect, summary, url in db.execute('''
        SELECT calendar_code,reaction_date,reaction_phase,title,category,issuer,published_local_date,
               published_timezone,published_at_utc,effective_date,summary,source_url
        FROM market_event JOIN event_market USING(event_id) JOIN source_snapshot USING(snapshot_id)
        ORDER BY published_local_date,title'''):
        data['events'].setdefault(m, []).append(dict(day=reacted, phase=phase, title=title, category=category,
                                                    issuer=issuer, published=pub, timezone=tz, utc=utc,
                                                    effective=effect, summary=summary, url=url))
    event_coverage = ROOT / 'data/event-source-coverage.json'
    if event_coverage.is_file():
        data['eventCoverage'] = json.loads(event_coverage.read_text(encoding='utf-8'))
    return data


def coverage(db, data, output):
    detail = []
    summary = []
    end = data['end']
    years = range(2015, int(end[:4]) + 1)

    def append(group, key, metric, pairs, availability=''):
        all_days, observed = [], []
        for year in years:
            yearly = [(day, present) for day, present in pairs if day.startswith(str(year))]
            found = [day for day, present in yearly if present]
            all_days.extend(day for day, _ in yearly)
            observed.extend(found)
            detail.append((group, key, metric, year, len(yearly), len(found), len(yearly)-len(found),
                           found[0] if found else '', found[-1] if found else '',
                           availability if yearly else '范围尚未适用'))
        summary.append((group, key, metric, len(all_days), len(observed),
                        observed[0] if observed else '', observed[-1] if observed else '', availability))

    for index, info in data['indexes'].items():
        days = data['calendar'][info['exchange']]
        append('指数', index, '收盘', [(day, day in info['rows']) for day,(s,_) in days.items()
                                   if max(START, info['first']) <= day and s in ('full','half')])
    for market in MARKETS:
        days = [day for day,(s,_) in data['calendar'][market].items() if day >= START and s in ('full','half')]
        for scope in [market + '_TOTAL'] + ([market + '_A'] if market != 'BSE' else []):
            active = data['markets'].get(scope, {})
            breadth_fields = (*BREADTH,'comparable_count','up_ratio') if scope.endswith('_A') or market == 'BSE' else ()
            for metric in (*METRICS, *breadth_fields):
                msg = '按已核验个股日线计算' if metric in breadth_fields else '交易所日统计'
                append('市场', scope, metric, [(day, active.get(day, {}).get(metric) is not None)
                                             for day in days], msg)
    for metric in ('listed_count','up_count','comparable_count','up_ratio'):
        rows = sorted(data['markets']['ALL_A'].items())
        append('市场', 'ALL_A', metric,
               [(day, row.get(metric) is not None) for day,row in rows if day >= START],
               '适用交易所齐全时汇总，可比数为涨跌平合计')
    for ch in CHANNELS:
        expected = [(day, status[0]) for day,status in data['calendar'][ch].items()
                    if day >= START and status[0] in ('full','half')]
        known = data['connect'].get(ch, {})
        for metric, column in [('成交总额',0),('净买入',1)]:
            forward = ch.endswith('NORTH') and metric == '净买入'
            append('互联互通', ch, metric, [(day, known.get(day, [None,None])[column] is not None)
                                         for day,_ in expected if not forward or day < CONNECT_CUT],
                   '8月19日后官方停止披露日度净买入（2024年）' if forward else
                   '分母为已确认通道开市日，开市待核实日另列于日历')
    for market, entries in data['events'].items():
        for year in years:
            matches = [e['published'] for e in entries if e['published'].startswith(str(year))]
            detail.append(('事件',market,'已收录事件',year,'',len(matches),'',
                           min(matches,default=''),max(matches,default=''),'统计事件条数，采集范围见事件来源覆盖表'))
    if output is not None:
        write_csv(output / 'coverage.csv', ('类别','序列','指标','年','适用交易日','有数据日','缺失日','首个有效日','最后有效日','口径'), detail)
    return summary


def export_supplemental_coverage(data, output):
    write_csv(output / 'bse-missing-dates.csv', ('交易日期', '成交额', '总市值'),
              [(row['day'], '缺失' if row['turnover'] else '已有', '缺失' if row['total_cap'] else '已有')
               for row in data['bseGaps']])
    if 'eventCoverage' in data:
        source_keys = ('label', 'url', 'filter', 'pages', 'discovered', 'captured', 'timed', 'first', 'last',
                       'scanned_first', 'scanned_last', 'failures', 'note')
        write_csv(output / 'event-source-coverage.csv',
                  ('来源', '入口', '筛选范围', '扫描页数', '发现条数', '收录条数', '精确时间条数', '最早收录',
                   '最晚收录', '最早扫描', '最晚扫描', '失败数', '备注'),
                  ([source.get(key, '') for key in source_keys] for source in data['eventCoverage']['sources']))


def render(calendar_only=False):
    output = ROOT / 'output'
    with connect_db(ROOT / 'data/market.sqlite') as db:
        verify_db(db)
        if not calendar_only:
            sample_values(db, output)
            export_database(db, output)
        data = collect(db)
        from .event_calendar import payload as calendar_payload
        data['eventCalendar'] = calendar_payload(db, data['end'])
        data['moneyFlow'] = dashboard_payload(db, output/'money-flow/行业资金与价格逐日.csv')
        data['coverage'] = coverage(db, data, None if calendar_only else output)
        if not calendar_only:
            export_supplemental_coverage(data, output)
    js_data = json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False).replace('<','\\u003c')
    template = (Path(__file__).parent / 'dashboard.html').read_text()
    overview = (Path(__file__).parent / 'overview.js').read_text()
    flow_js = (Path(__file__).parent / 'flow_dashboard.js').read_text()
    html = (template.replace('/*EVENT_CALENDAR_JS*/', (Path(__file__).parent / 'event_calendar.js').read_text()).replace('/*FLOW_JS*/',flow_js).replace('/*OVERVIEW_JS*/', overview).replace('/*PLOTLY_BUNDLE*/', get_plotlyjs())
            .replace('/*MARKET_PAYLOAD*/', js_data))
    atomic_bytes(output / 'market.html', html.encode())
    print(f'{output / "market.html"} | {len(html.encode()):,} bytes')

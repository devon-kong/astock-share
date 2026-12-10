"""Collect forward-looking public calendars. Preserve the publisher's clock and precision."""
from calendar import month_abbr, month_name
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
import json
import pymupdf
import re
from urllib.parse import urljoin
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from requests.utils import default_user_agent

from .calendar_history import fed_decision
from .event_sources import FED_ARTICLE, NEW_YORK, SHANGHAI, html, nbs_news, publication, text_of
from .sources import get

FED = 'https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm'
NBS = 'https://www.stats.gov.cn/xxgk/sjfb/fbrcb/'
NBS_NEWS = 'https://www.stats.gov.cn/sj/zxfb/'
BEA = 'https://apps.bea.gov/API/signup/release_dates.json'
SENATE = 'https://www.senate.gov/general/committee_schedules/hearings.xml'
HOUSE = 'https://docs.house.gov/Committee/Calendar/ByWeek.aspx'


def fetch(url, refresh):
    return get('calendar-official', url, refresh=refresh, user_agent=default_user_agent())[0]


def event(key, group, title, local_day, clock, country, issuer, topic, industries, kind,
          status, facts, impact, next_step, url, source, known):
    zone = SHANGHAI if country == '中国' else NEW_YORK
    local = datetime.combine(local_day, time.fromisoformat(clock), ZoneInfo(zone)) if clock else None
    bj = local.astimezone(ZoneInfo(SHANGHAI)) if local else None
    return dict(id=key, group=group, title=title, day=(bj.date() if bj else local_day).isoformat(),
                localDate=local_day.isoformat(), time=bj.strftime('%H:%M') if bj else '',
                timezone=zone, localTime=clock, country=country, topic=topic, industries=list(industries),
                issuer=issuer, kind=kind, status=status, facts=facts, impact=impact, next=next_step,
                url=url, source=source, known=str(known), reaction='',
                precision='minute' if clock else 'local-date' if country == '美国' else 'date')


def _month(text):
    name = text.strip().split('/')[-1]
    return next((i for i in range(1, 13) if name in (month_name[i], month_abbr[i])), 0)


def fed(as_of, refresh):
    page = html(fetch(FED, refresh))
    items = {}
    if not page.select_one('.fomc-meeting'):
        raise ValueError('联储年度会议表结构异常')
    for panel in page.select('.panel'):
        heading = re.search(r'(\d{4}) FOMC Meetings', text_of(panel, '.panel-heading'))
        if not heading or int(heading[1]) < as_of.year:
            continue
        year = int(heading[1])
        for row in panel.select('.fomc-meeting'):
            month = _month(text_of(row, '.fomc-meeting__month'))
            days = re.fullmatch(r'(\d{1,2})\s*[-–]\s*(\d{1,2})(\*)?', text_of(row, '.fomc-meeting__date'))
            if not days or not month:
                continue
            day = date(year, month, int(days[2]))
            if day < as_of - timedelta(days=1):
                continue
            group = f'fomc-{day}'
            if 'strategy meeting' in row.get_text(' ', strip=True).lower():
                items[group] = event(group+'-strategy', group, 'FOMC 货币政策战略讨论', day, '', '美国',
                    '美联储', '货币政策', ['银行','证券'], '会议', '初步计划', ['联储将本次会议列为货币政策战略讨论。'],
                    '关注长期政策框架对利率预期的影响。', '跟踪联储后续披露的议程及纪要。', FED, '美联储年度日历', as_of)
                continue
            facts = ['联储列出本次例会日期，政策声明和主席发布会通常在会议第二天举行。']
            if days[3]:
                facts.append('年度日历标注本次会议包含经济预测摘要（SEP）。')
            for stage, label in [('decision','FOMC 利率决议及政策声明'), ('press','美联储主席新闻发布会')]:
                key = group+'-'+stage
                items[key] = event(key, group, label, day, '', '美国', '美联储', '货币政策',
                    ['银行','证券','房地产'], '政策声明' if stage=='decision' else '新闻发布会', '初步计划',
                    facts.copy(), '美元利率预期变化可影响人民币汇率、跨境资金和成长股估值。',
                    '核对目标利率区间、政策声明措辞及主席对后续政策的解释。', FED, '美联储年度日历', as_of)
    # The monthly calendar explicitly confirms stage times and the minutes release.
    month_url = f'https://www.federalreserve.gov/newsevents/{as_of.year}-{month_name[as_of.month].lower()}.htm'
    monthly = html(fetch(month_url, refresh))
    for row in monthly.select('.row'):
        t = row.find('div',class_='col-xs-2',recursive=False)
        body = row.find('div',class_='col-xs-7',recursive=False)
        day_node = row.find('div',class_='col-xs-3',recursive=False)
        if not all((t,body,day_node)) or not day_node.get_text(strip=True).isdigit():
            continue
        label = text_of(body, 'p')
        stage = {'FOMC Minutes':'minutes','FOMC Meeting':'decision','FOMC Press Conference':'press'}.get(label)
        if not stage:
            continue
        day = as_of.replace(day=int(day_node.get_text(strip=True)))
        if day < as_of - timedelta(days=1):
            continue
        clock = datetime.strptime(t.get_text(strip=True).replace('.','').upper(),'%I:%M %p').strftime('%H:%M')
        key = f'fomc-{day}-{stage}'
        if key in items:
            e = items[key]
            e.update(event(key,e['group'],e['title'],day,clock,'美国','美联储',e['topic'],e['industries'],
                           e['kind'],'已排期',e['facts'],e['impact'],e['next'],month_url,'美联储月度日历',as_of))
        elif stage == 'minutes':
            meeting = re.search(r'Meeting of ([A-Za-z]+)\s+\d+\s*[-–]\s*(\d+)',body.get_text(' ',strip=True))
            group = key
            if meeting and (m := _month(meeting[1])):
                group = f'fomc-{date(day.year-(m>day.month),m,int(meeting[2]))}'
            items[key] = event(key,group,'FOMC 会议纪要发布',day,clock,'美国','美联储','货币政策',
                ['银行','证券'],'会议纪要','已排期',['联储月度日历已列明纪要发布时间。'],
                '纪要披露决策分歧，可能改变市场对后续利率路径的判断。','对照当次声明核查讨论细节。',
                month_url,'美联储月度日历',as_of)
    statements = {}
    for a in page.select('.fomc-meeting a[href]'):
        url = urljoin(FED,a['href'])
        match = FED_ARTICLE.search(url)
        if match and (day := date.fromisoformat(match[1])) < as_of:
            statements[day] = url
    if statements:
        baseline_day = max(statements)
        url = statements[baseline_day]
        statement = html(fetch(url,refresh))
        decision = fed_decision(str(baseline_day), [text_of(statement,'#article')])
        for key, row in items.items():
            if not key.endswith(('-decision','-press')):
                continue
            if decision:
                row['facts'].append(f'可核实的最近一次声明于美国当地 {baseline_day} 公布。{decision[1]}')
                row['previousUrl'], row['previousKnown'] = url,str(baseline_day + timedelta(days=1))
            row['next'] = ('若加息，关注美元与人民币利差压力。若维持，关注声明是否改变下一步指引。'
                           '若降息，结合通胀回落或增长转弱的原因判断对出口和估值的影响。')
    return list(items.values())


# Published report names and topics; one row can have several releases in a single month.
NBS_SERIES = {
    '国民经济运行情况': ('macro','经济运行','工业、消费及投资共同反映内需与生产的变化。'),
    '国民经济和社会发展统计公报': ('annual','经济运行','年度统计公报更新经济总量、人口及产业结构。'),
    '季度主要行业增加值': ('gdp','经济运行','行业增加值可用于比较不同产业对增长的贡献。'),
    '采购经理指数': ('pmi','制造业','制造业新订单与生产指数反映需求和补库变化。'),
    '居民消费价格指数': ('cpi','消费','居民消费价格反映内需、食品与服务价格变化。'),
    '工业生产者价格指数': ('ppi','周期','出厂价格会影响上游收入和下游采购成本。'),
    '规模以上工业生产': ('industry','制造业','工业增加值衡量工业产出的实际增长。'),
    '能源生产情况': ('energy','能源','煤、电、油、气产量影响能源供需判断。'),
    '固定资产投资': ('investment','基建','固定资产投资影响建材、设备及工程需求。'),
    '房地产开发和销售': ('property','房地产','开发投资和销售变化影响房地产链需求及回款。'),
    '社会消费品零售': ('retail','消费','零售额及品类分项反映消费需求。'),
    '全国居民收支': ('income','消费','居民收入和消费支出影响零售需求判断。'),
    '全国工业产能利用率': ('capacity','制造业','产能利用率影响企业的生产和扩产意愿。'),
    '商品住宅销售价格': ('homes','房地产','新房和二手房价格变化影响房地产市场预期。'),
    '工业经济效益': ('profit','制造业','工业利润和行业分项反映企业盈利变化。'),
    '规模以上文化': ('culture','传媒','行业营收变化反映文化产业景气。'),
}


def parse_nbs(body, url, year, pubday):
    page = html(body)
    table = next((t for t in page.select('table') if '12月' in text_of(t, 'tr')), None)
    if table is None:
        raise ValueError('未识别统计局十二个月份列')
    trs = table.select('tr')
    out = []
    for ix, row in enumerate(trs[:-1]):
        cells = row.find_all(['td','th'],recursive=False)
        if len(cells)!=14 or not cells[0].get_text(strip=True).isdigit():
            continue
        name = cells[1].get_text('', strip=True)
        series = next((info for prefix,info in NBS_SERIES.items() if prefix in name),None)
        if not series:
            continue
        code, industry, impact = series
        times = iter(trs[ix+1].find_all(['td','th'],recursive=False))
        for month, cell in enumerate(cells[2:],1):
            value = cell.get_text(' ',strip=True)
            # Empty months span both rows; their time cell is absent.
            clock_text = '' if int(cell.get('rowspan',1))>1 else next(times).get_text(' ',strip=True)
            clock_match = re.search(r'(\d{1,2})[:：](\d{2})',clock_text)
            clock = f'{int(clock_match[1]):02}:{clock_match[2]}' if clock_match else ''
            for d in re.findall(r'(\d{1,2})\s*[/／]\s*[一二三四五六日天]',value):
                day = date(year,month,int(d))
                key = f'nbs-{code}-{day}'
                out.append(event(key,key,name,day,clock,'中国','国家统计局','宏观数据',[industry],
                    '数据发布','初步计划',[f'国家统计局于 {pubday} 公布年度日程，其中列明该报告的预定日期。'],
                    impact,'核对国家统计局正式公布的指标、同比及环比口径。',url,'国家统计局年度日程',pubday))
    if not out:
        raise ValueError('未识别统计局表内发布日期')
    return out


# Only attach a previous release when it immediately precedes that event in the annual schedule.
PRIOR = {
    'cpi': ('居民消费价格',None), 'ppi': ('工业生产者出厂价格',None),
    'industry': ('规模以上工业增加值',None), 'retail': ('社会消费品零售总额',None),
    'profit': ('规模以上工业企业利润',None),
    'pmi': ('中国采购经理指数运行情况',r'\d{1,2}月份，制造业采购经理指数[（(]PMI[）)]为[\d.]+%'),
    'investment': ('全国固定资产投资基本情况',r'全国固定资产投资（不含农户）[\d,.]+亿元，同比(?:增长|下降)[\d.]+%'),
    'property': ('全国房地产市场基本情况',r'全国房地产开发投资[\d,.]+亿元，同比(?:增长|下降)[\d.]+%'),
}


def nbs(as_of, refresh):
    index = html(fetch(NBS,refresh))
    plans = []
    for a in index.select('.list-item a[href]'):
        name = a.get_text(strip=True)
        m = re.search(r'(\d{4})年国家统计局主要统计信息发布日程表',name)
        if not m or int(m[1]) not in (as_of.year,as_of.year+1):
            continue
        pubday = publication(text_of(a.parent,'span'))[0]
        if not pubday or pubday>str(as_of):
            continue
        url = urljoin(NBS,a['href'])
        plans.extend(parse_nbs(fetch(url,refresh),url,int(m[1]),pubday))
    if not plans:
        raise ValueError('目录内暂无对应年度已公开的统计日程')
    articles,_ = nbs_news(fetch(NBS_NEWS,refresh),NBS_NEWS)
    for code,(keyword,pattern) in PRIOR.items():
        series = sorted((e for e in plans if e['id'].startswith(f'nbs-{code}-')),key=lambda e:e['day'])
        past = [e['day'] for e in series if e['day']<str(as_of)]
        future = [e for e in series if e['day']>=str(as_of)]
        if not past or not future:
            continue
        article = next((a for a in articles if keyword in a.title and a.day==past[-1]),None)
        if not article:
            continue
        summary = article.title
        if pattern:
            found = re.search(pattern,html(fetch(article.url,refresh)).get_text('',strip=True))
            if not found:
                continue
            summary = found[0]
        if '%' in summary or '％' in summary:
            row = future[0]
            row['facts'].append(f'上一期（{article.day}公布）{summary}。')
            row['previousUrl'] = article.url
            row['previousKnown'] = article.day
            row['scheduleKnown'] = row['known']
            row['known'] = max(row['known'],article.day)
    return [e for e in plans if e['day']>=str(as_of)]

BLS_SERIES = {
    'Employment Situation': ('jobs','美国非农就业报告','非农就业、失业率和时薪共同影响市场对利率的预期。'),
    'Consumer Price Index': ('cpi','美国消费者价格指数（CPI）','通胀数据影响美元利率预期及资产估值。'),
    'Producer Price Index': ('ppi','美国生产者价格指数（PPI）','生产者价格是观察美国企业定价和成本压力的指标。'),
    'Job Openings and Labor Turnover Survey': ('jolts','美国职位空缺和劳动力流动调查（JOLTS）','职位空缺与离职率反映劳动力需求。'),
    'U.S. Import and Export Price Indexes': ('trade-prices','美国进出口价格指数','进出口价格反映跨境定价和进口成本。'),
}


# Independently checked BLS monthly list views (Eastern time), last modified 2026-11-09.
BLS_MONTHLY = {
    (2026,12): {'jobs':4,'cpi':10,'ppi':15,'trade-prices':17},
    (2027,1): {'jobs':8,'cpi':13,'ppi':14,'trade-prices':15,'jolts':5},
    (2027,2): {'jobs':5,'cpi':11,'ppi':12,'trade-prices':17,'jolts':2},
}


def omb_bls(as_of, refresh, year):
    index = 'https://www.whitehouse.gov/omb/information-resources/guidance/us-principal-federal-economic-indicators/'
    page = html(fetch(index,refresh))
    link = next((a for a in page.select('a[href]') if 'Principal Federal Economic Indicators' in a.get_text()
                 and str(year) in a.get_text() and a['href'].lower().endswith('.pdf')),None)
    if not link:
        if year>as_of.year:
            return []
        raise ValueError('OMB 无该年度的 BLS 指标日程')
    url = urljoin(index,link['href'])
    with pymupdf.open(stream=fetch(url,refresh),filetype='pdf') as doc:
        body = ' '.join(' '.join(p.get_text().split()) for p in doc)
    result = []
    for label,series in [('The Employment Situation','Employment Situation'),('Producer Price Indexes','Producer Price Index'),
                         ('Consumer Price Index','Consumer Price Index'),('U.S. Import and Export Price Indexes','U.S. Import and Export Price Indexes')]:
        match = re.search(re.escape(label)+r'\s*\(Data are for (?:the )?previous month\s*\)\s*((?:\d{1,2}\s+){12})',body,re.I)
        if not match:
            raise ValueError(f'OMB 年度表未识别指标 {label}')
        code,title,impact = BLS_SERIES[series]
        for m,d in enumerate(match[1].split(),1):
            day = date(year,m,int(d))
            if day < as_of-timedelta(days=1):
                continue
            period = (day.replace(day=1)-timedelta(days=1)).strftime('%Y-%m')
            key = f'bls-{code}-{period}'
            clock = ''
            evidence = url
            status = '初步计划'
            known = as_of
            # Individual dates and clocks independently verified on the BLS December page.
            # The OMB fallback itself publishes dates only.
            confirmed = BLS_MONTHLY.get((year,m),{}).get(code)
            if day.day==confirmed and as_of>=date(2026,11,9):
                clock,status,known = '08:30','已排期',date(2026,11,9)
                evidence = f'https://www.bls.gov/schedule/{year}/{m:02}_sched_list.htm'
            result.append(event(key,key,title,day,clock,'美国','美国劳工统计局','宏观数据',['金融','出口制造'],
                '数据发布',status,[f'统计期为 {period}。'],impact,'核对总量、核心分项及上期修订值。',evidence,
                '美国劳工统计局发布日程',known))
    # The OMB table excludes JOLTS. Retain BLS-published listings verified separately.
    for (y,m), entries in BLS_MONTHLY.items():
        if y!=year or 'jolts' not in entries or as_of<date(2026,11,9):
            continue
        day = date(y,m,entries['jolts'])
        key = f'bls-jolts-{day}'
        _,title,impact = BLS_SERIES['Job Openings and Labor Turnover Survey']
        result.append(event(key,key,title,day,'10:00','美国','美国劳工统计局','宏观数据',['金融','出口制造'],
            '数据发布','已排期',['BLS 月度发布日程列明本场 JOLTS 发布。'],impact,'核对职位空缺、招聘率与离职率。',
            f'https://www.bls.gov/schedule/{y}/{m:02}_sched_list.htm','美国劳工统计局发布日程',date(2026,11,9)))
    return result


class ScheduleRows(list):
    note = ''


def annual_window(collector, as_of, refresh):
    end = as_of+timedelta(days=90)
    rows = ScheduleRows(collector(as_of,refresh,as_of.year))
    if end.year!=as_of.year:
        try:
            rows.extend(collector(as_of,refresh,end.year))
        except (OSError,ValueError) as exc:
            rows.note = f'{end.year} 年度日程未能复核，保留已核实记录。{exc}'
    rows[:] = [r for r in rows if str(as_of)<=r['day']<=str(end)]
    return rows


def bls(as_of, refresh):
    return annual_window(bls_year,as_of,refresh)


def bls_year(as_of, refresh, year):
    path = f'/schedule/{year}/home.htm'
    canonical = 'https://www.bls.gov'+path
    try:
        page = html(fetch(canonical,refresh))
    except OSError:
        return omb_bls(as_of,refresh,year)
    cells = page.select('tr td.desc-cell')
    if not cells:
        raise ValueError('未识别 BLS 日程行')
    modified = re.search(r'Last Modified Date:\s*([A-Z][a-z]+ \d{1,2}, \d{4})',page.get_text(' ',strip=True))
    known = datetime.strptime(modified[1],'%B %d, %Y').date() if modified else as_of
    if known > as_of:
        return []
    rows = []
    for cell in cells:
        subject = text_of(cell,'strong')
        if subject not in BLS_SERIES:
            continue
        english = cell.get_text(' ',strip=True)
        row = cell.parent
        day = datetime.strptime(text_of(row,'.date-cell'),'%A, %B %d, %Y').date()
        if day < as_of-timedelta(days=1):
            continue
        clock = datetime.strptime(text_of(row,'.time-cell'),'%I:%M %p').strftime('%H:%M')
        ref = re.search(r' for ([A-Z][a-z]+ \d{4})$',english)
        period = datetime.strptime(ref[1],'%B %Y').strftime('%Y-%m') if ref else str(day)
        code,title,impact = BLS_SERIES[subject]
        key = f'bls-{code}-{day if code == "jolts" else period}'
        facts = [f'统计期为 {period}。'] if ref else [f'BLS 发布项目为 {subject}。']
        rows.append(event(key,key,title,day,clock,'美国','美国劳工统计局','宏观数据',['金融','出口制造'],
            '数据发布','已排期',facts,impact,'核对总量、核心分项及上期修订值。',canonical,'美国劳工统计局发布日程',known))
    return rows


def fred_jolts(as_of, refresh):
    return annual_window(fred_jolts_year,as_of,refresh)


def fred_jolts_year(as_of, refresh, year):
    # FRED publishes the issuer's release time in US Central Time.
    url = ('https://fred.stlouisfed.org/releases/calendar?ob=rd&od=asc&rid=192'
           f'&ve={year}-12-31&view=week&vs={year}-01-01')
    page = html(fetch(url, refresh))
    if 'All times are US Central Time' not in page.get_text(' ',strip=True):
        raise ValueError('FRED 日程缺少预期的美国中部时间说明')
    calendar = page.select_one('table.table-condensed')
    if not calendar:
        if re.search(r'No releases|No release dates',page.get_text(' ',strip=True)):
            return []
        raise ValueError('未识别 FRED 发布日历')
    rows = []
    for a in calendar.select('a[href="/release?rid=192"]'):
        tr = a.find_parent('tr')
        header = tr.find_previous('td',colspan='2')
        if not header:
            raise ValueError('FRED 发布行缺少日期表头')
        day = datetime.strptime(text_of(header,'span'),'%A %B %d, %Y').date()
        if day.year!=year or day < as_of - timedelta(days=1):
            continue
        clock = tr.find('td').get_text(strip=True)
        when = datetime.combine(day,datetime.strptime(clock,'%I:%M %p').time(),ZoneInfo('America/Chicago'))
        local = when.astimezone(ZoneInfo(NEW_YORK))
        code,title,impact = BLS_SERIES['Job Openings and Labor Turnover Survey']
        key = f'bls-{code}-{local.date()}'
        rows.append(event(key,key,title,local.date(),local.strftime('%H:%M'),'美国','美国劳工统计局','宏观数据',
            ['金融','出口制造'],'数据发布','已排期',['圣路易斯联储 FRED 发布日历列有本次 JOLTS 调查。'],
            impact,'核对职位空缺、招聘率与离职率。',url,'圣路易斯联储宏观发布日历',as_of))
    return rows


BEA_SERIES = {
    'Gross Domestic Product': ('gdp','美国国内生产总值（GDP）','GDP 增速及其构成影响美国经济增长与需求预期。'),
    'Personal Income and Outlays': ('pce','美国个人收入、消费支出与 PCE 价格指数','核心 PCE 通胀会影响美联储利率预期和美元走势。'),
    'U.S. International Trade in Goods and Services': ('trade','美国国际商品及服务贸易','美国进口、出口与逆差反映外需和贸易变化。'),
}


def bea(as_of, refresh):
    data = json.loads(fetch(BEA,refresh))
    known = date.fromisoformat(data.get('file_last_updated',str(as_of))[:10])
    if known > as_of:
        return []
    rows = []
    for subject,(code,title,impact) in BEA_SERIES.items():
        for stamp in sorted(set(data[subject]['release_dates'])):
            value = datetime.fromisoformat(stamp)
            if not value.tzinfo:
                raise ValueError('BEA 发布时刻缺少来源时区')
            local = value.astimezone(ZoneInfo(NEW_YORK))
            if local.date()<as_of-timedelta(days=1):
                continue
            key = f'bea-{code}-{local.date()}'
            rows.append(event(key,key,title,local.date(),local.strftime('%H:%M'),'美国',
                '美国经济分析局','宏观数据',['金融','出口制造'],'数据发布','已排期',
                [f'美国经济分析局已列出 {subject} 的发布日期。'],impact,
                '查看 BEA 新闻稿中报告所属期、数据版本及分项。',BEA,'美国经济分析局机器可读日程',known))
    return rows


# Only market-related committee business; a proposed bill or hearing is not enactment.
CONGRESS_TOPICS = [
    (r'export control|semiconduct|\bchips\b','出口管制',['半导体','电子']),
    (r'prudential|financial services|consumer financial|financial protection|banking|securities|capital markets','金融监管',['银行','证券']),
    (r'artificial intelligence|\bAI\b|intellectual property|cybersecurity','科技政策',['计算机','电子']),
    (r'tariffs?|international trade|supply chains?|procurements?|imports?|exports?','贸易政策',['出口制造']),
    (r'air traffic|aviation|airline','航空政策',['航空运输']),
    (r'energy policy|oil and gas|electric grid|critical minerals','能源政策',['能源','有色金属']),
]


def congress_topic(text):
    return next(((topic,industries) for pattern,topic,industries in CONGRESS_TOPICS
                 if re.search(pattern,text,re.I)),None)


def hearing(chamber,uid,subject,committee,day,clock,topic,status,url,known):
    label = '美国'+('众议院' if chamber=='house' else '参议院')
    title, industries = topic
    key = chamber+'-'+uid
    return event(key,key,f'{label} · {title}议程',day,clock,'美国',label,title,industries,'国会议程',status,
        [f'议题原文为 {subject}',f'承办委员会为 {committee}。'],
        f'关注{title}的监管方向和潜在合规成本，实际影响取决于后续决定或文本。',
        '跟踪会议材料、证词及是否进入立法或监管程序。',url,label+'委员会日程',known)


def senate(as_of, refresh):
    root = ElementTree.fromstring(fetch(SENATE,refresh))
    if root.tag!='css_meetings_scheduled':
        raise ValueError('未识别参议院委员会会议日程')
    rows = []
    for node in root.findall('meeting'):
        subject = node.findtext('matter','').strip()
        topic = congress_topic(subject)
        if not topic or re.match(r'^(Hearings to examine|Business meeting to consider) the nominations? of',subject):
            continue
        day = date.fromisoformat(node.findtext('date_iso_8601'))
        if day < as_of-timedelta(days=1):
            continue
        clock = (node.findtext('time_iso_8601') or '')[:5]
        updated = node.findtext('last_update','').strip()
        # The XML clock is local Eastern time, even though the secondary ISO field has two zone suffixes.
        known = datetime.strptime(updated,'%m-%d-%Y %I:%M:%S %p').replace(
            tzinfo=ZoneInfo(NEW_YORK)).astimezone(ZoneInfo(SHANGHAI)).date() if updated else as_of
        if known > as_of:
            continue
        rows.append(hearing('senate',node.findtext('identifier'),subject,node.findtext('committee'),day,clock,
                            topic,'已排期',SENATE,known))
    return rows


def house(as_of, refresh):
    first = as_of-timedelta(days=1)
    end = as_of+timedelta(days=90)
    sunday = first-timedelta(days=(first.weekday()+1)%7)
    weeks = [sunday+timedelta(days=i) for i in range(0,(end-sunday).days+1,7)]
    def week_days(start):
        stop = start+timedelta(days=6)
        url = f'{HOUSE}?WeekOf={start:%m%d%Y}_{stop:%m%d%Y}'
        page = html(fetch(url,refresh))
        verified = set()
        active = []
        for anchor in page.select('table.weekly .calendar-text a[href]'):
            match = re.search(r'DayID=(\d{8})',anchor['href'])
            if not match:
                continue
            day = datetime.strptime(match[1],'%m%d%Y').date()
            verified.add(day)
            cell = anchor.find_parent('td')
            if first<=day<=end and cell.select_one('a[id^=eventID],a[href*="ByDay.aspx?DayID="]:not([id])'):
                active.append(day)
        if verified!={start+timedelta(days=i) for i in range(7)}:
            raise ValueError(f'众议院页面实际日期与请求周 {start} 至 {stop} 不匹配')
        return active

    def day_records(day):
        # The week view truncates busy days; expand the official daily list.
        url = urljoin(HOUSE,'ByDay.aspx?DayID='+day.strftime('%m%d%Y'))
        page = html(fetch(url,refresh))
        weekday = datetime.strptime(text_of(page,'title').split('|')[0].strip(),'%A, %B %d, %Y').date()
        if weekday!=day:
            raise ValueError(f'众议院每日页面与请求日期 {day} 不匹配')
        records = []
        for a in page.select('tr a[href*="ByEvent.aspx?EventID="]'):
            if not congress_topic(a.get_text(' ',strip=True)):
                continue
            row = a.find_parent('tr')
            cols = row.find_all('td',recursive=False)
            if len(cols)<2:
                raise ValueError('众议院会议行缺少议题或时间列')
            committee = text_of(cols[0],'span.text-tiny')
            tm = re.search(r'\b(\d{1,2}:\d{2} [AP]M)\b',cols[1].get_text(' ',strip=True))
            clock = datetime.strptime(tm[1],'%I:%M %p').strftime('%H:%M') if tm else ''
            cancelled = bool(re.search(r'cancell?ed',cols[0].get_text(' ',strip=True),re.I))
            link = urljoin(url,a['href'])
            records.append((link.rsplit('EventID=',1)[1],link,day,clock,committee,cancelled))
        return records

    def detail(record):
        uid,url,day,clock,committee,cancelled = record
        p = html(fetch(url,refresh))
        title = text_of(p,'title').split('|')[0].strip()
        if not title:
            raise ValueError(f'众议院会议 {uid} 缺少标题')
        topic = congress_topic(title)
        if not topic:
            return None
        updated = re.search(r'Last Updated:\s*(\w+ \d{1,2}, \d{4} at \d{1,2}:\d{2} [AP]M)',text_of(p,'.lastUpdated'))
        known = datetime.strptime(updated[1],'%B %d, %Y at %I:%M %p').replace(
            tzinfo=ZoneInfo(NEW_YORK)).astimezone(ZoneInfo(SHANGHAI)).date() if updated else as_of
        if known>as_of:
            return None
        return hearing('house',uid,title,committee,day,clock,topic,'已取消' if cancelled else '已排期',url,known)
    results = ScheduleRows()
    errors = []
    def gather(pool, reader, keys):
        successes = []
        for job in [pool.submit(reader,key) for key in keys]:
            try:
                successes.append(job.result())
            except (OSError,ValueError,IndexError) as exc:
                errors.append(str(exc))
        return successes
    with ThreadPoolExecutor(max_workers=5) as pool:
        active = {d for dates in gather(pool,week_days,weeks) for d in dates}
        candidates = [r for records in gather(pool,day_records,sorted(active)) for r in records]
        results.extend(r for r in gather(pool,detail,candidates) if r)
    results.note = ' / '.join(errors)
    return results


def feed_batches(as_of: date, refresh: bool):
    feeds = [('美联储会议日历',fed),('国家统计局发布日程',nbs),('圣路易斯联储宏观发布日历',fred_jolts),
             ('美国劳工统计局发布日程',bls),
             ('美国经济分析局发布日程',bea),('美国参议院委员会议程',senate),('美国众议院委员会议程',house)]
    from .calendar_results import RESULT_FEEDS
    result_names = {s for s,_ in RESULT_FEEDS}
    feeds.extend(RESULT_FEEDS)
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = [(name,pool.submit(collector,as_of,refresh)) for name,collector in feeds]
        for name,job in jobs:
            try:
                lower = as_of-timedelta(days=6) if name in result_names else as_of
                if name=='圣路易斯联储 BLS 数据初值':
                    lower=as_of-timedelta(days=41)
                collected = job.result()
                rows = [e for e in collected if e['day']>=str(lower) and e['known']<=str(as_of)]
            except (OSError, ValueError, KeyError, IndexError, ElementTree.ParseError, StopIteration) as exc:
                yield name, [], f'{type(exc).__name__} · {exc}'
            else:
                for row in rows:
                    row['source'] = name
                yield name,rows,getattr(collected,'note','')

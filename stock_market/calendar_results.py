"""Verify result documents independently of a scheduled date, keeping earlier notices."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from decimal import Decimal
import csv
from hashlib import sha256
import re

import pymupdf
from urllib.parse import urljoin
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from .calendar_feeds import (BEA_SERIES, BLS_SERIES, FED, HOUSE, NBS_NEWS, NBS_SERIES, PRIOR,
                             congress_topic, event, fetch)
from .calendar_history import fed_decision
from .event_sources import FED_ARTICLE, NEW_YORK, SHANGHAI, clean, html, metadata, nbs_news, publication, text_of


def in_window(day, as_of):
    return as_of-timedelta(days=6) <= day <= as_of


def relevant_now(when, as_of):
    beijing = when.astimezone(ZoneInfo(SHANGHAI))
    return in_window(beijing.date(),as_of) and beijing <= datetime.now(ZoneInfo(SHANGHAI))


def short_id(link):
    return sha256(link.encode()).hexdigest()[:16]


def fed_results(as_of, refresh):
    page = html(fetch(FED,refresh))
    if not page.select_one('.fomc-meeting'):
        raise ValueError('未识别联储会议声明目录')
    rows = []
    for link in page.select('.fomc-meeting a[href]'):
        url = urljoin(FED,link['href'])
        match = FED_ARTICLE.search(url)
        if not match:
            continue
        day = date.fromisoformat(match[1])
        if day<as_of-timedelta(days=7) or day>as_of:
            continue
        detail = html(fetch(url,refresh))
        article = text_of(detail,'#article')
        if not article or 'Federal Reserve issues FOMC statement' not in article:
            continue
        clock = re.search(r'For release at (\d{1,2}):(\d{2}) ([ap])\.m\. E[DS]T',article,re.I)
        local = ''
        if clock:
            local = f'{int(clock[1])%12+(12 if clock[3].lower()=="p" else 0):02}:{clock[2]}'
        official = fed_decision(str(day),[article])
        if not official:
            continue
        group = f'fomc-{day}'
        row = event(group+'-result',group,official[0],day,local,'美国','美联储','货币政策',['银行','证券'],
            '决议结果','已公布',[official[1]],'利率路径影响美元融资成本、跨境资金与估值。',
            '对照主席记者会及会议纪要核查政策指引。',url,'美联储正式声明',as_of)
        row['known'] = row['day'] if local else str(as_of)
        if in_window(date.fromisoformat(row['day']),as_of):
            rows.append(row)
    return rows


def nbs_results(as_of, refresh):
    articles,_ = nbs_news(fetch(NBS_NEWS,refresh),NBS_NEWS)
    if not articles:
        raise ValueError('未识别国家统计局最新发布目录')
    rows = []
    for a in articles:
        if not a.day or not in_window(date.fromisoformat(a.day),as_of):
            continue
        code = next((code for code,(keyword,_) in PRIOR.items() if keyword in a.title),None)
        if not code:
            continue
        detail = html(fetch(a.url,refresh))
        day,clock = publication(metadata(detail,'PubDate'))
        if day!=a.day or not metadata(detail,'ArticleTitle'):
            continue
        title = metadata(detail,'ArticleTitle')
        series = next(v for v in NBS_SERIES.values() if v[0]==code)
        content = text_of(detail,'.txt-content').replace(' ','')
        pattern = PRIOR[code][1]
        facts = []
        if pattern and (matched := re.search(pattern,content)):
            facts.append(matched[0]+'。')
        if '%' in title:
            facts.append(title+'。')
        if not facts:
            continue
        group = f'nbs-{code}-{day}'
        rows.append(event(group+'-result',group,title,date.fromisoformat(day),clock[:5],'中国','国家统计局',
            '宏观数据',[series[1]],'数据结果','已公布',facts,series[2],
            '对照统计局表格核查分项、调查范围及可比口径。',a.url,'国家统计局正式发布',day))
    return rows


def bea_results(as_of, refresh):
    root = ElementTree.fromstring(fetch('https://apps.bea.gov/rss/rss.xml',refresh))
    rows = []
    for item in root.findall('.//item'):
        when = parsedate_to_datetime(item.findtext('pubDate'))
        if not relevant_now(when,as_of):
            continue
        title = item.findtext('title','')
        if title.startswith(('GDP,','GDP (','Gross Domestic Product,')):
            series = 'Gross Domestic Product'
        else:
            series = next((s for s in BEA_SERIES if title.startswith(s)),None)
        if not series:
            continue
        url = item.findtext('link')
        summary = html(item.findtext('description','').encode()).get_text(' ',strip=True)
        code,label,impact = BEA_SERIES[series]
        if code=='gdp':
            match = re.search(r'GDP\) (increased|decreased) at an annual rate of ([\d.]+) percent in the (\w+) quarter of (\d+)',summary,re.I)
            if match:
                direction = '增长' if match[1].lower()=='increased' else '下降'
                phrase = {'first':'一','second':'二','third':'三','fourth':'四'}[match[3].lower()]
                facts = [f'{match[4]} 年第{phrase}季度实际 GDP 季环比折年率{direction} {match[2]}%。']
            else:
                facts = [summary.split('. ')[0]+'.']
        else:
            match = re.search(r'Personal income (increased|decreased) [^(]+\(([\d.]+) percent at a monthly rate\) in (\w+)',summary,re.I)
            if match:
                change = '增长' if match[1].lower()=='increased' else '下降'
                month = datetime.strptime(match[3],'%B').month
                facts = [f'{month} 月美国个人收入环比{change} {match[2]}%。']
            else:
                facts = [summary.split('. ')[0]+'.']
        local = when.astimezone(ZoneInfo(NEW_YORK))
        group = f'bea-{code}-{local.date()}'
        rows.append(event(group+'-result',group,label+'公布',local.date(),local.strftime('%H:%M'),'美国',
            '美国经济分析局','宏观数据',['金融','出口制造'],'数据结果','已公布',facts,impact,
            '查阅正式新闻稿中的统计期、估计版本和具体分项。',url,'美国经济分析局正式发布',
            when.astimezone(ZoneInfo(SHANGHAI)).date()))
    return rows


def bls_results(as_of, refresh):
    # Only the official production news feeds provide verified release results.
    topics = [('empsit','Employment Situation'),('cpi','Consumer Price Index'),('ppi','Producer Price Index'),
              ('jolts','Job Openings and Labor Turnover Survey')]
    def check(pair):
        name,subject = pair
        root = ElementTree.fromstring(fetch(f'https://www.bls.gov/feed/{name}.rss',refresh))
        nodes = root.findall('{*}entry')
        if not nodes:
            raise ValueError('未识别 BLS 正式数据发布订阅')
        out = []
        for node in nodes:
            when = datetime.fromisoformat(node.findtext('{*}published'))
            if not relevant_now(when,as_of):
                continue
            summary = clean(node.findtext('{*}content',''))
            link = node.find('{*}link').get('href','')
            if '/archives/' not in link or not re.search(r'\d',summary):
                continue
            code,title,impact = BLS_SERIES[subject]
            local = when.astimezone(ZoneInfo(NEW_YORK))
            # BLS schedule IDs use the reference month. Obtain it from the original title/body.
            period = re.search(r'\b(?:in|for) (January|February|March|April|May|June|July|August|September|October|November|December)\b',summary)
            if code!='jolts' and period:
                month = datetime.strptime(period[1],'%B').month
                ref = f'{local.year-(month>local.month)}-{month:02}'
            else:
                ref = str(local.date())
            group = f'bls-{code}-{ref}'
            out.append(event(group+'-result',group,title+'公布',local.date(),local.strftime('%H:%M'),'美国',
                '美国劳工统计局','宏观数据',['金融','出口制造'],'数据结果','已公布',[summary],impact,
                '查看 BLS 原文中的实际数值与修订。',link,'美国劳工统计局正式发布',
                when.astimezone(ZoneInfo(SHANGHAI)).date()))
        return out
    with ThreadPoolExecutor(max_workers=4) as pool:
        return [row for group in pool.map(check,topics) for row in group]


ALFRED_SERIES = {
    'PAYEMS': ('jobs','非农就业人数','千人','Employment Situation'),
    'CPIAUCSL': ('cpi','城市居民消费价格指数','指数（1982—1984=100）','Consumer Price Index'),
    'PPIFIS': ('ppi','最终需求生产者价格指数','指数（2009 年 11 月=100）','Producer Price Index'),
    'JTSJOL': ('jolts','非农职位空缺','千个','Job Openings and Labor Turnover Survey'),
}


def vintage_data(series, vintage, refresh):
    url = f'https://alfred.stlouisfed.org/graph/alfredgraph.csv?id={series}&vintage_date={vintage}'
    # Require the vintage-specific column: a current-series CSV is unsuitable.
    column = series+'_'+vintage.replace('-','')
    reader = csv.DictReader(fetch(url,refresh).decode('utf-8-sig').splitlines())
    if column not in (reader.fieldnames or []):
        raise ValueError('ALFRED 未返回请求版本 '+column)
    values = {r['observation_date']:Decimal(r[column]) for r in reader if r[column] not in ('','.')}
    if not values:
        raise ValueError('ALFRED 版本无数值 '+column)
    return values,url


def alfred_results(as_of, refresh):
    def series_results(series):
        code,label,unit,subject = ALFRED_SERIES[series]
        url = f'https://alfred.stlouisfed.org/series/downloaddata?seid={series}'
        form = html(fetch(url,refresh)).find('select',attrs={'name':'form[selected_vintage_dates][]'})
        if not form:
            raise ValueError('ALFRED 未找到已实际发布的版本日期')
        dates = sorted(a['value'] for a in form.select('option[value]') if re.fullmatch(r'\d{4}-\d{2}-\d{2}',a['value']))
        out = []
        for prior,vintage in zip(dates,dates[1:]):
            day = date.fromisoformat(vintage)
            # Include the last monthly observation as context for the next release.
            if not as_of-timedelta(days=41)<=day<=as_of:
                continue
            values,url = vintage_data(series,vintage,refresh)
            older,_ = vintage_data(series,prior,refresh)
            last = max(values)
            if last <= max(older):  # A revision without a new observation is not an initial release.
                continue
            period = last[:7]
            group = f'bls-{code}-{vintage if code=="jolts" else period}'
            facts = [f'{period} 的季调{label}初值为 {values[last]:,} {unit}。使用 ALFRED {vintage} 数据版本。']
            periods = sorted(values)
            if len(periods)>1:
                previous = values[periods[-2]]
                change = values[last]-previous
                if code in ('jobs','jolts'):
                    facts.append(f'同版本较上月变动 {change:+,} {unit}。')
                elif previous:
                    facts.append(f'使用同版本指数计算，环比变动 {100*change/previous:+.2f}%。')
            out.append(event(group+'-vintage-result',group,label+'初值已归档',day,'','美国','美国劳工统计局',
                '宏观数据',['金融','出口制造'],'首次数据版本','已公布',facts,BLS_SERIES[subject][2],
                '后续修订须与这一首次可见的数据版本分别比较。',url,'圣路易斯联储 BLS 数据初值',vintage))
        return out
    with ThreadPoolExecutor(max_workers=4) as pool:
        return [r for items in pool.map(series_results,ALFRED_SERIES) for r in items]


# Match the quoted source phrase on the indicated PDF page before using a reviewed translation.
TESTIMONY_NOTES = [
    (2,'from $3 billion to $6 billion','证人称，银行监管机构发布临时最终规则，将可采用 18 个月检查周期的资产门槛从 30 亿美元提高至 60 亿美元。'),
    (2,'estimated $64 billion in capital','证人估计，调整资本、检查周期、第三方风险管理等措施可释放约 640 亿美元资本。'),
    (4,'existing authority under the Bank Service Company Act','证人建议国会明确银行监管机构依据《银行服务公司法》监管核心系统处理商等第三方服务商的权限。'),
    (6,'When the equity ratio falls below 1.20 percent','证人说明，信用社存款保险基金净值比率低于 1.20%，或预计六个月内低于该线时，管理委员会须征收保费或制定恢复计划。'),
    (19,'up to 20 percent of total liabilities','证人介绍 FDIC 拟议规则，符合条件的托管存款可在总负债 20% 的额度内适用经纪存款认定例外。'),
    (14,'strong enforcement of existing civil rights and consumer protection laws','证人主张强化现有民权法和消费者保护法的执行，以应对歧视和不当企业行为带来的负担。'),
    (4,'headcount was 1,039 employees','证人称，消费者金融保护局 2026 年 11 月 1 日有 1,039 名雇员，低于 2025 年高点 1,755 人。'),
    (4,'including limits on overdraft and credit card late fees','证人建议国会将透支费和信用卡滞纳金上限等消费者保护措施写入法律。'),
    (6,'to $8 for large credit card issuers','证人提及 CFPB 2024 年规则将大型信用卡发卡机构的滞纳金基准降至 8 美元，并讨论了相关节费估算。'),
    (7,'the $10 billion supervision threshold','证人建议国会重新评估 CFPB 的 100 亿美元监管门槛及对多数保险公司和汽车经销商的豁免。'),
    (8,'bank-like activity should be subject to bank-like regulation','证人主张经营类银行业务的机构应接受相应监管，可申请银行牌照或与承担资本和监管义务的银行合作。'),
    (6,'regulated banks should be the ones powering it','证人认为，银行服务将更多地嵌入软件和交易平台，受监管银行应提供底层服务。'),
    (5,'losing about $16 billion to fraud in 2025','证人援引美国联邦贸易委员会数据称，消费者报告的 2025 年欺诈损失约为 160 亿美元，并认为实际损失可能更高。'),
]


def testimony_facts(body):
    if not body.startswith(b'%PDF-'):
        return []
    with pymupdf.open(stream=body,filetype='pdf') as pdf:
        pages = [clean(p.get_text(sort=True)) for p in pdf]
    notes = [f'{note}（证词 PDF 第 {page} 页）' for page,marker,note in TESTIMONY_NOTES
             if page<=len(pages) and marker in pages[page-1]]
    if notes:
        return notes[:2]
    # New documents can be published before a reviewed Chinese translation exists.
    # Prefer complete, short sentences with a policy instrument or a quantitative statement.
    candidates = []
    for page,body_text in enumerate(pages,1):
        for sent in re.split(r'(?<=[.!?])\s+(?=[A-Z])',body_text):
            if not 9 <= len(sent.split()) <= 24 or re.search(r'https?://|www\.|thank|opportunity to|Testimony of',sent,re.I):
                continue
            instrument = re.search(r'\b(capital|licens\w*|regulat\w*|consumer|enforcement|tariffs?|rules?|sanctions?|fees|fraud|export controls?)\b',sent,re.I)
            action = re.search(r'\b(recommend|should|must|require\w*|propos\w*|increas\w*|reduc\w*|protect\w*|prohibit\w*)\b',sent,re.I)
            if instrument and (action or re.search(r'\d',sent)):
                candidates.append((page,sent))
    if not candidates:
        return []
    page,sent = candidates[0]
    return [f'证人书面陈述原文（PDF 第 {page} 页）“{sent}”']


def house_results(as_of, refresh):
    # Include nearby upcoming hearings because witnesses may file written statements in advance.
    days = [as_of+timedelta(days=n) for n in range(-7,4)]
    def index(day):
        url = urljoin(HOUSE,'ByDay.aspx?DayID='+day.strftime('%m%d%Y'))
        page = html(fetch(url,refresh))
        if not page.title or day.strftime('%Y') not in page.title.get_text():
            raise ValueError('众议院每日议程页日期无法核实')
        return {(urljoin(HOUSE,a['href']),a.get_text(' ',strip=True)) for a in page.select('a[href*="ByEvent.aspx?EventID="]')
                if congress_topic(a.get_text(' ',strip=True))}
    def papers(record):
        url,subject = record
        page = html(fetch(url,refresh))
        uid = url.split('EventID=')[-1]
        topic,industries = congress_topic(subject)
        out = []
        for panel in page.select('.witnessPanel'):
            witness = text_of(panel,'p > strong')
            for li in panel.select('li'):
                if not li.get_text(' ',strip=True).startswith('Witness Testimony'):
                    continue
                stamp = re.search(r'Added\s+(\d{1,2}/\d{1,2}/\d{4}) at (\d{1,2}:\d{2} [AP]M)',li.get_text(' ',strip=True))
                a = li.select_one('a[href]')
                if not stamp or not witness or a is None:
                    continue
                when = datetime.strptime(' '.join(stamp.groups()),'%m/%d/%Y %I:%M %p').replace(tzinfo=ZoneInfo(NEW_YORK))
                if not relevant_now(when,as_of):
                    continue
                paper = urljoin(url,a['href']).replace('http://','https://',1)
                facts = testimony_facts(fetch(paper,refresh))
                if not facts:
                    continue
                group = 'house-'+uid
                out.append(event(group+'-paper-'+short_id(paper),group,f'众议院已公开 {witness} 书面证词',
                    when.date(),when.strftime('%H:%M'),'美国','美国众议院',topic,industries,'书面证词','材料已公开',
                    [f'所属听证议题为 {subject}。',*facts],
                    '证词展示证人提交的观点，可与委员会后续决定对照。','跟踪问答记录、立法草案和监管公告。',
                    paper,'美国众议院书面证词',when.astimezone(ZoneInfo(SHANGHAI)).date()))
        return out
    with ThreadPoolExecutor(max_workers=6) as pool:
        records = set().union(*pool.map(index,days))
        return [r for group in pool.map(papers,sorted(records)) for r in group]


def senate_results(as_of, refresh):
    index = 'https://www.banking.senate.gov/hearings'
    page = html(fetch(index,refresh))
    if not page.select_one('tr.vevent'):
        raise ValueError('未识别参议院银行委员会听证目录')
    rows = []
    for tr in page.select('tr.vevent'):
        a = tr.select_one('a.url.summary')
        dt = tr.select_one('time[datetime]')
        if not a or not dt:
            continue
        hearing_day = date.fromisoformat(dt['datetime'][:10])
        if not in_window(hearing_day,as_of):
            continue
        subject = a.get_text(' ',strip=True)
        topic = congress_topic(subject)
        if not topic:
            continue
        url = urljoin(index,a['href'])
        detail = html(fetch(url,refresh))
        for paper in detail.select('a.hearing-pdf[href]'):
            if 'testimony' not in paper.get_text(' ',strip=True).lower():
                continue
            link = urljoin(url,paper['href'])
            facts = testimony_facts(fetch(link,refresh))
            if not facts:
                continue
            group = 'senate-banking-'+short_id(url)
            if url.endswith('/protecting-americas-ai-advantage-oversight-of-us-export-controls'):
                group = 'senate-338900'
            rows.append(event(group+'-paper-'+short_id(link),group,'参议院银行委员会听证书面证词',
                hearing_day,'','美国','美国参议院银行委员会',topic[0],topic[1],'听证资料','材料已公开',
                [f'委员会已公开该场听证的书面证词。正式议题为 {subject}。','所列日期为对应听证的当地日期，证词上传时间未披露。',*facts],
                '关注证词披露的行业和监管问题。','跟踪委员会后续记录与正式文件。',link,'参议院银行委员会书面证词',as_of))
    return rows


RESULT_FEEDS = [('美联储正式声明',fed_results),('国家统计局正式发布',nbs_results),
                ('美国经济分析局正式发布',bea_results),('美国劳工统计局正式发布',bls_results),
                ('圣路易斯联储 BLS 数据初值',alfred_results),('美国众议院书面证词',house_results),
                ('参议院银行委员会书面证词',senate_results)]

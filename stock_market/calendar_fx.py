"""U.S. Treasury currency reports and official U.S.–China economic/financial working groups."""
from calendar import month_name
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
from pathlib import Path
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from requests import RequestException

from .calendar_policy import policy_row
from .event_sources import PBOC, SHANGHAI, article_fields, pboc_news
from .objects import glob_raw
from .sources import ROOT, get, read_archive

BASE = 'https://home.treasury.gov'
REPORT_INDEX = BASE + '/policy-issues/international/macroeconomic-and-foreign-exchange-policies-of-major-trading-partners-of-the-united-states'
NEWS_INDEX = BASE + '/news-data/press-releases/manifest.json'
FX = '美国财政部汇率报告'
GROUPS = '美国财政部中美工作组'
CN = '中国人民银行中美金融工作组'
REPORT_TITLE = re.compile(r'\breport\b.*?(?:exchange rate policies|foreign exchange policies)', re.I)
GROUP_TITLE = re.compile(r'\b(?:economic|financial) working groups?\b', re.I)
CHINA = re.compile(r'\bChina\b|\bChinese\b|\bPRC\b', re.I)
ORDINALS = dict(zip('first second third fourth fifth sixth seventh eighth ninth tenth'.split(), '一二三四五六七八九十'))
FX_IMPACT = '美方对汇率干预与政策透明度的评估会影响人民币政策预期，外贸企业可关注结售汇成本和汇率对订单利润的影响。'
FX_NEXT = '跟踪下一份正式报告的观察名单、认定结论和外汇干预口径。'
GROUP_IMPACT = '跨境经营机构可据会后确认的议题跟踪监管协作，实际业务变化取决于后续规则或正式协议。'
GROUP_NEXT = '核对双方会后通报、后续技术交流与正式实施文件。'

# Distinct Chinese summaries from the matched Treasury news releases.
FINDINGS = {
    'jl10024': '美方报告称中国减少了外汇市场干预，并呼吁在人民币面临升值压力时也持续减少干预。',
    'jl0220': '报告分析8月11日人民币中间价形成机制调整，关注市场力量能否在升值与贬值两个方向发挥作用。',
    'jl0443': '美国首次按2015年贸易法设立观察名单，中国等5个经济体列入。报告称中国对美双边贸易顺差和经常账户顺差达到对应标准。',
    'jl0584': '中国等6个经济体列入观察名单。美方称中国当期外汇干预意在抑制人民币快速贬值，并要求增加汇率管理透明度。',
    'sm0044': '财政部将中国、德国、日本、韩国、瑞士和台湾地区列入汇率政策观察名单。',
    'sm0183': '财政部将中国、德国、日本、韩国和瑞士共5个经济体列入观察名单。',
    'sm0348': '观察名单包括中国等原有5个经济体，本期新增印度，合计6个。',
    'sm528': '包括中国在内的6个经济体列入观察名单。美方估计央行当年直接干预有限，同时关注人民币走弱和政策透明度。',
    'sm696': '名单包含中国等9个经济体。美方称过去一年人民币兑美元下跌约8%，将继续就汇率问题与中方沟通。',
    'sm873': '美国财政部称当前无主要贸易伙伴符合相关操纵汇率或强化分析标准，中国列入10个经济体的观察名单。美方提及中方关于避免竞争性贬值的承诺。',
    'sm1212': '中国列入10个经济体的观察名单。美方要求提高外汇干预、国有银行外汇活动及离岸人民币市场操作的透明度。',
    'jy0131': '中国列入11个经济体的观察名单，爱尔兰和墨西哥新加入。美方关注央行与国有银行外汇活动之间的关系。',
    'jy0513': '包括中国在内的12个经济体列入观察名单，美方要求中方披露外汇干预情况、提高汇率机制透明度。',
    'jy0813': '财政部将中国等12个经济体列入观察名单。报告关注中国汇率机制和外汇干预数据披露。',
    'jy1094': '财政部将中国、日本、韩国、德国、马来西亚、新加坡和台湾地区列入观察名单。',
    'jy1546': '观察名单包括中国等7个经济体。美方对瑞士继续开展强化双边沟通，同时要求中国提高外汇干预透明度。',
    'jy1889': '财政部将中国、德国、马来西亚、新加坡、台湾地区及越南列入观察名单，并关注中国房地产部门压力。',
    'jy2419': '报告将中国等7个经济体列入观察名单，重申关注中国未公布外汇干预数据及相关政策透明度。',
    'jy2714': '中国、日本、韩国、新加坡、台湾地区、越南和德国列入观察名单。报告再次要求中方提高外汇政策透明度。',
    'sb0157': '包括中国在内的9个经济体列入观察名单。美方在人民币面临贬值压力的背景下，未在本期将中国认定为汇率操纵方。',
    'sb0373': '截至2025年6月的四个季度内，没有主要贸易伙伴同时符合强化分析的三项标准。包括中国在内的10个经济体列入观察名单，本期新增泰国。',
    'sb0574': '截至2025年12月的四个季度内，美方未认定任何主要贸易伙伴操纵汇率。包括中国在内的10个经济体继续列入观察名单，与1月相同。',
}
GROUP_NOTES = {
    'jy1760': '双方设立两个副部长级沟通渠道。经济工作组由两国财政部牵头，金融工作组由中国人民银行与美国财政部牵头。',
    'jy1835': '双方以视频方式交流约两小时，讨论国内和全球宏观经济形势；美方通稿同时预告首次金融工作组会议在10月25日举行。',
    'jy1842': '首次金融工作组视频会议约两小时，讨论金融稳定、监管、可持续金融及反洗钱合作。',
    'jy2033': '1月18日至19日在北京讨论金融稳定、资本市场及跨境支付，并回顾气候压力测试和全球系统重要性银行处置框架的技术交流。',
    'jy2078': '2月5日至6日在北京讨论宏观经济形势和低收入国家债务。美方提出产业政策和产能问题，双方同意4月再会。',
    'jy2257': '耶伦听取双方经济平衡增长交流进展，以及反洗钱合作和金融稳定技术演练计划。当天经济工作组在美国举行第四次会议。',
    'jy2256': '耶伦在会前发言中将金融稳定、反洗钱与气候融资列为合作议题，同时提出对中国产业政策及产能外溢影响的关切。',
    'jy2541': '8月15日至16日在上海讨论跨境支付、数据和金融稳定，双方互换应对金融压力事件的联络安排。',
    'jy2595': '9月19日至20日在北京讨论均衡增长、低收入国家融资和债务，并交换对产业政策及产能问题的意见。',
    'jy2683': '10月25日在华盛顿讨论中国近期刺激政策及低收入国家流动性挑战，美方再次提出对产业产能的关切。',
    'jy2705': '10月28日在华盛顿讨论宏观金融形势、银行承压时的沟通机制、气候及保险风险，反洗钱交流同期举行。',
    'jy2749': '12月12日在约翰内斯堡讨论中国近期刺激政策、债务与低收入国家流动性，美方提出产能等关切。',
    'jy2750': '12月15日至16日在南京讨论跨境数据、支付及互换安排；美联邦保险办公室与中国金融监管总局签署保险领域信息共享谅解备忘录。',
}


def index_news(as_of, refresh):
    manifest = json.loads(get('calendar-fx-index', NEWS_INDEX, refresh=refresh)[0])
    shards = [s for s in manifest['searchShards'] if s['endYear'] >= 2015 and s['startYear'] <= as_of.year]
    if not shards:
        raise ValueError('财政部新闻检索未列出所需年份')

    def load(shard):
        raw = get('calendar-fx-index', urljoin(BASE, shard['path']),
                  refresh=refresh and shard['endYear'] >= as_of.year - 1)[0]
        records = json.loads(raw)['items']
        if len(records) != shard['count']:
            raise ValueError(f'财政部{shard["startYear"]}年新闻索引记录数不一致')
        return [r for r in records if r['date'] <= as_of.isoformat()]
    with ThreadPoolExecutor(max_workers=4) as pool:
        return [r for batch in pool.map(load, shards) for r in batch]


def article_text(url):
    markup = get('calendar-fx-article', url)[0]
    soup = BeautifulSoup(markup, 'html.parser', from_encoding='utf-8')
    body = soup.select_one('.field--name-field-news-body')
    if not body:
        raise ValueError('财政部新闻正文缺失 ' + url)
    return ' '.join(body.stripped_strings)


def source_facts(raw, reviewed):
    if reviewed:
        return [reviewed]
    sentences = re.split(r'(?<=[.!?])\s+(?=[A-Z])', ' '.join(raw.split()))
    useful = [s for s in sentences if 40 <= len(s) <= 500 and CHINA.search(s) and
              re.search(r'monitoring list|exchange rate|agree|discuss|cooperation|transparency|intervention', s, re.I)]
    return useful[:2]


def build_row(key, source, topic, title, day, url, facts, kind):
    row = policy_row(key, '美国财政部', '美国', topic, title, day, day, url, kind, facts,
                     FX_IMPACT if source == FX else GROUP_IMPACT, FX_NEXT if source == FX else GROUP_NEXT)
    row.update(source=source, status='已发布', industries=['银行', '进出口贸易'] if source == FX else ['银行', '非银金融', '进出口贸易'])
    return row


def report_rows(news, as_of, refresh):
    raw, receipt = get('calendar-intl', REPORT_INDEX, refresh=refresh)
    page = BeautifulSoup(raw, 'html.parser', from_encoding='utf-8')
    matched = {item['date'][:7]: item for item in news if REPORT_TITLE.search(item['title'])}
    reports = []
    for a in page.select('main a[href]'):
        match = re.fullmatch(r'(\w+) (20\d{2}) Report\s*\|?', a.get_text(' ', strip=True))
        if not match or match[1] not in month_name or int(match[2]) < 2015:
            continue
        month = f'{match[2]}-{list(month_name).index(match[1]):02}'
        if month > as_of.strftime('%Y-%m'):
            continue
        pdf = urljoin(REPORT_INDEX, a['href'])
        item = matched.get(month)
        title = f'美国财政部公布汇率报告（{month}）'
        if item:
            url = urljoin(BASE, item['url'].rstrip('/'))
            raw_article = article_text(url)
            facts = source_facts(raw_article, FINDINGS.get(item['url'].strip('/').split('/')[-1]))
            entry = build_row('treasury-fx-' + month, FX, '汇率政策', title, item['date'], url, facts, '报告公布')
            entry['evidenceUrl'] = pdf
        else:
            # Month labels or PDF file metadata do not establish a release day.
            if receipt.fetched[:10] > as_of.isoformat():
                continue
            entry = build_row('treasury-fx-' + month, FX, '汇率政策', title, '', pdf,
                              ['财政部目录列示本期报告，具体发布日期和涉华结论待核对。'], '报告归档')
            entry.update(known=receipt.fetched[:10], precision='month', period=month, quality='待补充')
        reports.append(entry)
    if not reports and as_of >= date(2015, 5, 1):
        raise ValueError('汇率报告官方目录未解析到报告')
    for item in news:
        if re.search('designates China as a currency manipulator', item['title'], re.I):
            href = urljoin(BASE, item['url'].rstrip('/'))
            if 'Currency Manipulator' in article_text(href):
                reports.append(build_row('treasury-fx-designation-' + item['date'], FX, '汇率政策',
                    '美国财政部认定中国为汇率操纵方', item['date'], href,
                    ['美国财政部长根据1988年贸易法作出认定，表示将与国际货币基金组织沟通。这是一次单独的政策公告。'], '正式认定'))
    return reports


def group_rows(news):
    rows = []
    for item in news:
        title = item['title']
        if not (GROUP_TITLE.search(title) and CHINA.search(title)):
            continue
        code = item['url'].strip('/').split('/')[-1]
        url = urljoin(BASE, item['url'].rstrip('/'))
        raw = article_text(url)
        facts = source_facts(raw, GROUP_NOTES.get(code))
        name = '经济' if 'economic' in title.lower() else '金融'
        if 'financial' in title.lower() and 'economic' in title.lower():
            name = '经济与金融'
        number = next((num for word, num in ORDINALS.items() if re.search(r'\b' + word + r'\b', title, re.I)), '')
        stage = '成立公告' if 'announces launch' in title.lower() else '会前讲话' if title.startswith('Remarks') else '会后通报'
        label = f'中美{name}工作组' + ('第'+number+'次会议' if number else '') + ' · ' + stage
        row = build_row('treasury-working-' + code, GROUPS, '金融外交', label, item['date'], url, facts, stage)
        if number:
            row['group'] = 'us-china-' + name + '-' + number
        rows.append(row)
    return rows


def chinese_group_rows(as_of, refresh):
    # Reuse the official historical index snapshots and check new releases on the live front pages.
    entries = {}
    urls = [PBOC + 'index.html', PBOC + '11040-2.html']
    for url in urls:
        raw = get('event-list-pboc', url, refresh=refresh)[0]
        for row in pboc_news(raw, url)[0]:
            if '中美金融工作组' in row.title:
                entries[row.url] = row
    for path in glob_raw(ROOT, 'data/raw/event-list-pboc'):
        raw = read_archive(path)
        if '中美金融工作组'.encode() in raw:
            for row in pboc_news(raw, PBOC)[0]:
                if '中美金融工作组' in row.title:
                    entries.setdefault(row.url, row)
    result = []
    for row in entries.values():
        if row.day > as_of.isoformat():
            continue
        raw = get('calendar-fx-pboc', row.url)[0]
        soup = BeautifulSoup(raw, 'html.parser', from_encoding='utf-8')
        _, _, published, clock = article_fields('pboc', row, soup)
        root = soup.select_one('#zoom')
        if not root:
            raise ValueError('央行工作组通稿正文缺失 ' + row.url)
        clauses = [s.strip() for s in re.split('。', root.get_text('', strip=True)) if len(s.strip()) > 10]
        facts = [s for s in clauses if re.search('签署|交换|交流|沟通|讨论|演练|互换', s)][:3] or clauses[:1]
        ordinal = re.search(r'第([一二三四五六七八九十]+)次', row.title)
        # The date in a meeting's body may precede publication. Anchor to the PBOC stamp.
        item = policy_row('pboc-working-' + published, '中国人民银行', '中国', '金融外交',
                          row.title + ' · 中方通报', published, published, row.url, '会后通报',
                          facts, GROUP_IMPACT, GROUP_NEXT)
        item.update(source=CN, status='已发布', industries=['银行', '非银金融'], timezone=SHANGHAI)
        if clock:
            item.update(time=clock[:5], localTime=clock[:5], precision='minute')
        if ordinal:
            item['group'] = 'us-china-金融-' + ordinal[1]
        result.append(item)
    return result


def fx_batches(as_of, refresh):
    try:
        news = index_news(as_of, refresh)
    except (ValueError, KeyError, OSError, RequestException) as error:
        yield FX, [], str(error)
        yield GROUPS, [], str(error)
    else:
        for label, task in [(FX, lambda: report_rows(news, as_of, refresh)), (GROUPS, lambda: group_rows(news))]:
            try:
                yield label, task(), ''
            except (ValueError, KeyError, OSError, RequestException) as error:
                yield label, [], str(error)
    try:
        yield CN, chinese_group_rows(as_of, refresh), ''
    except (ValueError, KeyError, OSError, RequestException) as error:
        yield CN, [], str(error)

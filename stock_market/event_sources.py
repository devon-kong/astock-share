"""Archive public policy and macro releases for the market event timeline."""
from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import date, datetime
import csv
import json
import re
from urllib.parse import urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
from requests.exceptions import RequestException

from .sources import ROOT, get, atomic_bytes

START = '2015-01-01'
SHANGHAI = 'Asia/Shanghai'
NEW_YORK = 'America/New_York'
OUTPUT = ROOT / 'data/events-official.json'
COVERAGE = ROOT / 'data/event-source-coverage.json'
XINHUA_20261127 = ('https://www.xinhuanet.com/politics/leaders/20261127/'
                   'a7c52bc55082444da343d42d738f28b8/c.html')
XINHUA_20240926 = ('https://www.news.cn/politics/leaders/20240926/'
                   'd20b90ff7b704f7a8638d697d85ae621/c.html')
POLITBURO_REPRINT_20240926 = 'https://www.12371.cn/2024/09/26/ARTI1727327580274267.shtml'
GOV_20261127 = 'https://www.gov.cn/yaowen/liebiao/202611/content_7087445.htm'
GOV_NEWS = 'https://www.gov.cn/yaowen/liebiao/YAOWENLIEBIAO.json'
GOV_MISSING_COPY = {
    'https://www.gov.cn/yaowen/liebiao/202401/content_6924498.htm': (
        'https://www.mee.gov.cn/ywdt/szyw/202401/t20240105_1061369.shtml', '2024-01-05'),
}
GOV_BACKFILL = tuple('https://zh.wikipedia.org/wiki/国务院常务会议_(第' + term + '届)'
                     for term in ('十二', '十三', '十四'))
CSRC = 'https://www.csrc.gov.cn/csrc/c100028/common_xq_list.shtml'
CSRC_API = 'https://www.csrc.gov.cn/searchList/a1a078ee0bc54721ab6b148884c784a8'
PBOC = 'https://www.pbc.gov.cn/goutongjiaoliu/113456/113469/'
NBS = 'https://www.stats.gov.cn/sj/zxfb/'
FED = 'https://www.federalreserve.gov/monetarypolicy/'
PARTY = 'https://cpc.people.com.cn/GB/64162/448263/index.html'
POLITBURO = 'https://www.12371.cn/special/zzjhy/'
TREASURY = 'https://gss.mof.gov.cn/gzdt/zhengcefabu/'
USTR = 'https://www.ustr.gov/about/policy-offices/press-office/press-releases/2026'
PLENUM_ORIGINALS = {
    '中国共产党第二十届中央委员会第五次全体会议公报': (
        'https://www.news.cn/politics/20261029/1ed1fdb0c2c9490385fbc74a9989f5cc/c.html',
        '2026-10-29'),
}
GOV_TITLE = re.compile(r'^[（(]?(?:受权发布|新华社快讯|快讯)[）)丨｜：: ]*')
COUNCIL = re.compile(r'^李(?:强|克强)主持(?:召开)?国务院(?:第[一二三四五六七八九十]+次)?(?:常务会|全体会议)')
CENTRAL = re.compile(r'^中共中央政治局召开会议.*(?:经济|经济工作|改革开放|产业|金融|资本市场|五年规划|房地产)|'
                     r'^中央经济工作会议在北京举行|^中央金融工作会议在北京举行')
REGULATOR = re.compile(
    r'^中国证监会传达学习贯彻国务院常务会议精神|'
    r'^(?:中国证监会|证监会|六部门|五部门).{0,48}(?:发布|印发|实施|出台|启动|推进|部署|优化|调整|'
    r'公开征求意见|推动).{0,45}(?:资本市场|稳市场|长期资金|上市公司|交易制度|分红|回购|减持|'
    r'注册制|科创板|创业板|融资融券|证券交易|程序化交易|公募基金|证券基金|场外衍生品|再融资)'
)
MONEY = re.compile(
    r'人民银行.{0,20}(?:下调|降低|上调|调整)(?:金融机构)?(?:存款准备金率|政策利率|金融机构外汇存款准备金率)|'
    r'货币政策委员会.{0,24}(?:例会|季度会议)|中国货币政策执行报告|金融稳定报告|'
    r'贷款市场报价利率（LPR）|^中国人民银行.{0,20}(?:互换便利|股票回购增持再贷款)|'
    r'支持资本市场两项工具座谈会|人民币存贷款利率管理规定|大额存单管理办法|'
    r'人民银行.{0,35}(?:住房贷款|首付款比例|存量房贷利率)'
)
STATS = re.compile(
    r'^\d{4}年\d+月份居民消费价格|^\d{4}年\d+月份工业生产者出厂价格|'
    r'^\d{4}年\d+月中国采购经理指数|'
    r'^(?:\d{4}年)?(?:[一二三四]季度|上半年|前三季度|全年|\d+月份|[一二三四五六七八九十]+月份)'
    r'国民经济(?:运行|延续|持续|保持|平稳|延续|稳中)|^\d{4}年国民经济和社会发展统计公报'
)
TARIFF = re.compile(r'(?:美国|加拿大|欧盟|非洲建交国).{0,58}(?:加征|零关税)|'
                    r'(?:对美|对加|对欧).{0,22}(?:加征关税|排除|反制)|'
                    r'关税调整方案|调整.{0,12}进出口关税')
US_TRADE = re.compile(r'(?=.*\bChina(?:’s|\b))(?=.*(?:Tariffs?|Section 301|trade|China Board|export|market access))', re.I)
TRADE = re.compile(r'^(?:中美|中欧).{0,35}(?:经贸.{0,20}联合声明|关税.{0,15}联合声明|经贸.{0,20}达成共识)')
DATE = re.compile(r'(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})(?:日)?')
STAMP = re.compile(DATE.pattern + r'[T\s-]*(\d{1,2}:\d{2}(?::\d{2})?)')
URL_DATE = re.compile(r'/(\d{4})-(\d{2})/(\d{2})/|/(\d{4})[-/]?(\d{2})(\d{2})/')
FED_ARTICLE = re.compile(r'/newsevents/pressreleases/monetary(\d{8})a\.htm$')

# Calendar labels describe records, not expected event counts.
SOURCES = {
    'government': ('中国政府网要闻', GOV_NEWS, '近期滚动400条，筛选国务院会议、中央经济/金融会议、相关政治局会议和经贸声明'),
    'council_archive': ('历届国常会公报', 'https://www.gov.cn/', '第十二至十四届会议参考目录发现链接，逐篇核对中国政府网公报或政府部门转载，目录可能缺项'),
    'csrc': ('证监会要闻', CSRC, '最多170页，筛选市场制度、政策和稳市工具等发布'),
    'pboc': ('中国人民银行沟通交流', PBOC + 'index.html', '最多414页，筛选货币政策委员会、降准降息、稳定报告、稳市工具和房贷政策等发布'),
    'nbs': ('国家统计局最新发布', NBS, '网站当前存档范围，筛选CPI、PPI、采购经理指数和国民经济运行发布'),
    'fomc': ('美联储FOMC声明', FED + 'fomccalendars.htm', '2021年至今的官方日历和2015—2020年历年官方存档；跟随实际声明链接'),
    'plenum': ('人民网中央全会资料中心', PARTY, '2015年以来中央委员会全会公报，优先保存已核实的新华社原稿，否则使用人民日报系转载日期'),
    'politburo': ('共产党员网中央政治局会议', POLITBURO, '专题列出的经济、规划和改革议题，使用已核实的新华社原稿或专题转载稿'),
    'tariff': ('财政部关税政策发布', TREASURY, '前50页，筛选主要贸易伙伴关税与关税调整方案'),
    'ustr': ('美国贸易代表办公室', USTR, '2026年发布索引可见的涉华贸易、关税与市场准入声明'),
}


@dataclass(frozen=True)
class Candidate:
    url: str
    title: str
    day: str = ''
    time: str = ''


def clean(text):
    return ' '.join(text.split())


def publication(value):
    if match := STAMP.search(value):
        year, month, day, clock = match.groups()
        return date(int(year), int(month), int(day)).isoformat(), clock.zfill(5)
    if match := DATE.search(value):
        return date(*(int(n) for n in match.groups())).isoformat(), ''
    return '', ''


def candidate(url, title, value=''):
    return Candidate(url, clean(title), *publication(value))


def canonical(base, url):
    url = urlsplit(urljoin(base, url.strip()))
    return urlunsplit((url.scheme, url.netloc, re.sub(r'/+', '/', url.path), url.query, ''))


def html(body):
    return BeautifulSoup(body, 'html.parser', from_encoding='utf-8')


def metadata(soup, name):
    node = soup.find('meta', attrs={'name': re.compile('^' + name + '$', re.I)})
    return node.get('content', '') if node else ''


def text_of(soup, selector):
    node = soup.select_one(selector)
    return clean(node.get_text(' ', strip=True)) if node else ''


def council_title(title):
    return COUNCIL.search(GOV_TITLE.sub('', title, count=1))


def classify(source, title):
    if source in ('government', 'council_archive'):
        if council_title(title):
            return '国务院', '国务院会议'
        if CENTRAL.search(GOV_TITLE.sub('', title, count=1)):
            if title.startswith('中共中央政治局'):
                return '中共中央政治局', '中央政策会议'
            return '中共中央', '中央政策会议'
        if TRADE.search(title):
            return '中国政府网', '贸易政策'
    if source == 'csrc' and REGULATOR.search(title):
        return '证监会', '资本市场政策'
    if source == 'pboc' and MONEY.search(title) and '答记者问' not in title:
        return '中国人民银行', '货币政策'
    if source == 'nbs' and STATS.search(title):
        return '国家统计局', '宏观数据'
    if source == 'fomc':
        return '美联储', '海外货币政策'
    if source == 'plenum':
        return '中共中央', '中央政策会议'
    if source == 'politburo' and CENTRAL.search(title):
        return '中共中央政治局', '中央政策会议'
    if source == 'tariff' and TARIFF.search(title):
        return '国务院关税税则委员会' if '关税税则委员会' in title else '财政部', '贸易政策'
    if source == 'ustr' and US_TRADE.search(title):
        return '美国贸易代表办公室', '贸易政策'
    return None


def gov_news(body, url):
    return [candidate(canonical(url, row['URL']), row['TITLE'], row['DOCRELPUBTIME'])
            for row in json.loads(body) if row.get('URL') and row.get('TITLE')], None


def council_archive(body, url):
    rows = []
    for anchor in html(body).select('ol.references a.external.text[href]'):
        link = canonical('https://www.gov.cn', anchor['href'])
        title = clean(anchor.get_text(' ', strip=True)).split('__')[0]
        if urlsplit(link).hostname != 'www.gov.cn' or not council_title(title):
            continue
        if link in GOV_MISSING_COPY:
            link, day = GOV_MISSING_COPY[link]
        else:
            match = URL_DATE.search(link)
            day = '-'.join(x for x in match.groups() if x) if match else ''
        rows.append(candidate(link, title, day))
    return rows, None


def csrc_news(body, url):
    data = json.loads(body)['data']
    return ([candidate(canonical(url, row['url']), row['title'], row['publishedTimeStr'])
             for row in data['results']], (data['total'] + len(data['results']) - 1)
            // max(1, len(data['results'])) if data['results'] else None)


def pboc_news(body, url):
    page = html(body)
    rows = [candidate(canonical(url, anchor['href']), anchor.get('title', anchor.get_text(strip=True)),
                      anchor.find_parent('td').get_text(' ', strip=True)[-10:])
            for anchor in page.select('a[istitle=true][href]')]
    nav = page.select_one('input[totalpage]')
    return rows, int(nav['totalpage']) if nav else None


def nbs_news(body, url):
    page = html(body)
    rows = [candidate(canonical(url, anchor['href']), anchor.get('title', anchor.get_text(strip=True)),
                      text_of(anchor.find_parent('li'), 'span'))
            for anchor in page.select('li a.pc_1600[href]')]
    total = re.search(rb'createPageHTML\((\d+), \d+, "index"', body)
    return rows, int(total[1]) if total else None


def fed_archive(body, url):
    rows = []
    # Archived pages may list revisions and minutes. Keep final policy statement URLs only.
    for anchor in html(body).select('a[href]'):
        link = canonical(url, anchor['href'])
        if match := FED_ARTICLE.search(link):
            day = date.fromisoformat(match[1]).isoformat()
            rows.append(candidate(link, 'FOMC货币政策声明', day))
    return rows, None


def plenum_archive(body, url):
    rows = []
    for anchor in html(body).select('a[href]'):
        title = clean(anchor.get_text(' ', strip=True))
        if not re.match(r'^中国共产党第[一二三四五六七八九十]+届中央委员会第[一二三四五六七八九十]+次全体会议公报$', title):
            continue
        link = canonical(url, anchor['href'])
        if title in PLENUM_ORIGINALS:
            link, day = PLENUM_ORIGINALS[title]
            rows.append(candidate(link, title, day))
        elif match := URL_DATE.search(link):
            rows.append(candidate(link, title, '-'.join(x for x in match.groups() if x)))
    return rows, None


def politburo_archive(body, url):
    rows = []
    for li in html(body).select('li'):
        anchor = li.select_one('p > a[href]')
        if not anchor or not DATE.search(text_of(li, 'span')):
            continue
        link = canonical(url, anchor['href'])
        if '.12371.cn' not in (urlsplit(link).hostname or ''):
            continue
        rows.append(candidate(link, '中共中央政治局召开会议 ' + anchor.get_text(' ', strip=True),
                              text_of(li, 'span')))
    return rows, None


def tariff_archive(body, url):
    page = html(body)
    rows = [candidate(canonical(url, anchor['href']), anchor.get('title', anchor.get_text(strip=True)),
                      text_of(anchor.find_parent('li'), 'span'))
            for anchor in page.select('ul.liBox a[href]')]
    total = re.search(rb'createPageHTML\((\d+), \d+, "index"', body)
    return rows, int(total[1]) if total else None


def ustr_archive(body, url):
    rows = [candidate(canonical(url, anchor['href']), anchor.get_text(' ', strip=True),
                      anchor.parent.get_text(' ', strip=True)[:10])
            for anchor in html(body).select('ul.listing li a[href]')]
    return rows, None


def read_listing(source, url, parser, refresh):
    try:
        body, _ = get(f'event-list-{source}', url, refresh=refresh)
        rows, total = parser(body, url)
        if not rows:
            raise ValueError('栏目解析返回空结果')
        return rows, total, ''
    except (RequestException, ValueError, KeyError, TypeError, IndexError, AttributeError, OSError) as error:
        return [], None, f'{url} {type(error).__name__}: {error}'


def scan(source, start, end, pool, refresh):
    if source == 'government':
        urls, parser, cap = [GOV_NEWS], gov_news, 1
    elif source == 'council_archive':
        urls, parser, cap = GOV_BACKFILL, council_archive, len(GOV_BACKFILL)
    elif source == 'csrc':
        cap = 170
        params = '?_isAgg=true&_isJson=true&_pageSize=20&_template=index&_rangeTimeGte=&_channelName=&page='
        urls, parser = [CSRC_API + params + str(n) for n in range(1, cap + 1)], csrc_news
    elif source == 'pboc':
        cap = 414
        urls = [PBOC + 'index.html', *(PBOC + f'11040-{n}.html' for n in range(2, cap + 1))]
        parser = pboc_news
    elif source == 'nbs':
        cap = 150
        urls = [NBS, *(NBS + f'index_{n}.html' for n in range(1, cap))]
        parser = nbs_news
    elif source == 'fomc':
        years = range(max(2015, int(start[:4])), min(2020, int(end[:4])) + 1)
        urls = [FED + 'fomccalendars.htm', *(FED + f'fomchistorical{year}.htm' for year in years)]
        parser, cap = fed_archive, len(urls)
    elif source == 'plenum':
        urls, parser, cap = [PARTY], plenum_archive, 1
    elif source == 'politburo':
        urls, parser, cap = [POLITBURO], politburo_archive, 1
    elif source == 'tariff':
        cap, parser = 50, tariff_archive
        urls = [TREASURY, *(TREASURY + f'index_{n}.htm' for n in range(1, cap))]
    else:
        urls, parser, cap = [USTR], ustr_archive, 1

    first = read_listing(source, urls[0], parser, refresh)
    results = [first]
    total = min(cap, first[1] or cap)
    # The three ongoing serial archives are sorted newest-first.
    if source not in ('csrc', 'pboc', 'nbs', 'tariff') or not first[0] or any(row.day >= start for row in first[0]):
        for index in range(1, total, 8):
            batch = list(pool.map(lambda url: read_listing(source, url, parser, refresh), urls[index:min(index + 8, total)]))
            results.extend(batch)
            if source in ('csrc', 'pboc', 'nbs', 'tariff') and all(
                    rows and all(row.day and row.day < start for row in rows) for rows, _, _ in batch):
                break
    listed = [row for page, _, _ in results for row in page]
    dated = [row.day for row in listed if row.day and row.day <= end]
    scanned = min(dated, default=''), max(dated, default='')
    if source == 'government':
        listed.append(Candidate(GOV_20261127, '李强主持召开国务院常务会议', '2026-11-27'))
    chosen = {row.url: row for row in listed
              if (not row.day or start <= row.day <= end) and classify(source, row.title)}
    return chosen, len(results), scanned, [message for _, _, message in results if message]


def fed_time(soup, fallback_day):
    match = re.search(r'(\d{1,2}:\d{2})\s*([ap])\.m\.', text_of(soup, 'p.releaseTime'), re.I)
    if match:
        clock = datetime.strptime(f'{match[1]} {match[2].upper()}M', '%I:%M %p').strftime('%H:%M')
        return fallback_day, clock
    return fallback_day, ''


def article_fields(source, row, soup):
    title = metadata(soup, 'ArticleTitle') or row.title
    summary = ''
    if source in ('government', 'council_archive'):
        title = text_of(soup, '.article h1, .article h2, .pages-title, #ti, h1') or row.title
        title = title.split('__')[0]
        summary = metadata(soup, 'description')
        value = next((v for v in (text_of(soup, '.pages-date, .pubtime, .article-time'),
                                  metadata(soup, 'firstpublishedtime'), metadata(soup, 'PubDate')) if DATE.search(v)), '')
        if row.url.startswith('https://www.mee.gov.cn/'):
            title = text_of(soup, 'h2.neiright_Title') or row.title
            value = text_of(soup, 'p.ydLyZzBox')
        if row.url == XINHUA_20261127:
            value = text_of(soup, '.info')
            title = '国务院常务会议研究深化资本市场投融资综合改革'
            summary = ('会议研究完善资本市场稳市机制，推动分红回购和中长期资金入市，讨论优化中央汇金类平准基金功能。'
                       '新华社原稿12:24:37发布，中国政府网转载标注12:25。发布时在午间休市，下午13:00恢复交易。')
        if not value:
            # Some earlier government pages use a different visual date container.
            value = text_of(soup, '.source, .time, .pub_time, .share-date, .editor')
    elif source == 'csrc':
        summary = '证监会要闻发布。'
        value = row.day + ' ' + row.time if row.time else metadata(soup, 'PubDate')
    elif source == 'pboc':
        summary = '中国人民银行官网公告。'
        value = text_of(soup, 'td.hui12[align=right]') or metadata(soup, 'PubDate')
    elif source == 'nbs':
        summary = '国家统计局发布本期统计数据。'
        value = metadata(soup, 'PubDate') or text_of(soup, '.detail-title-des p')
    elif source == 'fomc':
        paragraphs = soup.select('#article > .col-xs-12 p, #article > p')
        summary = '美联储公布联邦公开市场委员会货币政策声明。'
        for paragraph in paragraphs:
            line = clean(paragraph.get_text(' ', strip=True))
            decision = re.search(
                r'(maintain|lower|raise) the target range for the federal funds rate (?:at|to) ([^.]+? percent)',
                line, re.I)
            if decision:
                action = {'maintain': '维持', 'lower': '下调', 'raise': '上调'}[decision[1].lower()]
                summary += f'委员会决定{action}联邦基金利率目标区间至{decision[2].replace(" percent", "%")}。'
                break
        day, clock = fed_time(soup, row.day)
        return title, summary, day, clock
    elif source == 'plenum':
        value = next((v for selector in ('.info', 'p.sou', '.box01 h5', '.col-1-1 .origin', '.origin', '.time', '.date')
                      if DATE.search(v := text_of(soup, selector))), '')
        summary = '新华社受权发布中央委员会全体会议公报。'
        if not row.url.startswith('https://www.news.cn/'):
            summary += '时间和日期按所链接页面的转载记录。'
    elif source == 'politburo':
        title = text_of(soup, 'h1') or row.title
        if row.url == XINHUA_20240926:
            value = text_of(soup, '.info')
            summary = '新华社通稿公布政治局对经济工作的部署，包括降准降息、促进房地产市场止跌回稳和提振资本市场。时间按新华社原稿。'
        else:
            value = text_of(soup, '.time')
            summary = '共产党员网转载新华社稿。'
    elif source == 'tariff':
        value = metadata(soup, 'PubDate')
        summary = '财政部官网关税政策文件。'
    else:
        value = ''
        summary = '美国贸易代表办公室官网声明。'
    day, clock = publication(value)
    return title, clean(summary), day or row.day, clock


def collect_article(source, row):
    try:
        # The government page is also preserved for the original's 12:25 comparison.
        article = row
        if row.url == GOV_20261127:
            get('event-article-government', row.url)
            article = Candidate(XINHUA_20261127, row.title, row.day)
        elif source == 'politburo' and row.url == POLITBURO_REPRINT_20240926:
            article = Candidate(XINHUA_20240926, row.title, row.day)
        body, receipt = get(f'event-article-{source}', article.url)
        soup = html(body)
        if not soup.find('title'):
            raise ValueError('响应缺少文章标题')
        title, summary, day, clock = article_fields(source, article, soup)
        if not day:
            raise ValueError('文章缺少可核验的发布日期')
        if source in ('government', 'council_archive') and council_title(row.title) and '国务院' not in title:
            title = row.title
        issuer, category = classify(source, row.title)
        if not summary:
            summary = '发布机构原文见链接。'
        effective = ''
        if source == 'tariff':
            body_text = text_of(soup, '.TRS_Editor')
            if match := re.search(r'(?:自|从)\s*(\d{4}年\d{1,2}月\d{1,2}日)', body_text):
                effective, _ = publication(match[1])
                summary = f'{summary}文件载明自{effective}起施行。'
        markets = 'SSE|SZSE|BSE' if day >= '2021-11-15' else 'SSE|SZSE'
        return dict(date=day, time=clock, timezone=NEW_YORK if source in ('fomc', 'ustr') else SHANGHAI,
                    title=title, issuer=issuer, category=category, effective=effective, markets=markets,
                    summary=summary[:380], url=article.url, source=source, receipt=asdict(receipt)), ''
    except (RequestException, ValueError, KeyError, TypeError, OSError) as error:
        return None, f'{row.url} {type(error).__name__}: {error}'


def event_key(event):
    if event['category'] == '国务院会议' and '常务会' in event['title']:
        return '国务院常务会议', event['date']
    if event.get('source') == 'plenum':
        return '中央全会公报', event['title']
    if event['date'] == '2025-04-04' and event['issuer'] == '国务院关税税则委员会' and (
        '中国公布对美关税反制' == event['title'] or '对原产于美国的进口商品加征关税的公告' in event['title']
    ):
        return '国务院关税税则委员会', '对美加征关税', event['date']
    return event['issuer'], re.sub(r'[\s“”「」《》]', '', event['title']), event['date']


def manual_events():
    with (ROOT / 'data/events.csv').open(encoding='utf-8', newline='') as file:
        return list(csv.DictReader(file))


def load_events():
    manual = manual_events()
    for event in manual:
        # New verified entries link directly to archived official article bytes.
        # Older hand-entered rows keep their existing register snapshots.
        if marker := event.pop('article_marker', None):
            body, receipt = get('event-register', event['url'])
            if marker not in clean(html(body).get_text(' ', strip=True)):
                raise ValueError(f"登记事件原文未找到核验字段 {marker!r}: {event['url']}")
            event['receipt'] = asdict(receipt)
        if url := event.pop('supporting_url', None):
            get('event-register-support', url)
        if not event.get('confirmed_phase'):
            event.pop('confirmed_phase', None)
    official = json.loads(OUTPUT.read_text(encoding='utf-8')) if OUTPUT.exists() else []
    return [*manual, *official]


def write_json(path, obj):
    atomic_bytes(path, (json.dumps(obj, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))


def collect(start, end, refresh, workers):
    history = json.loads(OUTPUT.read_text(encoding='utf-8')) if OUTPUT.exists() else []
    manual = manual_events()
    manual_urls, manual_keys = {e['url'] for e in manual}, {event_key(e) for e in manual}
    selected = {event_key(event): event for event in history
                if event['url'] not in manual_urls and event_key(event) not in manual_keys}
    prior_urls = {event['url']: key for key, event in selected.items()}
    coverage = []
    seen_urls = set(manual_urls)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for source, (label, url, rule) in SOURCES.items():
            chosen, pages, scanned, errors = scan(source, start, end, pool, refresh)
            article_rows = [row for url, row in chosen.items() if url not in seen_urls]
            seen_urls.update(chosen)
            results = pool.map(lambda row: collect_article(source, row), article_rows)
            for event, error in results:
                if error:
                    errors.append(error)
                elif start <= event['date'] <= end:
                    key = event_key(event)
                    previous = selected.get(key)
                    if event['url'] not in manual_urls and key not in manual_keys and (
                        previous is None or not previous['time'] or previous['source'] == source
                        or event['url'] == XINHUA_20261127
                    ):
                        if (prior_key := prior_urls.get(event['url'])) != key:
                            selected.pop(prior_key, None)
                        selected[key] = event
                        prior_urls[event['url']] = key
            coverage.append(dict(key=source, label=label, url=url, filter=rule,
                                 pages=pages, scanned_first=scanned[0], scanned_last=scanned[1],
                                 discovered=len(chosen), failures=len(errors),
                                 note='；'.join(errors[:3])))
            print(f'{label}: {pages} 索引页，{len(chosen)} 匹配链接，{len(errors)} 读取异常', flush=True)

    events = sorted(selected.values(), key=lambda row: (row['date'], row['time'], row['issuer'], row['title']))
    rows = [event for event in events if event['date'] <= end]
    counts, timed = Counter(event['source'] for event in rows), Counter(
        event['source'] for event in rows if event['time'])
    for status in coverage:
        key = status['key']
        days = [event['date'] for event in rows if event['source'] == key]
        status.update(captured=counts[key], timed=timed[key], first=min(days, default=''), last=max(days, default=''))
        if key == 'council_archive':
            status.update(scanned_first='', scanned_last='',
                          note='参考目录部分链接只有年月，历史范围以逐篇核验的发布日期为准。' + status['note'])
    write_json(OUTPUT, events)
    write_json(COVERAGE, {'from': start, 'through': end, 'sources': coverage})
    print(f'截至 {end} 的去重存档共 {len(rows)} 条', flush=True)


def apply_to_db(end):
    from .pipeline import connect_db, save_events

    with connect_db(ROOT / 'data/market.sqlite') as db:
        mainland = {row[0] for row in db.execute(
            "SELECT day FROM calendar_day WHERE calendar_code='SSE' AND session IN ('full','half') AND day<=?",
            (end,))}
        if not mainland:
            raise ValueError('market.sqlite 缺少交易日历')
        save_events(db, mainland, end=end)


def main():
    parser = ArgumentParser(description='采集官方政策和宏观事件并留存发布证据')
    parser.add_argument('--start', default=START)
    parser.add_argument('--end', default=datetime.now(ZoneInfo(SHANGHAI)).date().isoformat())
    parser.add_argument('--workers', type=int, default=8)
    parser.add_argument('--refresh', action='store_true', help='重新读取列表，复用已存档的文章')
    parser.add_argument('--apply', action='store_true', help='只将现有事件快照写入 market.sqlite')
    args = parser.parse_args()
    if date.fromisoformat(args.start) > date.fromisoformat(args.end) or args.workers < 1:
        parser.error('日期范围或并发数无效')
    if args.apply:
        apply_to_db(args.end)
    else:
        collect(args.start, args.end, args.refresh, args.workers)


if __name__ == '__main__':
    main()

"""Economic diplomacy, trade investigations and hearing dates in official prose."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta
from calendar import month_name
from hashlib import sha256
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from .calendar_policy import policy_row
from .sources import get

USTR_INDEX='https://www.ustr.gov/about/policy-offices/press-office/press-releases/'
TREASURY='https://home.treasury.gov/news/press-releases/'
CHINA=re.compile(r"\bChina\b|Chinese|Hong Kong|Beijing|People.s Republic",re.I)
TRADE=re.compile(r'China|Chinese|tariff|Section 301|structural excess capacity|reciproc|'
                r'critical minerals|forced labor|foreign trade barriers',re.I)
DATE=re.compile(r'\b(?:January|February|March|April|May|June|July|August|September|October|November|December)'
                r'\s+\d{1,2},\s+20\d{2}')


def article_rows(record):
    label,category,title,href,day,body_css,refresh=record
    body,_=get('calendar-intl-article',href,refresh=refresh)
    soup=BeautifulSoup(body,'html.parser',from_encoding='utf-8')
    content=soup.select_one(body_css)
    if not day:
        date_stamp=next((p.get_text(strip=True) for p in soup.select('p') if DATE.fullmatch(p.get_text(strip=True))),None)
        if not date_stamp:
            raise ValueError('历史原文缺少发布日期 '+href)
        day=datetime.strptime(date_stamp,'%B %d, %Y').date().isoformat()
    if content is None:
        raise ValueError('原文结构未识别 '+href)
    paragraphs=[' '.join(x.get_text(' ',strip=True).split()) for x in content.select('p,li')]
    if not paragraphs:
        paragraphs=[' '.join(content.stripped_strings)]
    joined=' '.join(paragraphs)
    if not CHINA.search(title+' '+joined) and category=='贸易与关税':
        return []
    facts=[p for p in paragraphs if len(p)>60 and
           re.search(r'China|Chinese|agree|tariff|commitment|determination|export|hearing|Treasury|discuss',p,re.I)]
    # Keep entire sentences of the agency's findings, selecting China-specific text first.
    targeted=[p for p in facts if re.match(r"China:",p,re.I)]
    facts=list(dict.fromkeys(targeted[:1]+facts[:2]))
    key='intl-'+sha256(href.rstrip('/').encode()).hexdigest()[:18]
    impact=('适用商品、税率或豁免安排的调整可能改变出口商的对美报价和第三国生产成本。'
            if category=='贸易与关税' else '跨境金融机构需跟踪会后确认的监管合作、支付和投资安排。')
    following='跟踪当事机构的后续决定、联合声明或实施细则。'
    def stage(kind,start,detail):
        return policy_row(key,label,'美国',category,title,start,day,href,kind,detail,impact,following)
    rows=[stage('公告',day,facts)]
    for sentence in re.split(r'(?<=[.!?])\s+',joined):
        matches=list(DATE.finditer(sentence))
        if len(matches)!=1:
            continue
        before=sentence[:matches[0].start()]
        if re.search(r'(?:hold|convene|schedule).*?hearings?[^.]{0,130}(?:on|beginning)\s*$',before,re.I):
            kind='公开听证开始'
        elif re.search(r'(?:comments?|requests? to appear)[^.]{0,130}(?:by|due|until|on)\s*$',before,re.I):
            kind='书面意见截止' if 'comment' in before.lower() else '申请作证截止'
        else:
            continue
        start=datetime.strptime(matches[0].group(),'%B %d, %Y').date().isoformat()
        if start>=day and not any(r['kind']==kind and r['day']==start for r in rows):
            node=stage(kind,start,[sentence]+facts[:1])
            node['id']+=':'+start
            rows.append(node)
    return rows


def ustr_year(year,as_of,refresh):
    archive=('https://www.ustr.gov/about/policy-offices/press-office/ustr-archives/2007-2024-press-releases'
             if year<=2024 else 'https://www.ustr.gov/about-us/policy-offices/press-office/press-releases')
    directory=BeautifulSoup(get('calendar-intl',archive,refresh=refresh and year==as_of.year)[0],'html.parser')
    year_link=next((a for a in directory.select('a[href]') if a.get_text(strip=True)==str(year)),None)
    if year_link is None:
        raise ValueError('官方导航尚未列出该年度')
    url=urljoin(archive,year_link['href'])
    body,_=get('calendar-intl-index',url,refresh=refresh)
    page=BeautifulSoup(body,'html.parser',from_encoding='utf-8')
    listing=page.select('ul.listing li')
    articles={}
    for li in listing:
        anchor=li.select_one('a[href]')
        stamp=re.search(r'\b20\d\d-\d\d-\d\d\b',li.get_text(' ',strip=True))
        if not stamp or not anchor or stamp[0][:4]!=str(year):
            continue
        title=anchor.get_text(' ',strip=True)
        if stamp[0]<=as_of.isoformat() and TRADE.search(title):
            href=urljoin(url,anchor['href'])
            articles[href]=('美国贸易代表办公室','贸易与关税',title,href,stamp[0],'.field--name-body',refresh)
    if not articles:
        month_urls={urljoin(url,a['href']) for a in page.select('a[href]') if a.get_text(strip=True) in month_name[1:] and str(year) in a['href']}
        if not month_urls:
            raise ValueError('年度发布索引结构未识别')
        for month_url in sorted(month_urls):
            monthly=BeautifulSoup(get('calendar-intl-index',month_url,refresh=refresh)[0],'html.parser')
            printed_dates={}
            for item in monthly.select('li'):
                stamp=re.match(r'(\d{1,2}/\d{1,2}/20\d{2})',item.get_text(' ',strip=True))
                a=item.select_one('a[href]')
                if stamp and a:
                    printed_dates[a.get_text(' ',strip=True)]=datetime.strptime(stamp[1],'%m/%d/%Y').date().isoformat()
            for a in monthly.select('a[href]'):
                href=urljoin(month_url,a['href'])
                title=a.get_text(' ',strip=True)
                if 'ustr.max.gov/' in href:
                    continue
                if '/'.join(month_url.rstrip('/').split('/')[-2:])+'/' in href and TRADE.search(title):
                    articles[href]=('美国贸易代表办公室','贸易与关税',title,href,printed_dates.get(title,''),'.field--name-body',refresh)
    return list(articles.values())



def treasury_articles(as_of,refresh,backfill):
    from .calendar_fx import BASE, GROUP_TITLE, REPORT_TITLE, index_news
    start='2015-01-01' if backfill else (as_of-timedelta(days=90)).isoformat()
    articles=[]
    for item in index_news(as_of,refresh):
        title=item['title']
        if item['date']<start or GROUP_TITLE.search(title) or REPORT_TITLE.search(title):
            continue
        subject=CHINA.search(title) or re.search(r'outbound investment',title,re.I)
        action=re.search(r'agree|invest|sanction|bilateral|dialogue|joint statement|readout|'
                         r'financial stability|debt|memorandum|capital market|exchange rate',title,re.I)
        if subject and action:
            articles.append(('美国财政部','金融外交',title,urljoin(BASE,item['url']),item['date'],
                             '.field--name-field-news-body',refresh and item['date']>=(as_of-timedelta(days=7)).isoformat()))
    return articles


def international_batches(as_of,refresh,backfill):
    years=range(2015 if backfill else as_of.year,as_of.year+1)
    jobs=[('USTR 新闻档案 '+str(y),lambda y=y:ustr_year(y,as_of,refresh and y==as_of.year)) for y in years]
    jobs.append(('美国财政部金融外交动态',lambda:treasury_articles(as_of,refresh,backfill)))
    def collect(job):
        label,list_articles=job
        rows=[]
        errors=[]
        try:
            articles=list_articles()
            for article in articles:
                try:
                    rows.extend(article_rows(article))
                except (ValueError,OSError) as err:
                    errors.append(str(err))
        except (ValueError,OSError) as err:
            errors.append(str(err))
        return label,rows,' | '.join(errors[:2])[:320]
    with ThreadPoolExecutor(max_workers=8) as pool:
        yield from pool.map(collect,jobs)

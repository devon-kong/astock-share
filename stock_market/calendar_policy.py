"""Official policy collections for the event calendar. Preserve evidence and procedural stages."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from hashlib import sha256
import json
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from .sources import get

FR = 'https://www.federalregister.gov/api/v1/documents.json'
US = [
    ('美国贸易代表办公室', 'trade-representative-office-of-united-states', 'China', '贸易与关税',
     '对美出口企业应核对涉案商品、排除条款和征税期限；适用范围变化会改变进口成本。'),
    ('美国商务部 BIS', 'industry-and-security-bureau', 'China', '出口管制',
     '使用受管制美国物项的企业需核对目的地、最终用户和许可证要求，判断供应与交付条件。'),
    ('美国财政部 OFAC', 'foreign-assets-control-office', 'China', '金融制裁',
     '银行和涉及美元结算的交易方需核对指定主体、受限交易和一般许可。'),
    ('美国财政部投资安全', 'treasury-department', '"outbound investment"', '跨境投资',
     '涉美投资人应对照受限技术、交易类型和申报义务，评估融资可行性。'),
    ('美国外国投资审查', 'treasury-department', '"Committee on Foreign Investment"', '跨境投资',
     '在美并购与投资项目需核对申报范围、审查程序和交割条件。'),
    ('美国总统文件', 'executive-office-of-the-president', 'China', '行政令与经贸',
     '涉及中美市场的企业需核对行政令适用主体、执行部门和实施期限。'),
]
FIELDS = ['document_number','title','type','abstract','publication_date','html_url',
          'effective_on','comments_close_on','dates']
US_FILTER = re.compile(r'tariff|export|sanction|entity list|investments?|301 investigation|duties|'
                       r'foreign assets|license|blocked person|supply chain|trade agreement', re.I)
CHINA = re.compile(r'\bChina\b|Chinese|Hong Kong|People.s Republic|countries of concern', re.I)


def policy_row(key, label, country, topic, title, day, known, url, kind, facts, impact, following):
    return dict(id=key+':'+kind, group=key, title=title, day=day, localDate=day,
                time='',localTime='',timezone='America/New_York' if country=='美国' else 'Asia/Shanghai',
                country=country, topic=topic, industries=[], issuer=label, source=label, kind=kind,
                status='已发布' if kind=='公告' else '文件载明', facts=facts, impact=impact,
                next=following,url=url,known=known,reaction='',precision='local-date' if country=='美国' else 'date',
                quality='已提取' if facts else '待补充')


def register_entries(spec, start, end, refresh):
    label, agency, term, topic, impact = spec
    params = {'conditions[publication_date][gte]':start,'conditions[publication_date][lte]':end,
              'conditions[term]':term,'conditions[agencies][]':agency,'fields[]':FIELDS,
              'order':'oldest','per_page':250}
    page = 1
    while True:
        body, _ = get('calendar-us-register', FR, params={**params,'page':page}, refresh=refresh)
        data = json.loads(body)
        if data.get('count') == 0:
            break
        for item in data['results']:
            title = item['title']
            abstract = ' '.join((item.get('abstract') or '').split())
            evidence = title + ' ' + abstract
            if not US_FILTER.search(evidence):
                continue
            if term=='China' and not CHINA.search(evidence):
                continue
            if agency=='treasury-department' and not re.search(
                    r'outbound investment|foreign investment in the united states|countries of concern', evidence,re.I):
                continue
            if agency=='executive-office-of-the-president' and item['type']!='Presidential Document':
                continue
            phases = {'Proposed Rule':'拟议规则','Rule':'正式规则','Notice':'公告通知',
                      'Presidential Document':'总统文件'}
            facts = [abstract] if abstract else []
            dates = ' '.join((item.get('dates') or '').split())
            if dates:
                facts.append(dates)
            issued = item['publication_date']
            for kind, day in [('公告',issued),('征求意见截止',item.get('comments_close_on')),
                              ('文件规定生效',item.get('effective_on'))]:
                if not day:
                    continue
                row = policy_row('fr-'+item['document_number'], label, '美国', topic,
                                 title,day,issued,item['html_url'],kind,facts,impact,
                                 '跟踪同一案号的修订、适用范围及后续正式文件。')
                row['facts'] = [phases.get(item['type'],item['type'])+'。'+s if i==0 else s
                                for i,s in enumerate(facts)]
                if re.search(r'semiconductor|advanced computing|microelectronics',evidence,re.I):
                    row['industries']=['半导体']
                yield row
        if page>=data['total_pages']:
            break
        page+=1


CN_SOURCES = {
    '国务院政策库':'https://www.gov.cn/zhengce/zuixin/ZUIXINZHENGCE.json',
    '财政部政策发布':'https://www.mof.gov.cn/zhengwuxinxi/zhengcefabu/',
    '国家外汇管理局':'https://www.safe.gov.cn/safe/whxw/index.html',
    '国家发展改革委':'https://www.ndrc.gov.cn/xxgk/zcfb/tz/',
    '上交所市场公告':'https://www.sse.com.cn/aboutus/mediacenter/hotandd/',
}
THEMES = [
    ('跨境资金',r'跨境投融资|跨境资金|外汇管理|跨境融资|对外投资管理','核对适用的境内外投资主体、资金划转条件和申报程序。'),
    ('贸易与关税',r'关税|出口管制|出口退税|两用物项|反倾销','进出口企业的产品准入、许可要求或税负可能随适用清单调整。'),
    ('财政政策',r'增值税|专项债|特别国债|地方政府债务|中央预算|化债|印花税','核对资金规模、支出用途和适用地区，跟踪地方项目资金及企业税负。'),
    ('金融与地产',r'住房贷款|房地产融资|资本充足率|逆周期资本|存款准备金','银行的资本或贷款条件可能影响信贷供给与融资成本。'),
    ('交易制度',r'融资保证金|证券交易费|降费措施|交易规则|互联互通|融资融券','核对适用投资者、交易成本和保证金安排，跟踪规则实施日。'),
]
ISO_CN = re.compile(r'(20\d\d)年(\d{1,2})月(\d{1,2})日')


def cn_items(source,url,as_of,refresh):
    body,_ = get('calendar-cn-index',url,refresh=refresh)
    if url.endswith('.json'):
        links=[(a['TITLE'],a['URL'],a['DOCRELPUBTIME'][:10]) for a in json.loads(body)]
    else:
        links=[]
        soup=BeautifulSoup(body,'html.parser',from_encoding='utf8')
        for a in soup.select('a[href]'):
            href=urljoin(url,a['href']).replace('http://','https://',1)
            stamp=re.search(r'(20\d{2})/?(\d{2})(\d{2})(?:[/_.])',href)
            if stamp:
                links.append((a.get('title') or a.get_text(strip=True),href,'-'.join(stamp.groups())))
    if not links:
        raise ValueError('官方目录未解析到带日期的条目')
    seen=set()
    for title,href,issued in links:
        if href in seen or issued>as_of.isoformat() or not title:
            continue
        seen.add(href)
        theme=next((item for item in THEMES if re.search(item[1],title)),None)
        if not theme or re.search('精神|会见|工作动态|总结|监管局[：:]|工作成效',title):
            continue
        article,_=get('calendar-cn-article',href,refresh=refresh)
        html=BeautifulSoup(article,'html.parser',from_encoding='utf8')
        for noise in html.select('script,style,header,footer,nav'):
            noise.decompose()
        content=html.select_one('#UCAP-CONTENT,.TRS_Editor,.detail_content,.article-content,.article-infor,.article-body') or html
        paragraphs=[' '.join(p.stripped_strings) for p in content.select('p')]
        clauses=[p for p in paragraphs if len(p)>=18 and re.search(r'实施|施行|比例|规定|额度|调整|发行|申报|支持|要求|降低|提高|资金|投资',p)]
        if source=='国家外汇管理局' and re.search('公布|市场形势',title):
            readings=[re.sub(r'(?<=[0-9年月])\s+(?=[0-9年月亿万])','',p) for p in paragraphs
                      if re.search(r'\d[,.\d ]*\s*(?:亿元|亿美|万亿|%)',p) and len(p)>20 and
                      not re.match(r'^\d+[.．]|^注[：:]|^附[：:]',p)]
            clauses=readings+clauses if readings else clauses
            theme=('外汇数据','', '结售汇、外汇储备或跨境收支数据可用于观察企业换汇需求和外部资金流动。')
        facts=list(dict.fromkeys(clauses))[:3]
        key='cn-'+sha256(href.encode()).hexdigest()[:16]
        stages=[('公告',issued)]
        for p in paragraphs:
            for m in re.finditer(r'自(20\d{2})年(\d{1,2})月(\d{1,2})日[起]?施行',p):
                stages.append(('文件规定生效',date(*map(int,m.groups())).isoformat()))
        for kind,day in dict.fromkeys(stages):
            yield policy_row(key,source,'中国',theme[0],title,day,issued,href,kind,facts,theme[2],
                             '查看实施细则及主管部门后续公告。')


def policy_batches(as_of,refresh,backfill):
    start='2015-01-01' if backfill else (as_of-timedelta(days=90)).isoformat()
    def collect(job):
        label, reader = job
        rows=[]
        try:
            rows.extend(reader())
            return label,rows,''
        except Exception as exc:
            return label,rows,str(exc)[:300]
    jobs=[(spec[0],lambda s=spec:register_entries(s,start,as_of.isoformat(),refresh)) for spec in US]
    jobs.extend((label,lambda s=label,u=url:cn_items(s,u,as_of,refresh)) for label,url in CN_SOURCES.items())
    with ThreadPoolExecutor(max_workers=6) as pool:
        yield from pool.map(collect,jobs)

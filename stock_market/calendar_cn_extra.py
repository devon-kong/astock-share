"""Domestic notices, official schedules and macro releases for the natural-day calendar."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from .calendar_policy import policy_row
from .event_sources import PBOC, pboc_news, publication
from .sources import get

MOFCOM = 'https://www.mofcom.gov.cn'
SZSE = 'https://www.szse.cn/lawrules/'
NFRA = 'https://www.nfra.gov.cn'
CFETS = 'https://www.chinamoney.com.cn'
INTERBANK_HOLIDAYS = {2026: (CFETS+'/chinese/rdgz/20251219/3254577.html','2025-12-19')}
CUSTOMS_PLANS = {2026: MOFCOM+'/zcfb/zgdwjjmywg/art/2026/art_f1be0183462142a28dbd9fd727220e3e.html'}
SCIO = 'http://english.scio.gov.cn/m/pressroom/node_7248351.htm'
NPC = 'http://v.npc.gov.cn/ywzhy/'
TRADE = '商务部公告（含海关总署联合公告）'
SHENZHEN = '深交所交易与融资融券规则'
FINANCE = '金融监管总局政策法规'
RATES = '全国银行间同业拆借中心 LPR'
CREDIT = '中国人民银行金融统计数据报告'
CUSTOMS = '海关总署统计公布时间表'
PRESS = '国务院新闻办公室发布会预告'
CONGRESS = '全国人大常委会会议安排'
BEIJING = '北交所交易管理公告'
CHINESE_DATE = r'(20\d{2})年(\d{1,2})月(\d{1,2})日'


def fetch(url, refresh, category='page'):
    return get('calendar-cn-extra-'+category,url,refresh=refresh)[0]


def soup(body):
    return BeautifulSoup(body,'html.parser',from_encoding='utf-8' if isinstance(body,bytes) else None)


def as_date(groups):
    return date(*map(int,groups)).isoformat()


def make(source, title, day, known, url, topic, kind, facts, impact, following, industries=(), clock='', key=''):
    identity=key or url
    key='extra-'+sha256((source+'|'+identity).encode()).hexdigest()[:20]
    row=policy_row(key,source,'中国',topic,title,day,known,url,kind,facts,impact,following)
    row.update(industries=list(industries),time=clock,localTime=clock,precision='minute' if clock else 'date')
    if kind=='数据公布':row['status']='已公布'
    return row


def clauses(paragraphs, pattern):
    result=[]
    for text in paragraphs:
        for sentence in re.split(r'(?<=[。！？])',text):
            sentence=sentence.strip()
            if 10<=len(sentence)<=320 and re.search(pattern,sentence) and sentence not in result:
                result.append(sentence)
    return result


def stages(source, title, known, url, topic, paragraphs, impact, following, industries, clock=''):
    facts=clauses(paragraphs,r'不得|应当|许可|清单|保证金|比例|生效|施行|实施|贴息|适用于|限额|税率|延长|延期|届满|基准指数')
    # Prefer a concrete requirement over the standard legal preamble.
    facts=[f for f in facts if not re.match('^(为[了使]?|根据).{0,120}(依据|经批准|根据|规定)',f)] or facts
    yield make(source,title,known,known,url,topic,'公告',facts[:3],impact,following,industries,clock)
    for text in paragraphs:
        m=re.search(r'(?:本公告|本规定|本办法|本规则|本通知|上述调整|相关安排)(?:自|于)'+CHINESE_DATE+
                    r'(?:起)?(?:正式)?(?:生效|施行|实施|执行)',text)
        if m:
            day=as_date(m.groups())
            yield make(source,title,day,known,url,topic,'文件规定生效',[m.group(0)]+facts[:2],
                       impact,following,industries)
            break


def trade(as_of, refresh):
    url=MOFCOM+f'/zcfb/blgg/gg/{as_of.year}/index.html'
    listing=soup(fetch(url,refresh))
    for a in listing.select('a.ediAssetsTextCon[href]'):
        title=a.get('title') or a.get_text(strip=True)
        if not re.search(r'出口管制|两用物项|反制|反倾销|不可靠实体|禁止出口|限制出口|反补贴',title):
            continue
        d=re.search(r'\d{4}-\d{2}-\d{2}',a.parent.get_text(' ',strip=True))
        if not d or d[0]>as_of.isoformat(): continue
        url=urljoin(MOFCOM,a['href'])
        page=soup(fetch(url,refresh,'article'))
        paragraphs=[p.get_text(strip=True) for p in page.select('.art-con p')]
        if not paragraphs: raise ValueError('商务部正文结构未识别：'+url)
        visible=page.find(string=re.compile(d[0]+r'\s+\d\d:\d\d'))
        clock=publication(str(visible))[1] if visible else ''
        topic='出口管制' if re.search('管制|两用|禁止出口|限制出口',title) else '贸易与反制'
        industries=[label for label,p in [('机器人','机器人'),('半导体','半导体|二氯二氢硅'),('化工','树脂|化学|聚苯|聚甲醛'),
                                           ('关键矿产','稀土|战略矿产|石墨'),('装备制造','挖泥船|盾构机')] if re.search(p,title)]
        yield from stages(TRADE,title,d[0],url,topic,paragraphs,'核对商品范围与目的地，许可证或进口税负变化可能影响交付成本和订单。' if topic=='出口管制' else
                          '核对涉案原产地、产品与适用企业，措施变化可能改变进口成本或市场准入。',
                          '跟踪生效日期、申请或申报条件及后续豁免公告。',industries,clock)


def szse(as_of,refresh):
    page=soup(fetch(SZSE,refresh))
    seen=set()
    for script in page.select('script'):
        code=script.get_text()
        link=re.search(r"var curHref\s*=\s*'([^']+)'",code)
        name=re.search(r"^\s*var curTitle\s*=\s*'([^']+)'",code,re.M)
        if not link or not name: continue
        target=link[1]
        if '/rule/trade/' not in target: continue
        day=re.search(r't(\d{4})(\d{2})(\d{2})_(\d+)\.html',target)
        if not day or day[4] in seen: continue
        issued=as_date(day.groups()[:3])
        if issued>as_of.isoformat(): continue
        seen.add(day[4])
        url=urljoin(SZSE,target)
        page=soup(fetch(url,refresh,'article'))
        ps=[p.get_text(strip=True) for p in page.select('#desContent p')]
        yield from stages(SHENZHEN,name[1],issued,url,'交易制度',ps,'适用证券及交易机制的调整可能改变成交方式、保证金或经纪业务流程。',
                          '核对所附业务规则、实施日期和技术准备通知。',['证券'])


def nfra(as_of,refresh):
    base=NFRA+'/cn/static/data/DocInfo/'
    docs=json.loads(fetch(base+'SelectDocByItemIdAndChild/data_itemId=928,pageIndex=1,pageSize=18.json',refresh,'regulations'))
    for summary in docs['data']['rows']:
        title=re.sub(r'\s+','',summary['docSubtitle'])
        if not re.search('保险|信托|银行|贷款|贴息',title) or re.search('宣传教育|警保合作',title):continue
        known,clock=publication(summary['publishDate'])
        if not known or known>as_of.isoformat():continue
        ident=summary['docId']
        doc=json.loads(fetch(base+f'SelectByDocId/data_docId={ident}.json',refresh,'article'))['data']
        ps=[p.get_text(strip=True) for p in soup(doc['docClob']).select('p')]
        url=NFRA+f'/cn/view/pages/ItemDetail.html?docId={ident}&generaltype=0&itemId=928'
        sectors=[s for s,pattern in [('银行','银行|贷款|贴息'),('保险','保险'),('房地产','地产|住房'),('信托','信托')] if re.search(pattern,title)]
        yield from stages(FINANCE,title,known,url,'金融监管',ps,'适用机构需评估产品经营、风险管理或融资条件的变化。',
                          '核对适用机构、过渡期及监管配套解释。',sectors,clock)


def credit(as_of,refresh):
    for url in [PBOC+'index.html',PBOC+'11040-2.html',PBOC+'11040-3.html']:
        items,_=pboc_news(fetch(url,refresh),url)
        for item in items:
            if not re.search('金融统计数据报告|社会融资规模(?:增量|存量)统计数据报告',item.title) or not item.day or item.day>as_of.isoformat():continue
            page=soup(fetch(item.url,refresh,'article'))
            ps=[x.get_text(strip=True) for x in page.select('#zoom p')]
            facts=clauses(ps,r'初步统计.{0,70}社会融资规模(?:存量|增量)')
            if not facts: continue
            date_node=page.select_one('td.hui12[align=right]')
            published,clock=publication(date_node.get_text(' ',strip=True)) if date_node else ('','')
            yield make(CREDIT,item.title,item.day,item.day,item.url,'信贷与社融','数据公布',facts[:2],
                       '社融存量和增量反映融资规模及企业与政府部门的资金需求。',
                       '对照人民币贷款、政府债券与企业债券的贡献。',['银行'],clock if published==item.day else '')


def lpr(as_of,refresh):
    url=CFETS+'/chinese/bklpr/'
    release=json.loads(fetch(CFETS+'/r/cms/www/chinamoney/data/currency/bk-lpr.json',refresh,'rates'))
    day,clock=publication(release['data']['showDateCN'])
    rates={r['termCode']:r['shibor'] for r in release['records']}
    if day and day<=as_of.isoformat():
        yield make(RATES,'贷款市场报价利率（LPR）公布',day,day,url,'贷款利率','数据公布',
                   [f"1 年期 LPR 为 {rates['1Y']}%，5 年期以上为 {rates['5Y']}%。"],
                   'LPR 是银行贷款定价的参考，可能影响浮息贷款重定价。','核对贷款合同的加点与重定价日。',
                   ['银行','房地产'],clock,day)
    rules=soup(fetch(url,refresh)).get_text('',strip=True)
    if not re.search('每月20日.{0,12}节假日顺延',rules) or '于当日9时公布' not in rules:raise ValueError('LPR 报价规则有变，需复核')
    last=as_of+timedelta(days=29)
    for year in range(as_of.year,last.year+1):
        nominal=[date(year,m,20) for m in range(1,13) if as_of-timedelta(days=10)<=date(year,m,20)<=last]
        if not nominal:continue
        if year not in INTERBANK_HOLIDAYS:
            raise ValueError(f'{year} 年银行间市场休市安排尚待核实，报价日待定')
        schedule,published=INTERBANK_HOLIDAYS[year]
        if published>as_of.isoformat():continue
        text=soup(fetch(schedule,refresh,'schedule'))
        closed=set()
        working_weekends=set()
        for p in text.select('p'):
            line=re.sub(r'\s+','',p.get_text(strip=True))
            if '休市' in line:
                for m,d,mm,dd in re.findall(r'(\d{1,2})月(\d{1,2})日至(\d{1,2})月(\d{1,2})日',line):
                    first=date(year,int(m),int(d))
                    end=date(year,int(mm),int(dd))
                    closed.update(first+timedelta(days=i) for i in range((end-first).days+1))
            if '正常交易' in line:
                working_weekends.update(date(year,int(m),int(d)) for m,d in re.findall(r'(\d{1,2})月(\d{1,2})日',line))
        if not closed or not working_weekends:raise ValueError('银行间市场休市安排未完整解析')
        for twentieth in nominal:
            release_day=twentieth
            while release_day in closed or (release_day.weekday()>=5 and release_day not in working_weekends):
                release_day+=timedelta(days=1)
            if not as_of<=release_day<=last or release_day.isoformat()==day:continue
            planned=make(RATES,f'{twentieth.month} 月贷款市场报价利率（LPR）',release_day.isoformat(),published,url,'贷款利率','按报价规则推算',
                         ['每月 20 日公布，节假日顺延，公布时刻为 9 时。',
                          f'日期按拆借中心《{year}年全国银行间拆借市场节假日休市安排的通知》推算。'],
                         '发布值可用于比较短期贷款与中长期按揭的参考利率。','届时核对拆借中心公布的实际数值。',
                         ['银行','房地产'],'09:00',release_day.isoformat())
            planned['status']='规则推算，待公布'
            yield planned


def customs(as_of,refresh):
    url=CUSTOMS_PLANS.get(as_of.year)
    if not url:raise ValueError(f'尚未核实 {as_of.year} 年海关统计数据公布时间表')
    page=soup(fetch(url,refresh))
    anchor=next(a for a in page.select('a[href]') if '统计数据公布时间表.doc' in a.get_text())
    meta=page.get_text('',strip=True)
    known=as_date(re.search(r'【发布日期】'+CHINESE_DATE,meta).groups())
    raw=fetch(urljoin(url,anchor['href']),refresh,'schedule').decode('utf-16-le',errors='ignore')
    if '时间\x07快讯\x07月刊\x07在线查询数据\x07年鉴' not in raw: raise ValueError('海关时间表列结构有变')
    months=re.findall(r'\x07(\d{1,2})月\x07([^\x07]*)\x07([^\x07]*)\x07([^\x07]*)\x07',raw)
    if len(months)!=12: raise ValueError('海关年度时间表未识别全部月份')
    for month,*cells in months:
        for label,cell in zip(('快讯','月刊','在线查询数据'),cells):
            if cell=='-':continue
            m=re.fullmatch(r'(\d{1,2})日\r星期([一二三四五六日])',cell)
            if not m: raise ValueError('海关公布日期未能核对')
            scheduled=date(as_of.year,int(month),int(m[1]))
            if '一二三四五六日'[scheduled.weekday()]!=m[2]:raise ValueError('海关日期与星期不一致')
            meaning={'快讯':'按海关月度初步汇总数据发布。','月刊':'按月度正式数据编报，可能修订初步值。','在线查询数据':'向社会开放查询月度正式统计数据。'}[label]
            row=make(CUSTOMS,'中国海关进出口统计'+label,scheduled.isoformat(),known,url,'进出口数据','年度日程',
                     [meaning,'年度时间表仅列日期。'],'出口与进口数据有助于观察外需、原材料需求与贸易差额。',
                     '核对当期人民币与美元口径、累计值和月度值。',['外贸','航运'],key=scheduled.isoformat()+label)
            row['status']='官方排期'
            yield row


def press(as_of,refresh):
    page=soup(fetch(SCIO,refresh))
    months={name:i for i,name in enumerate('Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(),1)}
    for box in page.select('.textBox'):
        link=box.select_one('.title a[href]')
        intro=box.select_one('.intro')
        posted=box.select_one('.date')
        if not all((link,intro,posted)):continue
        known=datetime.strptime(posted.get_text(strip=True),'%B %d, %Y').date()
        if known>as_of:continue
        title=' '.join(link.get_text(' ',strip=True).split())
        desc=intro.get_text(' ',strip=True)
        # The notices index also carries cultural and personal profiles.
        terms=[(pattern,t,i) for pattern,t,i in [
            ('economic performance|five-year plan','宏观经济',[]),('investment|trade|import|export','贸易与投资',['外贸']),
            ('recycl|natural resources','资源与环保',['资源循环']),('transport|shipping','交通运输',['交通运输']),
            ('energy|electric','能源',['能源']),('agricultur|food security','农业',['农业']),('financ','金融政策',['银行']),
            ('housing|urban development','住房政策',['房地产']),('medical|health','医疗卫生',['医疗'])] if re.search(pattern,desc,re.I)]
        if not terms: continue
        match=re.search(r'\bon ([A-Za-z]+)\.? (\d{1,2})\s*\((\d{1,2})(?::(\d\d))?\s*([ap])\.m\.?\)',title,re.I)
        if not match: raise ValueError('国新办可见预告的日期格式未识别：'+title)
        month=months[match[1][:3].title()]
        day=date(known.year+(month<known.month and known.month==12),month,int(match[2])).isoformat()
        clock=f"{int(match[3])%12+(12 if match[5].lower()=='p' else 0):02}:{match[4] or '00'}"
        _,topic,industries=terms[0]
        row=make(PRESS,'国新办'+('集体采访' if 'group interview' in title else '新闻发布会')+' · '+topic,
                 day,known.isoformat(),urljoin(SCIO,link['href']),topic,'活动预告',[desc],
                 '发布会可能补充该议题的统计口径、实施进度或政策说明。','对照发布会实录和答记者问中的具体措施。',
                 industries,clock)
        row['status']='官方预告'
        yield row


def congress(as_of,refresh):
    page=soup(fetch(NPC,refresh))
    for a in page.select('li a[href]'):
        title=a.get_text(' ',strip=True).removeprefix('[视频]').strip()
        if '决定' not in title or '常委会' not in title: continue
        title=title.partition('决定')[2].strip()
        event=re.search(r'(\d{1,2})月(\d{1,2})日?至(?:(\d{1,2})月)?(\d{1,2})日',title)
        url=a['href']
        # The date is corroborated by the dated article URL and its metadata.
        u=re.search(r'/(20\d{2})/(\d{2})/(\d{2})/',url)
        if not event or not u:continue
        known=as_date(u.groups())
        if known>as_of.isoformat():continue
        page=soup(fetch(url,refresh,'article'))
        article_date=re.search(r'var\s+publishDate\s*=\s*"(\d{4})(\d{2})(\d{2})',str(page))
        if article_date:known=as_date(article_date.groups())
        if known>as_of.isoformat():continue
        month,first,endmonth,last=event.groups()
        year=int(known[:4])+(int(month)==1 and known[5:7]=='12')
        start=date(year,int(month),int(first)).isoformat()
        end=date(year+(int(endmonth or month)<int(month)),int(endmonth or month),int(last)).isoformat()
        session=title[:event.start()].strip()
        row=make(CONGRESS,session,start,known,url,'立法会议','开会预告',[title,'预定会期 '+start+' 至 '+end+'。'],
                 '审议议程可能影响法律修订和政策生效的时间安排。','跟踪委员长会议建议议程、审议结果及法律公布日期。')
        row['status']='官方预告'
        yield row


def beijing(as_of,refresh):
    url='https://www.bse.cn/business/jygl_list.html'
    directory=soup(fetch(url,refresh))
    node_id=directory.select_one('#nodeId')['value']
    page=0
    while True:
        params={'page':page,'pageSize':50,'nodeIds[]':node_id,'keywords':'','startTime':'','endTime':'','callback':'calendar'}
        body,_=get('calendar-cn-extra-bse-search','https://www.bse.cn/info/listse.do',
                   params=params,referer=url,refresh=refresh)
        response=json.loads(body.decode().removeprefix('calendar(').rstrip(');'))[0]
        if not response.get('result'):raise ValueError('北交所交易规则查询未成功')
        data=response['data']
        for doc in data['content']:
            title=doc['title'].strip()
            issued,clock=publication(doc['publishDate'])
            if not issued or issued>as_of.isoformat():continue
            link=urljoin(url,doc['htmlUrl'])
            if not re.search(r'/jygl_list/\d+\.html$',link):continue
            article=soup(doc.get('text') or '')
            paragraphs=[p.get_text(strip=True) for p in article.select('p')]
            impact='交易机制或融资融券安排调整可能影响委托、资金占用与成交。'
            following='核对条文另行实施的日期及配套通知。'
            events=list(stages(BEIJING,title,issued,link,'交易制度',paragraphs,impact,following,['证券'],clock))
            yield from events
            if len(events)==1 and as_of.year-int(issued[:4])<=1:
                detail=soup(fetch(link,refresh,'article')).get_text(' ',strip=True)
                effective=re.search(r'【实施日期】\s*(\d{4}-\d{2}-\d{2})',detail)
                if effective and effective[1]!=issued:
                    yield make(BEIJING,title,effective[1],issued,link,'交易制度','文件规定生效',
                               ['公告列明实施日期为 '+effective[1]+'。']+events[0]['facts'][:2],impact,following,['证券'])
        page+=1
        if page>=data['totalPages']:break


def extra_batches(as_of,refresh):
    jobs=[(TRADE,trade),(FINANCE,nfra),(CONGRESS,congress),(PRESS,press),(SHENZHEN,szse),(BEIJING,beijing),
          (RATES,lpr),(CREDIT,credit),(CUSTOMS,customs)]
    def read(job):
        source,reader=job
        rows=[]
        try:
            rows.extend(reader(as_of,refresh))
            note='' if rows else '官方目录中未解析到截至所选日期的匹配记录；需核查覆盖范围。'
        except Exception as exc:
            note='采集未完成：'+str(exc)[:220]
        return source,rows,note
    with ThreadPoolExecutor(max_workers=6) as pool:
        yield from pool.map(read,jobs)

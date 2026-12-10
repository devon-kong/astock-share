"""Historical Chinese policy bulletins and selected original fiscal and exchange notices."""
from functools import lru_cache
from hashlib import sha256
import json
import requests
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import re
from urllib.parse import urljoin, urlsplit

from .calendar_cn_extra import MOFCOM, clauses, fetch, make, soup, stages
from .event_sources import publication
from .objects import glob_raw
from .sources import ROOT, archive, read_archive

TRADE_ARCHIVE='商务部历史公告和部令（出口管制、反制与涉美贸易救济）'
FINANCE_ARCHIVE='财政部历史财税与债务政策文件'
EXCHANGE_ARCHIVE='深交所历史市场制度文件'
LEGACY=MOFCOM+'/zcfb/blgg/art/2023/art_7f5834fb4aae494da415413edde929fc.html'
TARGET=re.compile(r'出口管制|两用物项|禁止出口|限制出口|不可靠实体|反制措施|阻断外国法律|'
                  r'涉外知识产权纠纷应对|(?:美国|美国产).{0,55}(?:反倾销|反补贴)|(?:反倾销|反补贴).{0,45}美国')
TAX='https://szs.mof.gov.cn/zhengcefabu/'
MOF='https://www.mof.gov.cn/zhengwuxinxi/caizhengxinwen/'
SZ='https://www.szse.cn/'

# Each effective date has a source-text check, including documents which state only month/day.
# Do not substitute the date a historical document was signed for its public release time.
FISCAL_FILES=[
    (MOF+'201512/t20151223_1626635.htm','地方政府债务','置换债券额度3.2万亿元|债务限额为','',[],None),
    (TAX+'201603/t20160324_1922515.htm','营改增','全面推开营业税改征增值税','2016-05-01',['房地产','建筑','金融'],None),
    (TAX+'201705/t20170502_2591609.htm','增值税','取消13%|税率为11%','2017-07-01',['农业','外贸'],None),
    (TAX+'201804/t20180404_2862283.htm','增值税','调整为16%|调整为10%|出口退税率调整为','2018-05-01',['制造业','外贸'],None),
    (TAX+'201903/t20190320_3200168.htm','增值税','税率调整为13%|税率调整为9%|调整为13%|调整为9%','2019-04-01',['制造业','外贸'],None),
    (TAX+'202203/t20220322_3796788.htm','增值税留抵退税','一次性退还小微企业|按月全额退还|申请退还增量','2022-04-01',['制造业'],None),
    (TAX+'202411/t20241113_3947450.htm','住房交易税费','面积为140平方米|购买家庭第二套住房','2024-12-01',['房地产'],None),
    (MOF+'202411/t20241109_3947230.htm','地方政府债务','安排6万亿元债务限额|2024—2026年每年安排|累计可置换',
     '',['银行','基建'],('2024-11-08','16:00','2024年11月8日下午16时','政策说明会')),
]
EXCHANGE_FILES=[
    (SZ+'aboutus/trends/news/t20151204_518656.html','指数熔断','缩短至15分钟|触发7%|2016年1月1日','2016-01-01',['证券'],None),
    (SZ+'aboutus/trends/news/t20160107_518676.html','指数熔断','暂停实施','2016-01-08',['证券'],None),
    (SZ+'aboutus/trends/news/t20161125_518835.html','深港通','12月5日正式启动|调入、调出|港股通股票名单','2016-12-05',['证券'],None),
    (SZ+'disclosure/notice/general/t20200612_578381.html','创业板注册制','首只|首次公开发行上市|上市后的前五个交易日','',['证券'],None),
    (SZ+'disclosure/notice/general/t20210331_585343.html','主板与中小板合并','4月6日正式实施|证券类别|交易代码','2021-04-06',['证券'],None),
    (SZ+'aboutus/trends/news/t20230410_599854.html','主板注册制','2023年4月10日|首批企业上市','',['证券'],None),
]
IMPACTS={
    '地方政府债务':'债务置换可改变地方偿债期限、利息支出及偿付压力。',
    '营改增':'从营业额征税转为增值税抵扣，建筑、地产和服务业项目的进项结构影响实际税负。',
    '增值税':'销项税率和进项抵扣调整会影响含税定价、转嫁空间和出口退税。',
    '增值税留抵退税':'退税后企业可提前收回留抵税款，影响制造业及小微企业经营现金流。',
    '住房交易税费':'契税优惠标准改变符合条件的购房家庭交易成本。',
    '指数熔断':'阈值触发后的交易暂停会改变日内流动性和实际可反应时段。',
    '深港通':'互联互通扩大符合条件证券的跨境投资渠道。',
    '创业板注册制':'创业板发行与交易制度调整，影响新股定价和投资者交易条件。',
    '主板与中小板合并':'两板合并改变板块分类及跨期市场统计口径。',
    '主板注册制':'首批注册制主板企业上市，发行定价和新股交易安排进入实施阶段。',
}


def compressed(text):
    return re.sub(r'\s+','',text).replace('％','%')


def selected_files(source,files,as_of,refresh):
    for url,topic,pattern,effective,sectors,override in files:
        page=soup(fetch(url,refresh,'historical-file'))
        meta=page.find('meta',attrs={'name':'PubDate'})
        timestamp=meta.get('content','') if meta else ''
        if not timestamp:
            visible=page.select_one('.time')
            timestamp=visible.get_text(strip=True) if visible else ''
        known,clock=publication(timestamp)
        if not known: raise ValueError('缺少可验证的公开日期：'+url)
        content=page.select_one('#desContent,.my_doccontent,.TRS_Editor')
        if not content:raise ValueError('正文结构未识别：'+url)
        ps=[compressed(x.get_text(strip=True)) for x in content.select('p') if x.get_text(strip=True)]
        if not ps:ps=[compressed(t) for t in content.stripped_strings]
        body=''.join(ps)
        title_meta=page.find('meta',attrs={'name':'ArticleTitle'})
        title=title_meta['content'] if title_meta else page.title.get_text(strip=True)
        title=title.strip().split('_财政部')[0]
        kind='公告'
        if override:
            known,clock,token,kind=override
            if token not in body:raise ValueError('会议信息未核对：'+url)
        if known>as_of.isoformat():continue
        facts=clauses(ps,pattern)[:3]
        if not facts:raise ValueError('未核对到具体条款：'+url)
        next_step='核对适用范围、实施时间及后续修订。'
        row=make(source,title,known,known,url,topic,kind,facts,IMPACTS[topic],next_step,sectors,clock)
        yield row
        if effective:
            d=date.fromisoformat(effective)
            marker=f'{d.month}月{d.day}日'
            if marker not in body:raise ValueError('文件载明的实施日期未核对：'+url)
            yield make(source,title,effective,known,url,topic,'文件规定生效',facts,IMPACTS[topic],next_step,sectors)


@lru_cache(maxsize=2)
def valid_legacy_bodies(category):
    # Earlier generic snapshots kept successful .raw files even after a later HTTP 200 interstitial replaced a .ref.
    result={}
    for f in glob_raw(ROOT, 'data/raw/calendar-cn-extra-'+category):
        body=read_archive(f)
        if len(body)<1500:continue
        page=soup(body)
        for tag in page.select('meta[name]'):
            if tag.get('name','').lower()=='url' and tag.get('content','').startswith('/zcfb/'):
                result[tag['content']]=f
        title=page.title.get_text(strip=True) if page.title else ''
        year=re.fullmatch(r'(20\d{2})年商务部(公告|部令)',title)
        if year and int(year[1])>=2024:
            path='gg' if year[2]=='公告' else 'bl'
            result[f'/zcfb/blgg/{path}/{year[1]}/index.html']=f
    return result


def verified_bulletin(url,refresh,category,fallbacks):
    # Verify before committing the pointer. Never save a redirect-only HTML shell as a policy or a directory.
    provider='calendar-cn-verified-'+category
    pointer=ROOT/'data/raw'/provider/(sha256(url.encode()).hexdigest()+'.ref')
    try:
        ref=read_archive(pointer)
    except FileNotFoundError:
        ref=None
    def saved():
        if ref is not None:return read_archive(json.loads(ref)['path'])
        path=valid_legacy_bodies(category).get(urlsplit(url).path)
        if path and urlsplit(url).hostname=='www.mofcom.gov.cn':return read_archive(path)
        return None
    def verify(body):
        page=soup(body)
        if category=='historical-index':
            return page if page.select_one('.art-con a[href],a.ediAssetsTextCon[href]') else None
        return page if page.select_one('.art-con,.TRS_Editor,#Zoom') else None
    old=saved()
    if old and not refresh and (page:=verify(old)) is not None:return page
    try:
        reply=requests.get(url,timeout=(6,13))
        reply.raise_for_status()
        page=verify(reply.content)
        if page is None:raise ValueError('官方响应缺少目录或正文')
        archive(provider,url,reply.content,pointer)
        return page
    except (requests.RequestException,ValueError):
        if old and (page:=verify(old)) is not None:
            if ref is None:archive(provider,url,old,pointer)
            fallbacks.add(url)
            return page
        raise


def archive_indexes(as_of,refresh,backfill,fallbacks):
    floor=2015 if backfill else as_of.year-1
    if floor<=2023:
        old=verified_bulletin(LEGACY,refresh,'historical-index',fallbacks)
        table=old.select_one('.art-con p')
        if not table:raise ValueError('商务部 2015–2023 档案索引结构改变')
        mode=''
        for a in table.select('a[href]'):
            prefix=str(a.previous_sibling)
            if '商务部公告' in prefix:mode='公告'
            if '商务部部令' in prefix:mode='部令'
            year=re.fullmatch(r'(\d{4})年',a.get_text(strip=True))
            if year and floor<=int(year[1])<=as_of.year and mode:
                yield int(year[1]),mode,a['href'].replace('http://www.mofcom.gov.cn','https://www.mofcom.gov.cn')
    for year in range(max(floor,2024),as_of.year+1):
        # Current-year announcements are handled by calendar_cn_extra.trade.
        for mode,path in [('部令','bl'),('公告','gg')]:
            if mode=='公告' and year==as_of.year:continue
            yield year,mode,f'{MOFCOM}/zcfb/blgg/{path}/{year}/index.html'


# Alternate original releases posted by the investigating bureau or in the ministry gazette.
# Match them to the annual index by the normalized official title; verify the body independently.
BUREAU_RELEASES=[
    'https://trb.mofcom.gov.cn/myjjdc/art/2024/art_7ead3588904d4cdbbb0d554f6c69489e.html',
    'https://trb.mofcom.gov.cn/myjjdc/art/2024/art_5d429723df4c4f26a5d77bbd306df8ad.html',
    'https://trb.mofcom.gov.cn/myjjdc/art/2024/art_1ecec5d52fe2462fbbba7ec81a1ed6c3.html',
    'https://trb.mofcom.gov.cn/myjjdc/art/2024/art_4f6317c3e9f646758546d2711a20cf5d.html',
    'https://trb.mofcom.gov.cn/myjjdc/art/2024/art_c0fb6e983ab24fcaa496e4563c5a23d8.html',
    'https://trb.mofcom.gov.cn/myjjdc/art/2024/art_21c1382b3e234093b08b2122f096155b.html',
    'https://trb.mofcom.gov.cn/myjjdc/art/2025/art_ede2313c0dc24fd493fd4709c194620c.html',
    'https://trb.mofcom.gov.cn/myjjdc/art/2025/art_194c0cf99be5462c94d9bfc5cfd45ce5.html',
    'https://trb.mofcom.gov.cn/myjjdc/art/2025/art_9fa4ea413043469c8794445b2a5ac31f.html',
    'https://trb.mofcom.gov.cn/myjjdc/art/2025/art_121370f060a94daa89800961810d0db8.html',
    'https://trb.mofcom.gov.cn/myjjdctbdzz/art/2025/art_e02d6221189d416ea275afcae8963c4c.html',
    'https://trb.mofcom.gov.cn/myjjdc/art/2025/art_dfc39104a79b44d4b1213edf51a44e10.html',
    'https://trb.mofcom.gov.cn/myjjdctbdzz/art/2025/art_79a27afa58ea4f2b9504670f205fd2b3.html',
    'https://aqygzj.mofcom.gov.cn/flzc/gzjgfxwj/art/2026/art_8c23705c60ee412586404b0c3cdf2836.html',
    MOFCOM+'/zfxxgk/fdzdgknr/ztfl/blgg/art/2025/art_bd3c9759f16a430bae44cc466d77df49.html',
    MOFCOM+'/zwgk/zcfb/art/2026/art_b42f60d3d2884af1b609474e96f7319a.html',
    MOFCOM+'/zwgk/zcfb/art/2025/art_e1ea9512b1f84dc6b1a17f703fa4cf56.html',
    MOFCOM+'/zcfb/zgdwjjmywg/art/2024/art_f4d088624b074201ae0bd516170d751a.html',
    MOFCOM+'/zcfb/zgdwjjmywg/art/2024/art_d9bc6e74f567411a9d15d8a347f51ac1.html',
    MOFCOM+'/zcfb/dwmygl/art/2025/art_898d1d0fac8a4534ae61ca2e1b2b108a.html',
    MOFCOM+'/zfxxgk/fdzdgknr/ztfl/blgg/art/2025/art_36550cecb082494ab40b8fcd80f76897.html',
    MOFCOM+'/zfxxgk/gkml/art/2025/art_84c839c7e98d4838b3ff7c5189a3ecd7.html',
]


def bulletin_paragraphs(block):
    for tag in block.select('script,style,table'):
        tag.decompose()
    for tag in block.select('br'):
        tag.replace_with('\n')
    for tag in block.select('p,div'):
        tag.append('\n')
    lines=[re.sub(r'\s+',' ',line).strip() for line in block.get_text().splitlines()]
    return [line for line in lines if len(line)>=10 and not re.match(r'^【\s*(?:发布|发文)|^附件[：:]|^不可靠实体清单工作机制$',line)]


def normalized_title(title):
    return re.sub(r'[^一-鿿A-Za-z0-9]','',title).lower()


def decode_web(body):
    try:return body.decode('utf-8')
    except UnicodeDecodeError:return body.decode('gb18030',errors='replace')


def control_copies(refresh):
    """Map public Commerce Ministry bulletin numbers to the specialist portal's republications."""
    site='https://exportcontrol.mofcom.gov.cn'
    endpoint=site+'/edi_ecms_web_front/front/column/getColumnList'
    titles={}
    page=1
    urls=[]
    while True:
        source_url=site+f'/articleList.shtml?columnID=15&num={page}'
        key=sha256(source_url.encode()).hexdigest()
        pointer=ROOT/'data/raw/calendar-cn-control-index'/f'{key}.ref'
        try:
            ref=None if refresh else read_archive(pointer)
        except FileNotFoundError:
            ref=None
        if ref is not None:
            body=read_archive(json.loads(ref)['path'])
        else:
            reply=requests.post(endpoint,data={'pageNumber':page,'columnID':15,'title':''},timeout=(6,13))
            reply.raise_for_status()
            body=reply.content
            if not json.loads(decode_web(body)).get('pageInfo',{}).get('rows'):raise ValueError('出口管制信息网目录无记录')
            archive('calendar-cn-control-index',source_url,body,pointer)
        info=json.loads(decode_web(body))['pageInfo']
        urls.extend(urljoin(site,r['url']) for r in info['rows'])
        if page>=info['maxPageNum']:break
        page+=1
    def source(item):
        try:
            raw=decode_web(fetch(item,refresh,'control-copy'))
            name=re.search(r"var title = '([^']+)'",raw)
            if not name:return None
            page=soup(raw)
            main=page.select_one('.bd script')
            if not main:return None
            paragraphs=bulletin_paragraphs(main.parent)
            number=re.search(r'(20\d{2})年第(\d+)号',normalized_title(name[1]))
            return (normalized_title(name[1]),number.groups() if number else None,item,paragraphs)
        except (ValueError,requests.RequestException):return None
    with ThreadPoolExecutor(max_workers=4) as pool:
        for result in pool.map(source,dict.fromkeys(urls)):
            if result:
                name,number,url,ps=result
                titles[name]=(url,ps)
                if number and '商务部' in name and '公告' in name:
                    titles[number]=(url,ps)
    def bureau(url):
        try:
            page=verified_bulletin(url,refresh,'historical-file',set())
            main=max(page.select('.art-con'),key=lambda e:len(e.get_text(strip=True)),default=None)
            name=normalized_title(page.title.get_text(strip=True)) if page.title else ''
            paragraphs=bulletin_paragraphs(main) if main else []
            number=re.search(r'(20\d{2})年第(\d+)号',name)
            if paragraphs and name:return name,number.groups() if number and '公告' in name else None,url,paragraphs
        except (requests.RequestException,ValueError):pass
        return None
    with ThreadPoolExecutor(max_workers=4) as pool:
        for result in pool.map(bureau,BUREAU_RELEASES):
            if result:
                name,number,url,ps=result
                titles[name]=(url,ps)
                if number:titles[number]=(url,ps)
    # These official legal database records preserve the operative text where the annual index serves a scan.
    legal_base='https://policy.mofcom.gov.cn/claw/clawContent.shtml?id='
    def legal(doc_id):
        url=legal_base+str(doc_id)
        try:
            page=soup(fetch(url,refresh,'historical-file'))
            heading=page.select_one('h2.tit_08')
            if not heading:return None
            name=normalized_title(heading.get_text(strip=True))
            ps=[p.get_text(strip=True) for p in page.select('.article p') if p.get_text(strip=True)]
            if doc_id==49425:ps=[t for t in ps if '许可证' in t or '实施' in t and '2015年' in t]
            number=re.search(r'(20\d{2})年第(\d+)号',name)
            if name and ps:return name,number.groups() if number and '公告' in name else None,url,ps
        except (requests.RequestException,ValueError):pass
        return None
    with ThreadPoolExecutor(max_workers=4) as pool:
        for result in pool.map(legal,(49425,102164,102165,102163,106003,100296,99896,104419)):
            if result:
                name,number,url,ps=result
                titles[name]=(url,ps)
                if number:titles[number]=(url,ps)
    return titles


def historical_notices(as_of,refresh,backfill,issues):
    candidates={}
    fallbacks=set()
    def one_index(item):
        year,mode,url=item
        try:
            page=verified_bulletin(url,refresh,'historical-index',fallbacks)
            rows=[]
            for a in page.select('.art-con a[href], a.ediAssetsTextCon[href]'):
                title=' '.join((a.get('title') or a.get_text(strip=True)).split())
                if not TARGET.search(title):continue
                link=urljoin(url,a['href']).replace('http://www.mofcom.gov.cn','https://www.mofcom.gov.cn')
                date_text=str(a.next_sibling or '')+' '+a.parent.get_text(' ',strip=True)[-24:]
                match=re.search(r'(20\d{2})[-.](\d{1,2})[-.](\d{1,2})',date_text)
                known=date(*map(int,match.groups())).isoformat() if match else ''
                if not known or known<=as_of.isoformat():rows.append((link,title,known))
            if not page.select('.art-con a[href],a.ediAssetsTextCon[href]'):raise ValueError('未识别公告栏')
            return rows,''
        except Exception as exc:return [],f'{year}年{mode}：{exc}'
    with ThreadPoolExecutor(max_workers=4) as pool:
        for rows,error in pool.map(one_index,archive_indexes(as_of,refresh,backfill,fallbacks)):
            if error:issues.append(error)
            for link,title,known in rows:candidates.setdefault(link,(title,known))

    try:
        copies=control_copies(refresh)
    except Exception as exc:
        copies={}
        issues.append(f'出口管制信息网备查目录：{exc}')

    verified_excerpts={
        ('2018','3'):('https://cacs.mofcom.gov.cn/cacscms/articleDetail/jkdc?articleId=152406&id=53d8a6e26120b17201613fee86470aaf',
                     ['商务部决定于 2018 年 1 月 28 日对美国和欧盟产的涉案单丁醚启动期终复审。']),
        ('2025','28'):(MOFCOM+'/zcfb/zgdwjjmywg/art/2025/art_67e2a41850ec428eb1b7be6ec2f2bded.html',
                      ['商务部、科技部部分调整 2023 年第 57 号公告所附技术目录，调整内容自公布日起实施。',
                       '文件要求将属于军民两用的技术纳入出口管制管理。']),
    }
    def one_article(item):
        link,(title,known)=item
        try:
            ps=[]
            evidence_link=link
            try:
                page=verified_bulletin(link,refresh,'historical-file',fallbacks)
                bodies=page.select('.art-con,.TRS_Editor,#Zoom')
                content=max(bodies,key=lambda el:len(el.get_text(strip=True)),default=None)
                if content:
                    ps=bulletin_paragraphs(content)
                if not known:
                    stamp=page.select_one('.art-sign, .art-attr, .art-source')
                    known=publication(stamp.get_text(' ',strip=True))[0] if stamp else ''
            except (requests.RequestException,ValueError):
                pass
            lookup=normalized_title(title)
            if not ps:
                number=re.search(r'(20\d{2})年第(\d+)号',lookup)
                fallback=copies.get(lookup)
                if not fallback and number and '公告' in lookup:
                    fallback=copies.get(number.groups())
                if not fallback and number:
                    fallback=verified_excerpts.get(number.groups())
                if fallback:evidence_link,ps=fallback
            if not known:raise ValueError('未取得公开日期')
            if known>as_of.isoformat():return [],''
            topic='贸易与反制' if re.search('反制|反倾销|反补贴|不可靠',title) else '出口管制'
            sectors=[s for s,pattern in [('半导体','半导体|镓|锗|芯片'),('关键矿产','稀土|关键矿产|石墨|钨|锑|镓|锗'),
                                          ('新能源','石墨|动力电池'),('钢铁','钢铁|硅钢|无缝钢|钢管'),('化工','树脂|橡胶|化学|酚|聚酰|乙醇'),
                                          ('农业','高粱|大豆|白羽肉鸡'),('船舶','海洋株式会社|造船')] if re.search(pattern,title)]
            impact='许可要求与管制清单调整可能影响相关产品的出口交付周期。' if topic=='出口管制' else '适用主体或原产地的限制变化可能影响市场准入、供应渠道和贸易成本。'
            following='核对物项、目的地或企业清单及后续延期、暂停、修订文件。'
            rows=list(stages(TRADE_ARCHIVE,title,known,link,topic,ps,impact,following,sectors))
            for row in rows:
                row['url']=evidence_link
                if not row['facts'] or all(len(t)<20 for t in row['facts']):
                    row['facts']=clauses(ps,r'决定|延长|终止|清单|出口|调查|倾销|补贴|税|暂行|期限|复审')[:2]
                    row['quality']='已提取' if row['facts'] else '待补充'
            if not ps:
                for row in rows:
                    row['quality']='待补充'
                    row['next']='年度官方目录已核实标题和发布日期。原文或扫描件尚待提取。'
                return rows,'正文待提取：'+link
            return rows,''
        except Exception as exc:return [],f'{link}：{exc}'
    with ThreadPoolExecutor(max_workers=5) as pool:
        for rows,error in pool.map(one_article,candidates.items()):
            if error:issues.append(error)
            yield from rows
    if fallbacks:issues.insert(0,f'本次实时复查受限，{len(fallbacks)} 份官网文件使用已验证的原始快照。')


def cn_archive_batches(as_of,refresh,backfill):
    issues=[]
    def selected(source,files,issues):
        for item in files:
            try:yield from selected_files(source,[item],as_of,refresh)
            except Exception as exc:issues.append(str(exc))
    errors_by_source={TRADE_ARCHIVE:issues,FINANCE_ARCHIVE:[],EXCHANGE_ARCHIVE:[]}
    jobs=[(TRADE_ARCHIVE,lambda:historical_notices(as_of,refresh,backfill,issues)),
          (FINANCE_ARCHIVE,lambda:selected(FINANCE_ARCHIVE,FISCAL_FILES,errors_by_source[FINANCE_ARCHIVE])),
          (EXCHANGE_ARCHIVE,lambda:selected(EXCHANGE_ARCHIVE,EXCHANGE_FILES,errors_by_source[EXCHANGE_ARCHIVE]))]
    for source,reader in jobs:
        errors=errors_by_source[source]
        rows={}
        try:
            for row in reader():rows[row['id']]=row
        except Exception as exc:errors.append(str(exc))
        note='；'.join(errors[:2]) if errors else ''
        if len(errors)>2:note+=f'；另有 {len(errors)-2} 项待复核。'
        if not rows and not note:note='核查范围内没有匹配的历史文件。'
        yield source,list(rows.values()),note

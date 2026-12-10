"""Editorial briefs verified against the linked official documents on 2026-12-01.

Add stages with the date the information became public. Enrichment is merged into
live agenda entries by reference; a later postponement supersedes the original schedule.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from bs4 import BeautifulSoup
from .sources import get
from zoneinfo import ZoneInfo
from .calendar_policy import policy_row

REGISTER = '逐条核实的官方原文'
USTR = ('https://www.ustr.gov/about/policy-offices/press-office/press-releases/2026/november/'
        'ustr-makes-determinations-and-proposes-actions-14-section-301-investigations-relating-structural')
TREASURY = 'https://home.treasury.gov/policy-issues/international/outbound-investment-program'
HOUSE = 'https://financialservices.house.gov/news/documentsingle.aspx?DocumentID=411255'
BRIEFS = [
    ('ustr-capacity-2026','美国贸易代表办公室','贸易与关税','涉及中国等十四个经济体的 301 调查',
     '2026-11-25',USTR,['USTR 已公布对十四个经济体的调查认定，范围包括中国制造业产能、产业支持和第三国生产。',
     '拟议贸易措施进入公开征求意见阶段；商品范围和最终税负须跟踪后续决定。'],
     '对美出口企业及在第三国生产的供应商需关注最终商品清单和关税成本。','跟踪听证材料，以及 USTR 是否公布最终措施。',
     ['制造业'],[('公告','2026-11-25','',''),('书面意见及申请作证截止','2027-01-05','',''),('公开听证开始','2027-01-25','10:00','')]),
    ('treasury-coins','美国财政部','跨境投资','美国对外投资安全计划拟修订实施规则',
     '2026-10-22',TREASURY,['财政部就落实 COINS Act 公布拟议规则，开放书面意见至 12 月 7 日。',
     '这一程序涉及美国人对特定敏感技术领域的境外投资；旧规下部分交易受禁止或须申报。'],
     '半导体、量子和人工智能企业涉及美国投资人时，需对照拟议范围评估交易结构和申报义务。',
     '意见期后追踪正式规则及生效安排。',['半导体','人工智能'],[('拟议规则公布','2026-10-22','',''),('书面意见截止','2026-12-07','','')]),
    ('treasury-final-2024','美国财政部','跨境投资','美国对特定敏感技术对外投资设限',
     '2024-10-28','https://home.treasury.gov/news/press-releases/jy2690',
     ['最终规则覆盖半导体与微电子、量子信息技术和人工智能等领域，对符合条件的美国人投资分别规定禁止或报告义务。',
      '规则规定 2025 年 1 月 2 日生效，适用性取决于主体、技术和交易类型。'],
     '相关企业的美元股权融资和合资交易需要核对业务范围、交易例外和投资人身份。',
     '参阅财政部规则、例外和后续修订。',['半导体','人工智能'],[('公告','2024-10-28','',''),('文件规定生效','2025-01-02','','')]),
    ('financial-working-group','美国财政部','金融外交','中美金融工作组建立金融压力时期联络安排',
     '2024-08-19','https://home.treasury.gov/news/press-releases/jy2541',
     ['美财政部和中国人民银行在第五次工作组会议结束时互换函件及联络点，以便在金融压力或运营中断时沟通。',
      '会议还讨论跨境支付、数据、资本市场与金融稳定。'],
     '跨境经营的金融机构可关注监管部门在压力情景下的信息共享和处置安排。',
     '跟踪双方正式通报及后续技术交流。',['银行'],[('会后通报','2024-08-19','','')]),
    ('huang-house','美国众议院外交事务委员会等','出口管制','众议院就涉华先进芯片问题闭门问询黄仁勋',
     '2026-11-30','https://foreignaffairs.house.gov/news/press-releases/media-advisory-jensen-huang-to-appear-before-house-foreign-affairs-and-select-committee-on-ccp',
     ['众议院安排对英伟达首席执行官黄仁勋进行闭门、有文字记录的问询；媒体不进入会场。'],
     '半导体供应链可关注委员会事后披露的事实；出口许可条件是否改变需追踪商务部正式文件。',
     '等待委员会会后公开说明。',['半导体'],[('闭门问询','2026-12-01','09:00','')]),
    ('huang-senate','美国参议院银行委员会','出口管制','参议院听取黄仁勋就美国出口管制作证',
     '2026-12-01','https://www.banking.senate.gov/hearings/protecting-americas-ai-advantage-oversight-of-us-export-controls',
     ['正式议程为监督美国出口管制、讨论美国人工智能优势，证人为英伟达首席执行官黄仁勋。会议公开。'],
     '半导体企业可从证词了解先进芯片销售与许可执行情况；后续规则由主管机构另行发布。',
     '跟踪公开证词、委员会结论和商务部出口许可文件。',['半导体'],[('公开听证','2026-12-03','10:00','senate-338900')]),
    ('house-prudential','美国众议院金融服务委员会','金融监管','众议院听取银行审慎监管机构汇报',
     '2026-11-18',HOUSE,['全体委员会议程为监督审慎监管机构；关注监管当局如何监督银行的审慎经营。'],
     '银行可关注证词涉及的资本、风险管理和监管优先事项，任何制度调整均以正式文件为准。',
     '跟踪听证记录和各监管机构随后发布的规则。',['银行'],[('公开听证','2026-12-01','10:00','house-119615')]),
    ('house-fintech','美国众议院金融服务委员会','金融监管','众议院讨论金融服务业的机遇与监管挑战',
     '2026-11-18',HOUSE,['全体委员会安排公开听证，讨论金融服务未来的机遇、挑战和发展路径。'],
     '支付、银行和金融科技企业可跟踪市场准入、创新与消费者保护方面的提案。',
     '查看证人书面陈述及后续立法文本。',['银行','金融科技'],[('公开听证','2026-12-02','10:00','house-119616')]),
]


def verify_document(item):
    url,markers,refresh=item
    try:
        body,_=get('calendar-brief-evidence',url,refresh=refresh)
        page=' '.join(BeautifulSoup(body,'html.parser',from_encoding='utf-8').stripped_strings)
        missing=[m for m in markers if m.casefold() not in page.casefold()]
        if missing:
            return '原文待复核（'+', '.join(missing)+'） '+url
    except (OSError,ValueError) as err:
        return str(err)
    return ''


def register_batches(as_of,refresh=None):
    rows=[]
    for key,issuer,topic,title,known,url,facts,impact,following,industries,stages in BRIEFS:
        if known>as_of.isoformat():
            continue
        for kind,local,clock,link in stages:
            row=policy_row('brief-'+key,issuer,'美国',topic,title,local,known,url,kind,facts,impact,following)
            row.update(source=REGISTER,industries=industries,linked=link)
            if local==known and not clock:
                row['status']='已公布'
            if clock:
                instant=datetime.fromisoformat(local+'T'+clock).replace(tzinfo=ZoneInfo(row['timezone']))
                beijing=instant.astimezone(ZoneInfo('Asia/Shanghai'))
                row.update(day=beijing.date().isoformat(),localTime=clock,time=beijing.strftime('%H:%M'),
                           precision='minute',status='已排期')
            if key=='ustr-capacity-2026':
                row['evidenceUrl']='https://ustr.gov/sites/default/files/files/Press/Releases/2026/China%20FRN.pdf'
            rows.append(row)
    notes=[]
    if refresh is not None:
        checks={USTR:['January 25, 2027','January 5, 2027'],
                TREASURY:['December 7, 2026'],
                HOUSE:['December 1, 2026','December 2, 2026']}
        for row in rows:
            checks.setdefault(row['url'],[{'huang-house':'transcribed interview',
                'huang-senate':'Oversight of U.S. Export Controls','financial-working-group':'August 19, 2024',
                'treasury-final-2024':'January 2, 2025'}.get(row['group'].removeprefix('brief-'),'')])
        with ThreadPoolExecutor(max_workers=6) as pool:
            notes=[note for note in pool.map(verify_document,[(u,m,refresh) for u,m in checks.items()]) if note]
    yield REGISTER,rows,' | '.join(notes)

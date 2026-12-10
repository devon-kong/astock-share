"""Build publication and implementation nodes from the historical source archive, offline."""
from datetime import datetime
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
import json
import re
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from .sources import read_archive

REPORTS = json.loads(Path(__file__).with_name('calendar_report_facts.json').read_text(encoding='utf-8'))
BEIJING = ZoneInfo('Asia/Shanghai')
BODY = {
    'council_archive': '#UCAP-CONTENT, .pages_content, .TRS_Editor, #detailContent',
    'government': '#detailContent, #UCAP-CONTENT',
    'csrc': '.detail-news',
    'pboc': '#zoom',
    'nbs': '.txt-content',
    'fomc': '#article',
    'plenum': '.show_text, .rm_txt_con, #detailContent, .text_show, #p_content, .txtCon',
    'politburo': '.word, #detailContent',
    'tariff': '.my_doccontent, .TRS_Editor',
    'ustr': '.field--name-body',
}
SOURCE = {
    'council_archive': '国务院会议公报', 'government': '国务院会议通稿', 'csrc': '中国证监会',
    'pboc': '中国人民银行', 'nbs': '国家统计局', 'fomc': '美联储', 'plenum': '中央全会公报',
    'politburo': '中央政治局会议通稿', 'tariff': '财政部', 'ustr': '美国贸易代表办公室',
}
# Patterns follow the order in which series should appear in a statistical release.
SERIES = (
    ('采购经理指数', (r'(?:制造业采购经理指数|制造业PMI)[（(为]', r'非制造业商务活动指数为', r'综合PMI产出指数为')),
    ('居民消费价格', (r'居民消费价格(?:指数)?同比', r'居民消费价格(?:指数)?环比', r'食品价格(?:上涨|下降|持平)')),
    ('工业生产者出厂价格', (r'工业生产者出厂价格(?:指数)?(?:同比|和购进价格)', r'工业生产者购进价格(?:同比|上涨|下降)', r'生产资料价格(?:同比|上涨|下降)')),
    ('', (r'(?:国内生产总值|GDP)[（(为\d]', r'规模以上工业增加值(?:同比|比上年|增长)',
         r'社会消费品零售总额(?:为|同比|比上年|\d)', r'固定资产投资（不含农户）')),
)
INDUSTRIES = (
    ('银行', r'银行|房贷|贷款|存款准备金|基准利率|货币信贷'),
    ('非银金融', r'证券公司|资本市场|证券市场|股票|分红回购|基金|保险|融资融券|交易所|保证金比例|印花税'),
    ('房地产', r'房地产|住房|商业用房|房企|房贷|楼市'),
    ('汽车', r'汽车|车企|车用动力电池'),
    ('电子', r'半导体|芯片|集成电路|电子元件'),
    ('计算机与通信', r'算力|人工智能|数字经济|互联网|通信网|软件产业|信息技术'),
    ('农林牧渔', r'农产|农业|生猪|猪肉|大豆|粮食|渔业|种业|水产|豌豆'),
    ('医药生物', r'医药|医疗|药品|疫苗|医保|生物医药'),
    ('能源', r'原油|石油|天然气|煤炭|能源|电力'),
    ('有色与钢铁', r'钢铁|有色金属|稀土|铝产品'),
    ('消费', r'消费品|食品|内需|消费价格|零售|家电|餐饮'),
    ('机械设备', r'工业设备|工业增加值|制造业|机械|装备|机器人'),
    ('交通运输', r'交通运输|铁路|公路|物流|港口|航运|航空运输'),
    ('建筑建材', r'建筑|基建|基础设施|建材|水利'),
)
IMPACT = {
    '海外货币政策': '美元利率预期通过美债收益率、汇率和跨境资金成本影响A股估值。',
    '贸易政策': '关税和准入政策改变相关进出口商品的到岸成本、订单与利润率。',
    '资本市场政策': '监管规则改变发行人、中介机构或投资者的合规要求和融资安排。',
    '国务院会议': '跟踪会议涉及行业的实施文件、财政资金安排和项目进度。',
    '中央政策会议': '会议部署为相关部门制定后续政策提供依据，影响取决于具体实施安排。',
    '货币政策': '银行资金成本、信贷投放与货币市场利率是政策传导的观察指标。',
    '指数调整': '成分范围或指数计算规则改变后，跟踪指数的组合可能需要调整权重。',
    '互联互通': '两地证券的买卖渠道和可投资范围影响跨境资金配置。',
    '披露口径': '披露调整会改变北向资金指标的可比性，使用历史序列时需区分口径。',
    '交易税费': '印花税调整改变股票卖出环节的交易成本。',
    '稳市措施': '增持安排影响增量买盘预期，可跟踪对应ETF的规模与成交。',
}
NOISE = re.compile(r'Acrobat|PDF格式|仅供参考|点击下载|点击查看|责任编辑|扫一扫|新华社记者|'
                   r'调查方法|计算公式|调查范围|计算方法|附件[：:]|有关事项如下[：:]?$|'
                   r'出席这次全会|候补委员|copyright|国家统计局服务业调查中心|中国物流与采购联合会',
                   re.I)
MEASURE = re.compile(r'\d(?:\.\d+)?(?:[%％]|个?百分点|个基点|亿元|万亿元|万美元|亿美?元|件|个税目|家|个月)')
POLICY = re.compile(r'决定|应当|不得|暂停|扩大|降低|下调|提高|上调|调低|调高|取消|延长|'
                    r'调整为|启动|纳入|实施|出台|修订|明确|设立|加征|适用|建立|部署|推动|审议通过')
GENERIC = re.compile(r'新华社受权发布|官网公告|官网声明|证监会要闻发布|发布机构原文|官网关税政策文件|'
                     r'发布本期统计数据|共产党员网转载新华社稿')
CJK = re.compile(r'(?<=[^a-zA-Z])\s+|\s+(?=[^a-zA-Z])')


def clean(text):
    return ' '.join(text.split())


@lru_cache(maxsize=1536)
def article_paragraphs(path, source):
    """Limit extraction to the article body. Cached paths contain the content hash."""
    try:
        data = read_archive(path)
    except (FileNotFoundError, IsADirectoryError):
        return ()
    if source not in BODY:
        return ()
    try:
        markup = data.decode('utf-8-sig')
    except UnicodeDecodeError:
        markup = data.decode('gb18030', errors='replace')
    soup = BeautifulSoup(markup, 'html.parser')
    body = soup.select_one(BODY[source])
    if not body:
        return ()
    english = source in ('fomc', 'ustr')
    for elem in body.select('script, style, table'):
        elem.decompose()
    lines = []
    for elem in body.find_all(['p', 'li', 'div']):
        if elem.find(['p', 'li', 'div']):
            continue
        line = clean(elem.get_text(' ' if english else '', strip=True))
        if not english:
            line = CJK.sub('', line)
        if line:
            lines.append(line)
    if not lines:
        lines = [clean(body.get_text(' ', strip=True))]
    return tuple(dict.fromkeys(lines))


# Non-rate Fed releases sit in the same official archive as rate statements.
FED_SPECIAL = {
    '2019-10-11': ('美联储公布准备金管理安排', '为维持充足准备金，美联储计划购买短期国债至少至2020年第二季度，并至少至2020年1月开展隔夜和定期回购操作。'),
    '2020-03-23': ('美联储按市场运行需要购买国债与机构MBS', '美联储宣布按维持市场平稳运行所需的规模购买国债及机构抵押贷款支持证券，并将机构商业抵押贷款支持证券纳入购买范围。'),
    '2020-03-31': ('美联储设立外国及国际货币当局临时回购工具', '符合条件的外国央行和国际货币当局可将托管在美联储的美国国债临时换成美元，以满足辖区内的美元流动性需求。'),
    '2020-08-27': ('美联储修订长期目标和货币政策策略', '委员会一致通过策略更新，寻求通胀率在一段时间内平均达到2%，并以就业相对最大就业水平的缺口评估政策。'),
    '2025-08-22': ('美联储修订长期目标和货币政策策略', '委员会一致通过五年评估后的框架更新，保留2%的长期通胀目标，说明货币政策须适用于多种经济环境。'),
}
USTR_RELEASES = {
    '2026-05-18': ('美国贸易代表介绍访华经贸进展', '美国贸易代表称双方将围绕非敏感商品开展贸易磋商，涉及农产品准入、飞机和农产品采购。'),
    '2026-06-02': ('美国就中美贸易理事会机制征求意见', '美方征集适合调整关税的非敏感商品建议，意见提交截止7月10日，回应意见截止7月27日。'),
    '2026-09-27': ('中美贸易理事会提出非敏感商品建议清单', '美国贸易代表称，双方各建议约300亿美元非敏感商品在未来获得更优惠的关税待遇，清单属于建议阶段。'),
    '2026-11-25': ('中美贸易理事会农业工作组举行首次会议', '美国贸易代表办公室与中国商务部共同主持首次会议，讨论农产品非关税壁垒、市场准入及扩大贸易，双方同意继续沟通。'),
}
# Short summaries of the operative provisions for closely watched and multi-topic releases.
# Keys use the document title for legacy register entries, and the date for unique source releases.
REVIEWED = {
    ('government', '2026-11-27'): ('国常会要求上市公司加大分红回购力度，进一步优化中央汇金类“平准基金”功能，提供流动性保障。',
                                  '会议要求完善保险、企业年金和社保基金入市支持政策，并强化对财务造假和违规减持的监管。'),
    ('csrc', '2026-11-27'): ('证监会提出会同有关方面研究增量政策，鼓励分红回购并用好两项结构性货币政策工具。',
                            '会议要求拓宽中长期资金来源和入市方式，落实长周期考核，同时强化跨市场风险监测。'),
    ('politburo', '2024-09-26'): ('会议要求降低存款准备金率并有力度地降息，发行用好超长期特别国债和地方专项债。',
                                '提出促进房地产市场止跌回稳，调整限购、降低存量房贷利率，并打通社保、保险、理财等中长期资金入市堵点。'),
    ('pboc', '2026-10-26'): ('央行设立债市非银大额赎回互换便利。在群体性流动性风险、债市出现系统性压力时，符合条件的理财子公司、公募基金管理人等可借入央票开展回购融资。',
                            '融资用于购买遭赎回公募产品持有的合格债券或产品份额，并向央行提供抵押。'),
    ('pboc', '2026-11-27'): ('报告回顾2025年降准0.5个百分点，向市场提供长期流动性约1万亿元。',
                            '报告称融资平台数量和经营性金融债务规模较2023年初大幅下降，提出继续积累存款保险基金、金融稳定保障基金。'),
    ('tariff', '2023-12-21'): ('税则委员会公告自2024年1月1日起调整部分商品的进出口关税，具体商品范围与税率列于《2024年关税调整方案》。',),
    ('csrc', '2022-02-18'): ('新办法整合证券基金经营机构人员管理规则，分类优化任职管理、强化执业规范，并明确经营机构的主体管理责任。',),
    ('register', '北交所开市'): ('北交所于11月15日开市。由新三板精选层平移的股票以精选层最后一个交易日收盘价为前收盘价，平移首日涨跌幅限制为30%。',),
    ('register', '公布资本市场新国九条'): ('国务院要求严把发行上市准入关，加强上市公司现金分红监管，加大退市监管力度，并推动中长期资金入市。',),
    ('register', '宣布定向降准并下调基准利率'): ('6月28日起，符合条件的银行定向降准0.5个百分点，财务公司降准3个百分点。金融机构一年期贷款和存款基准利率各降0.25个百分点至4.85%和2%。',),
    ('register', '宣布全面降准及部分城商行额外定向降准'): ('9月16日普遍下调存款准备金率0.5个百分点，排除财务公司、金融租赁和汽车金融公司。',
                                   '仅在省级行政区域内经营的城商行于10月15日及11月15日各额外下调0.5个百分点。'),
    ('register', '公布一揽子金融政策支持稳市场稳预期'): ('央行宣布降准降息政策，其中5月15日对符合条件的金融机构降准0.5个百分点，汽车金融公司和金融租赁公司降准5个百分点。',),
    ('register', '公布上证综指编制修订'): ('7月22日起剔除风险警示股票，延长新股计入指数时间，并将科创板上市证券纳入上证综指样本空间。',),
    ('register', '公布深市主板与中小板合并安排'): ('深交所修订交易规则、融资融券交易实施细则等业务规则，两板合并及修订规则自4月6日实施。',),
    ('register', '公布部分上证综合指数编制方案修订'): ('部分上证系列综合指数新增单一样本权重15%的上限。风险警示证券的剔除时间按风险警示公告日计算，修订自10月26日实施。',),
    ('register', '发布疫情防控优化十条措施'): ('除医疗机构等特殊场所外，取消核酸阴性证明与健康码查验，跨地区流动人员取消落地检。',
                                '措施调整了核酸检测、隔离方式、风险区划定及就医购药保障。'),
    ('register', '证券交易印花税减半'): ('财政部、税务总局宣布从2023年8月28日起对证券交易印花税减半征收。',),
    ('register', '深证成指扩容'): ('深证成指样本由40只增至500只，含主板199家、中小板211家、创业板90家。指数代码、简称和选样规则保持不变。',),
    ('register', '金融支持经济高质量发展发布会'): ('央行宣布拟降准0.5个百分点，预计释放约1万亿元长期流动性，并将7天期逆回购利率从1.7%降至1.5%。',
                                 '全国层面首套、二套住房商业贷款最低首付比例拟统一至15%，引导存量房贷利率平均下降约0.5个百分点。'),
    ('register', '中美公布日内瓦经贸会谈联合声明'): ('双方同意在初始90天内暂停24%的加征关税，保留其余10%，并取消4月随后升级的部分加征关税。',),
    ('register', '中美公布斯德哥尔摩经贸会谈联合声明'): ('双方同意自8月12日起继续暂停24%的加征关税90天，保留其余10%的加征关税。',),
    ('register', '美国发布对等关税行政令'): ('第14257号行政令安排对适用进口商品自美东4月5日00:01起加征10%关税，自4月9日00:01起对附件所列贸易伙伴适用差别税率，并规定例外。',),
    ('register', '中国公布对美关税反制'): ('4月4日公告原定自4月10日12:01起对原产美国的进口商品加征34%关税，并对符合启运及进口期限的在途货物设过渡豁免。',),
    ('register', '沪深北交易所调整融资保证金比例'): ('最低融资保证金比例由100%下调至80%，规则自11月30日起施行。',
                                   '券商可按新规计算未了结合约的可用保证金，对存在异常交易行为者应从严适用风控指标。'),
    ('register', '宣布调整沪深港通交易信息披露'): ('沪深港交易所宣布分阶段调整披露。北向剩余额度达到30%时显示“额度充足”，不足30%时公布实际余额。第二阶段将调整盘后披露。',),
    ('register', '公布互联互通披露调整实施日期'): ('深交所公布8月19日为实施日，深股通盘后改为公布成交总额、总笔数、ETF交易总额和前十名，不再公布日度买卖分项。',),
}
NEXT = {
    '宏观数据': '对照下一期同口径公布值及对本期数字的修订。',
    '货币政策': '跟踪央行操作公告、货币市场利率及下一期信贷数据。',
    '海外货币政策': '跟踪下一次FOMC声明、会议纪要和美国通胀与就业数据。',
    '资本市场政策': '跟踪证监会及交易所配套规则、征求意见截止日和过渡安排。',
    '国务院会议': '跟踪涉及部门公布的实施文件、资金安排或具体时间表。',
    '中央政策会议': '跟踪国务院与主管部门对会议部署的分项落实文件。',
    '贸易政策': '核对主管部门公布的商品清单、海关执行口径及后续延期或修订。',
    '交易制度': '核对交易所实施通知与券商业务办理安排。',
    '指数调整': '对照指数公司公布的样本名单和调仓生效日。',
    '稳市措施': '跟踪后续增持公告和相关ETF份额变化。',
    '披露口径': '对照交易所调整前后的披露字段和公布频率。',
}

# Several announcements specify distinct commencement dates for different provisions.
PHASES = {
    ('pboc', '2015-08-25'): [('2015-08-26', '人民币存贷款基准利率下调'), ('2015-09-06', '下调存款准备金率')],
    ('pboc', '2019-09-06'): [('2019-09-16', '全面降准0.5个百分点'), ('2019-10-15', '符合条件的城商行额外降准0.5个百分点'),
                             ('2019-11-15', '符合条件的城商行第二次额外降准0.5个百分点')],
    ('pboc', '2024-01-24'): [('2024-01-25', '支农支小再贷款和再贴现利率各下调0.25个百分点'),
                             ('2024-02-05', '金融机构存款准备金率下调0.5个百分点')],
}

RATE = r'[\d./-]+'
RATE_DECISION = re.compile(
    rf'(maintain|keep|lower|raise) the target range for the federal funds rate '
    rf'(?:by ({RATE}) percentage points?,? )?(?:at|to) ({RATE}) to ({RATE}) percent', re.I)
INITIAL_RATE = re.compile(rf'current ({RATE}) to ({RATE}) percent target range for the federal funds rate remains appropriate')


def decimal_rate(value):
    return f'{float(sum(Fraction(n) for n in value.split("-"))):g}'


def fed_decision(day, paragraphs):
    if day in FED_SPECIAL:
        return FED_SPECIAL[day]
    article = ' '.join(paragraphs).replace('‑', '-').replace('–', '-')
    if match := RATE_DECISION.search(article):
        verb, change, low, high = match.groups()
        action = {'maintain': '维持', 'keep': '维持', 'lower': '下调', 'raise': '上调'}[verb]
        magnitude = f'{float(Fraction(change)) * 100:g}个基点' if change else ''
    elif match := INITIAL_RATE.search(article):
        low, high = match.groups()
        action, magnitude = '维持', ''
    else:
        return None
    band = f'{decimal_rate(low)}%至{decimal_rate(high)}%'
    title = f'美联储{action}联邦基金利率目标区间'
    return title, f'FOMC决定{action}联邦基金利率目标区间{magnitude}，目标区间为{band}。'


def sentences(paragraphs):
    result = []
    for p in paragraphs:
        # Split on sentence boundaries first. Keep Chinese semicolon lists together
        # unless the full sentence would obscure individual provisions.
        for line in re.split(r'[。！？]', p):
            for part in re.split(r'[；;]', line) if len(line) > 155 else [line]:
                part = re.sub(r'^新华社[^。电]{1,24}日电\s*|^[一二三四五六七八九十]+、', '', part).strip(' ：:；;')
                if part and not NOISE.search(part):
                    result.append(part)
    return list(dict.fromkeys(result))


def statistical_facts(title, lines):
    patterns = next(patterns for signal, patterns in SERIES if signal in title)
    facts = []
    for pattern in patterns:
        if match := next((s for s in lines if re.search(pattern, s) and ('%' in s or '持平' in s) and len(s) <= 210), None):
            if match not in facts:
                facts.append(match)
    return facts[:3]


def article_facts(source, title, paragraphs):
    lines = sentences(paragraphs)
    if source == 'nbs':
        if facts := statistical_facts(title, lines):
            return facts
    ranked = []
    for order, line in enumerate(lines):
        if len(line) < 14 or len(line) > 255 or line in title.replace(' ', '') or re.match(r'^李(?:强|克强)主持', line) or not re.search(r'[\u4e00-\u9fff]', line):
            continue
        # Scope markers, quantification, and concrete decisions carry more
        # information than dates in mastheads or an article's procedural preamble.
        measure = bool(MEASURE.search(line))
        action = bool(POLICY.search(line))
        if not (action or measure or re.search('会议(?:指出|强调|提出)|全会|同比|环比', line)):
            continue
        score = 5 * bool(re.search('放宽|解除|加快|健全|金融监管|稳市|资本市场|贷款|房地产|股市|税率|专项债|购房|中小企业|分红|落户', line)) + 4 * measure + 4 * action + (3 if 20 <= len(line) <= 150 else 0)
        if source in ('council_archive', 'government', 'politburo', 'plenum'):
            score += 5 * bool(re.search(r'(?:会议|全会)(?:决定|审议|通过|部署)|主持召开?国务院常务会议[，,]', line))
        if source == 'tariff':
            score += 6 * bool(re.search(r'税则委员会决定|经国务院批准|对.{1,22}加征\d|不加征|暂停实施|由\d+%提高', line))
            score -= 15 * bool(re.search('美国政府宣布|加拿大政府宣布|对从中国进口|对中国输美商品|计算|÷', line))
        if source == 'pboc':
            score += 5 * bool(re.search('存款准备金率|下调|利率为|首付|利率下降|货币供应量|社会融资规模|贷款利率', line))
        if source == 'csrc':
            score += 4 * bool(re.search('规定|进一步明确|优化|主要包括|严禁|禁止|取消|要求|不得', line))
        if re.search(r'调查对象|附注|记者摄|各位记者|习近平新时代|党中央坚强领导|©|报道链接|委员会委员|重要讲话精神|总第\d+次', line):
            score -= 8
        ranked.append((score, order, line))
    chosen = sorted(ranked, key=lambda item: (-item[0], item[1]))[:3]
    return [line for _, _, line in sorted(chosen, key=lambda item: item[1])]


def provisions(source, title, day, summary, path):
    if title in REPORTS and source == 'pboc':
        return title, [REPORTS[title]['fact']], True
    if key := REVIEWED.get((source, title if source == 'register' else day)):
        return title, list(key), True
    if source == 'register':
        desc = summary.split('。首发时刻未核实，跨时区')[0].strip('。')
        return title, [s for s in desc.split('。') if s], bool(desc) and desc not in ('北交所开始股票交易', '发布加强监管防范风险推动资本市场高质量发展的意见')
    paragraphs = article_paragraphs(path, source)
    if source == 'fomc' and paragraphs:
        decision = fed_decision(day, paragraphs)
        return (decision[0], [decision[1]], True) if decision else (title, [], False)
    if source == 'ustr':
        if paragraphs and day in USTR_RELEASES:
            label, fact = USTR_RELEASES[day]
            return label, [fact], True
        return title, [], False
    facts = article_facts(source, title, paragraphs)
    if not facts and summary and not GENERIC.search(summary) and len(summary) > 18:
        facts = sentences([summary])[:2]
    return title, facts, bool(facts)


def market_context(topic, title, facts):
    text = title + ' '.join(facts)
    industries = [name for name, regex in INDUSTRIES if re.search(regex, text)]
    if '融资保证金比例' in title:
        return ['非银金融'], '最低保证金比例改变同额保证金可融资买入的上限，实际可用额度还取决于券商授信及风控。'
    if topic == '宏观数据':
        if '采购经理' in title:
            return ['制造业', '服务业'], '制造业与非制造业景气变化可分别与工业生产、服务需求及新订单读数对照。'
        if '居民消费' in title:
            return ['消费'], '消费价格影响实际购买力，也可用来观察食品与服务价格的分化。'
        if '出厂价格' in title:
            return ['上游原材料', '制造业'], '出厂价与购进价变化共同影响工业企业利润，须结合行业的成本转嫁能力观察。'
        return industries or ['全市场'], '工业增加值、消费和投资读数反映需求与生产变化，可用于检验行业景气预期。'
    if '熔断' in title:
        return ['全市场'], '最终熔断终止当日交易，后续买卖委托只能在下一次开市后成交。'
    return industries or ['全市场'], IMPACT.get(topic, '结合所涉行业后续实施规则和数据，核对政策的实际影响。')


def effective_date(source, title, day, recorded, facts):
    # Five database records use the counterparty's earlier action in the
    # preamble. The operative Chinese provision appears later in the same file.
    if source == 'tariff' and recorded and recorded < day:
        return {'2019-05-13': '2019-06-01', '2019-08-23': '2019-12-15', '2025-03-08': '2025-03-20'}.get(day, '')
    if source == 'register' and title == '宣布调整沪深港通交易信息披露':
        # This circular described separate phases. The August date became public in July.
        return ''
    if source == 'tariff' and day == '2023-12-21':
        return '2024-01-01'
    if recorded:
        return recorded
    if source == 'pboc' and '报告' not in title and '例会' not in title:
        for fact in facts:
            if match := re.search(r'自(\d{4})年(\d{1,2})月(\d{1,2})日(?:起|，).{0,20}(?:下调|上调|降低|调整|实施|执行|施行)', fact):
                eff = '-'.join((match[1], match[2].zfill(2), match[3].zfill(2)))
                if eff >= day:
                    return eff
    return ''


def history_rows(db):
    """Yield offline historical calendar rows without modifying the SQLite database."""
    query = """
        SELECT e.*, s.provider, s.source_url, s.raw_path,
               (SELECT MIN(reaction_date) FROM event_market m WHERE m.event_id=e.event_id
                AND reaction_phase IN ('open','intraday')) AS verified_reaction
        FROM market_event e JOIN source_snapshot s USING(snapshot_id)
        ORDER BY e.published_local_date, e.event_id
    """
    cursor = db.execute(query)
    keys = [item[0] for item in cursor.description]
    for values in cursor:
        r = dict(zip(keys, values))
        source = r['provider'].removeprefix('event-article-')
        if source == 'event-register':
            source = 'register'
        local_day, zone = r['published_local_date'], r['published_timezone']
        utc = r['published_at_utc']
        local_time = time = ''
        day = local_day
        if utc:
            instant = datetime.fromisoformat(utc)
            local_time = instant.astimezone(ZoneInfo(zone)).strftime('%H:%M')
            beijing = instant.astimezone(BEIJING)
            time, day = beijing.strftime('%H:%M'), beijing.date().isoformat()
        title = clean(re.sub(r'<br\s*/?>', ' ', r['title'], flags=re.I))
        title, facts, extracted = provisions(source, title, local_day, r['summary'], r['raw_path'])
        eff = effective_date(source, title, local_day, r['effective_date'], facts)
        topic = r['category']
        industries, impact = market_context(topic, title, facts)
        phases = PHASES.get((source, local_day), [(eff, title)] if eff and eff > day else [])
        key = f'h-{r["event_id"]}'
        group = key
        kind = '数据公布' if topic == '宏观数据' else '会议通稿' if '会议' in topic else '公告发布'
        if '征求意见' in title:
            kind = '征求意见'
        if local_day in ('2015-06-27', '2019-09-06') and source in ('register', 'pboc') and '准备金率' in title + ''.join(facts):
            group = 'reserve-policy-' + local_day
        if title in ('宣布调整沪深港通交易信息披露', '公布互联互通披露调整实施日期'):
            group = 'stock-connect-disclosures-2024'
        if local_day == '2026-11-27' and source in ('government', 'csrc'):
            group = 'capital-reform-20261127'
            if source == 'csrc':
                kind = '部门落实'
        if ((source == 'register' and title == '中国公布对美关税反制') or
                (source == 'tariff' and local_day in ('2025-04-09', '2025-04-11', '2025-05-13'))):
            group = 'china-us-tariff-2025'
        if source == 'tariff' and (local_day in ('2019-08-23', '2019-12-15')):
            group = 'china-us-tariff-2019-tranche-3'
        if not facts:
            facts = ['原文页面仅列报告附件，具体条款待提取。' if source == 'pboc' else '归档正文中的具体条款待核对。']
        precision = 'minute' if utc else 'local-date' if zone == 'America/New_York' else 'date'
        entry = dict(id=key, group=group, title=title, day=day, localDate=local_day, time=time, timezone=zone,
                     localTime=local_time, country='美国' if zone == 'America/New_York' else '中国', topic=topic,
                     industries=industries, issuer=r['issuer'], kind=kind, status='已发布', facts=facts,
                     impact=impact, next=('公告原定实施日期为' + '、'.join(d for d, _ in phases) + '。'
                                          if phases else NEXT.get(topic, '核对主管部门后续公布的具体执行安排。')),
                     url=r['source_url'], source=SOURCE.get(source, r['issuer']), known=day,
                     reaction=r['verified_reaction'] or '', precision=precision,
                     quality='已提取' if extracted else '待补充')
        if title in REPORTS and source == 'pboc':
            entry['evidenceUrl'] = REPORTS[title]['url']
        if title == '中央汇金公告再次增持ETF':
            entry['source'] = '澎湃新闻转引中央汇金公告'
        if title == '北交所开市':
            entry['evidenceUrl'] = 'https://www.bse.cn/jygl_list/200010919.html'
        yield entry
        for index, (eff, label) in enumerate(phases):
            # The announcement establishes a scheduled term. Later postponements
            # or revisions are separate news, not knowledge at announcement time.
            suffix = '-effective' + (f'-{index + 1}' if index else '')
            node = dict(entry, id=key + suffix, title=label + '（公告原定实施）', kind='生效节点',
                        day=eff, localDate=eff, time='', localTime='', precision='date', status='公告原定',
                        reaction='', next='核对执行日的落地通知及后续修订。')
            if title == '中国公布对美关税反制':
                node['supersededOn'] = '2025-04-09'
            if group == 'china-us-tariff-2019-tranche-3' and eff == '2019-12-15':
                node['supersededOn'] = eff
            yield node

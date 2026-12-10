"""Chinese briefs for Federal Register documents and USTR releases in the local archive."""
from datetime import datetime
import re

# Keys identify one archived text, so a later proposal, determination, or correction
# never inherits the legal status or rates of a similarly titled publication.
BRIEFS = {
    'fr-2017-17931': ('USTR启动对华技术转让301调查', '调查审查技术转让、知识产权及创新政策是否属于美国贸易法可采取行动的情形。301委员会将举行听证并收集意见。'),
    'fr-2018-07119': ('USTR拟对清单内中国商品加征25%关税', '美方作出调查认定并提出对附件所列中国商品加征25%从价税。公告征求公众意见并安排听证。'),
    'fr-2018-13248': ('USTR确定首批对华加税范围，另就后续清单征求意见', '附件A商品自2018年7月6日起加征25%从价税，并建立产品排除申请机制。附件C商品拟加征25%，需经征求意见和听证。'),
    'fr-2018-17709': ('USTR公布第二批对华301加税清单', '附件A所列中国商品于2018年8月23日起适用25%额外从价税，美国相关方可申请排除特定产品。'),
    'fr-2018-20610': ('USTR确定对新增清单内中国商品先加征10%', '对附件所列中国商品自2018年9月24日起加征10%。本次公告原定于2019年1月1日提高至25%。'),
    'fr-2019-03935': ('USTR推迟原定上调的对华301关税', '2018年9月措施覆盖的中国商品暂维持10%额外税率，提高至25%的日期另行通知。'),
    'fr-2019-09681': ('USTR将2018年9月清单额外关税从10%升至25%', '文件确定5月10日调升税率，并要求建立申请程序，供相关方请求将特定产品排除在额外关税范围之外。'),
    'fr-2022-06397': ('USTR恢复部分对华301关税排除', '恢复附件所列、此前曾获延期的部分排除，追溯适用于2021年10月12日至2022年12月31日。'),
    'fr-2024-08515': ('USTR启动涉华海运、物流与造船业301调查', '美国贸易代表办公室立案审查中国在海运、物流和造船业的相关政策和做法。'),
    'fr-2024-11634': ('USTR就提高部分中国商品关税和机械排除程序征求意见', '拟对战略行业部分中国商品新增或提高关税，另提出美国国内制造用机械的排除程序及19项太阳能制造设备临时排除。'),
    'fr-2024-21217': ('USTR公布301复审后的加税决定及设备排除安排', '部分战略产品新增或上调关税，2024年批次于9月27日起适用。部分太阳能制造设备获临时排除。钨产品、硅片和多晶硅的进一步加税另行征求意见。'),
    'fr-2024-29462': ('USTR确定提高部分钨产品、硅片和多晶硅的关税', '覆盖附件列出的5个美国税则子目。公告规定2025年1月1日美东时间00:01起适用于入境消费或从仓库提取供消费的相关中国商品。'),
    'fr-2024-31306': ('USTR对中国半导体产业政策启动301调查', '美国贸易代表于2024年12月23日立案，301委员会将听证并征求公众意见。'),
    'fr-2025-06927': ('USTR确定海运收费措施，另拟对起重机等设备加税', '决定对公告规定的中国船东、运营商和使用中国建造船舶的运营商等设置服务费，并限制部分美国液化天然气海运服务。岸桥和相关装卸设备的加税仍处于提案阶段。'),
    'fr-2025-21671': ('USTR延长178项对华301关税排除', '当时有效的178项产品排除延长至2026年11月9日美东时间23:59。'),
    'fr-2025-23912': ('美国确定对华半导体301措施，初始税率为0%', '美国贸易代表决定对中国半导体采取关税措施，初始税率为0%。公告原定2027年6月23日提高税率，具体税率至少提前30天公布。'),
    'fr-2026-05214': ('USTR对包括中国在内的经济体启动制造业产能301调查', '调查关注特定制造业的持续贸易顺差、闲置产能等情况。委员会安排公开听证并征集书面意见。'),
    'fr-2026-08806': ('USTR启动对华301关税第二轮四年复审', '首步是征集受益行业是否请求继续执行。对2018年7月和8月措施的续行申请，分别在2026年7月5日和8月22日截止。'),
    'fr-2026-11291': ('USTR就中美非敏感商品贸易机制征求意见', '征询可获关税调整的非敏感商品及中美贸易理事会的机制设计。书面意见截止7月10日，回应意见截止7月27日。'),
    'fr-2026-22925': ('USTR将178项对华关税排除延至2027年1月', '现行178项排除全部延长至2027年1月9日美东时间23:59，适用产品见公告附件。'),
    'fr-2016-29057': ('BIS应中芯国际申请移除其经验证最终用户资格', 'BIS将中芯国际移出中国经验证最终用户（VEU）名单。公告说明变更由企业申请。'),
    'fr-2019-10616': ('BIS将华为及68家非美国关联企业列入实体清单', '美国商务部将华为技术及分布在26个目的地的68家非美国关联企业列入出口管制实体清单，规则生效日期为2019年5月16日。'),
    'fr-2022-21658': ('BIS对先进计算芯片、超级计算机及半导体制造实施出口管制', '涵盖先进计算芯片、含此类芯片的计算产品及特定制造物项。规则扩大了中国境内28家既有实体清单主体涉及外国产品的许可范围，并管制美国人支持特定集成电路开发或生产的活动。'),
    'fr-2023-00888': ('BIS将部分先进计算及半导体出口管制扩大至澳门', '规则将2022年10月对中国实施的相关芯片、设备及特定美国人活动管制扩展至澳门，生效日期为2023年1月17日。'),
    'fr-2023-22873': ('BIS更新三星中国及SK海力士中国的经验证最终用户授权', '调整两家企业可在既有VEU授权下取得的物项清单，并相应修订授权范围。'),
    'fr-2023-23312': ('BIS更正SK海力士中国及无锡实体的VEU条目', '补正合格物项说明，并因无锡公司并入SK海力士中国而移除重复条目。'),
    'fr-2023-23048': ('BIS将13家中国目的地实体列入实体清单', '美国商务部以国家安全或外交政策为由新增13项主体，规则生效日期为2023年10月17日。'),
    'fr-2023-23055': ('BIS修订先进计算芯片、超级计算机及最终用途管制', '本次临时最终规则调整先进计算芯片及含此类芯片的计算产品管制。半导体制造物项由同期另一份规则处理。'),
    'fr-2024-28267': ('BIS新增140个实体清单条目并修改14个中国条目', '新增主体分布在中国、日本、韩国及新加坡，涉及先进制程芯片、制造设备或相关支持活动。规则另将3个实体移出VEU计划。'),
    'fr-2026-00789': ('BIS将H200等芯片输往中国及澳门的许可改为逐案审查', '覆盖H200、同等级及较低性能的合格芯片。须满足在美商业供应、产能、收货方安全程序和美国境内独立第三方性能测试等条件。'),
    'fr-2026-23529': ('BIS限制通过海外数据中心远程获取先进芯片算力', '临时最终规则针对向总部位于D:5组国家或澳门的企业远程提供大量算力的特定海外数据中心，要求数据中心、代工厂和出口商尽职调查，并列明商业推荐系统例外。'),
    'fr-2021-13080': ('OFAC更新中国军工复合体证券投资名单识别资料', '公告更新已列名主体的识别信息。美国人买卖相关公开交易证券及衍生敞口受行政令规定约束。'),
    'fr-2021-27695': ('OFAC更新冻结制裁、军工证券投资及行业制裁名单资料', '本次更新涉及三类名单的识别资料。SDN名单主体受美国管辖的资产继续冻结，军工证券投资名单适用相应投资限制。'),
    'fr-2022-03378': ('OFAC发布中国军工复合体证券投资制裁实施规则', '规则落实2020年11月证券投资行政令及2021年6月修正，涵盖相关军工和监控技术企业的证券投资。'),
    'fr-2023-19133': ('OFAC汇编公布军工复合体证券投资制裁的四份一般许可', '本次刊载此前已在OFAC网站公布的一般许可1、1A、1B和2。许可1最初于2021年1月8日签发。'),
    'fr-2023-17164': ('美国财政部就对外投资限制预先征求意见', '财政部研究应通知或禁止的美国人投资交易类别。本公告属于拟议立规预告，意见截止2023年9月28日。'),
    'fr-2024-13923': ('美国财政部提出对外敏感技术投资申报和禁止规则草案', '拟要求美国人就部分涉及重点关注国家主体及特定技术的交易进行申报，并拟禁止其他高风险交易。意见截止2024年8月4日。'),
    'fr-2024-25422': ('美国财政部公布对外敏感技术投资最终规则', '正式规则要求美国人申报涉及重点关注国家主体和特定技术的部分投资，另禁止部分交易。文件规定自2025年1月2日生效。'),
    'fr-2026-21786': ('美国财政部拟修订对外投资安全计划', '拟分别界定美国人须申报与被禁止的对外投资，并拟增设适用期间以衔接既有规则。意见截止2026年12月7日。'),
    'intl-e3449445a62dfb412a': ('美国公布约2000亿美元中国商品加税清单', '最终清单含5745个完整或部分税目，2018年9月24日起先加征10%，当时公告原定2019年1月1日升至25%。'),
    'intl-e29d9825443c2dd580': ('美国公布第二批约160亿美元中国商品加税清单', '最终保留279个税目，美国海关自2018年8月23日起对清单商品加征25%。'),
    'intl-741bb69e5d8b7fda2b': ('USTR公布针对中国产业技术产品的301关税安排', '公布的清单属于美方对技术转让和知识产权调查的回应，美方此前提出对约500亿美元中国进口商品加征25%。'),
    'intl-58e00e49bb2fa8b7c2': ('中美就第一阶段经贸协议达成一致', '协议涉及知识产权、技术转让、农业、金融服务和汇率，并设争端解决机制。美方称将调整其301关税措施。'),
    'intl-9db6619a3b2873a366': ('USTR恢复352项中国商品关税排除', '在549项具备资格的排除项目中恢复352项，适用期为2021年10月12日至2022年12月31日。'),
    'intl-9a95cc7b39db734fac': ('USTR启动针对中国半导体产业政策的301调查', '调查将审查相关产业政策、市场份额目标及其对美国工业和供应链的影响。'),
    'intl-f4353912be1d99fc2d': ('USTR提高中国太阳能硅片、多晶硅及部分钨产品关税', '太阳能硅片和多晶硅税率提高至50%，部分钨产品提高至25%，定于2025年1月1日实施。'),
    'intl-1365102ca60728b309': ('USTR就中国海运、物流与造船业启动301调查', '五个美国工会提出请愿，USTR启动调查审查中国相关产业政策和做法。'),
    'intl-fd2cc06a4e8215fc59': ('USTR将352项中国商品关税排除延长九个月', '原定2022年底届满的352项排除延长九个月，以便纳入四年复审。相关税目意见提交截止2023年1月17日。'),
    'intl-e651f27e136c64800a': ('USTR将防疫产品301关税排除延长90天', '原定2022年11月30日到期的防疫产品排除延至2023年2月28日。'),
    'intl-4d10ed17ae39cfc939': ('USTR延长81项防疫医疗产品的301关税排除', '81项防疫医疗产品的排除由原定2022年5月31日届满延长六个月，至11月30日。'),
    'intl-9ccafa823b08d2b933': ('USTR延长对华关税排除并安排公开复审', '恢复的排除及防疫产品排除延至2024年5月31日，计划于2024年1月22日开放意见提交。'),
    'intl-a5d644f69e338067b3': ('USTR延长352项恢复排除及77项防疫产品排除', '两类排除原定2023年9月30日届满，延至2023年12月31日，供四年复审进一步考虑。'),
    'intl-5c7323ea39f40a801a': ('USTR将77项防疫产品关税排除延至2023年9月', '81项排除均获过渡期至5月31日，其中77项继续延至9月30日。'),
    'intl-657e6aa960ed53b895': ('USTR为部分中国商品提供一年关税排除延期', '原将于2024年5月底届满的排除，全部获过渡期至6月14日，部分产品继续延至2025年5月31日。'),
    'intl-2050a91aabae4d3613': ('USTR将当期中国商品关税排除延至11月29日', '原定2025年8月31日届满的相关排除延至11月29日。'),
    'intl-5519aafa2dff59cd1a': ('USTR将部分中国商品的关税排除延至8月31日', '原定2025年5月31日届满的相关排除延至8月31日。'),
    'intl-fc956a4051e42f8f65': ('USTR宣布延长178项对华301关税排除', '178项产品排除原定2025年11月29日届满，USTR宣布将期限延至2026年11月10日。'),
    'intl-77fdf3c26fb7e563e3': ('USTR暂停涉华海运、物流和造船301措施一年', '自2025年11月10日起暂停相关行动一年。美国贸易代表办公室称将与中方继续谈判。'),
    'intl-a020b45bf255932dba': ('USTR公布14项制造业产能301调查认定并提出应对措施', '在涉华部分，美方列举产业支持、技术转让和第三国扩产等关切，涉及汽车、电池、电子、医疗器械等行业。应对措施处于提议阶段。'),
}

NS_CMIC = ('OFAC公布中国军工复合体证券投资名单变动',
           'OFAC公布被列入非SDN中国军工复合体名单的主体。美国人对相关公开交易证券及提供相应敞口的衍生工具的买卖受行政令限制。')
for doc in ('2021-12035', '2021-27642', '2021-28179'):
    BRIEFS['fr-' + doc] = NS_CMIC

# Order is significant. An amendment to an extension and a request to extend
# represent different actions, even when the same action is cited as background.
EXCLUSIONS = (
    (r'^(?:Request for Comments|USTR Requests Comments|USTR to Consider Extending)', '就关税排除征求意见', 'USTR就部分产品是否延长或恢复关税排除征求意见。'),
    (r'^Procedures (?:To Consider Requests for Exclusion|for Requests To Exclude)', '公布关税排除申请程序', '公告说明符合条件的申请人如何就特定产品请求排除，具体范围和申报字段见申请程序。'),
    (r'^Notice of Product Exclusions? Amendments?:|^(?:Notice of |Conforming |Technical ).*?Amendments?.*?(?:to |Reinstated )?Exclusions?|^Notice of .*?Exclusions? Extension Amendments?', '更正或修订产品排除条款', '本公告修订已有排除条目或其说明，适用范围以修改后的产品描述和税则项目为准。'),
    (r'^Notice of Product Exclusions? and Amendments?', '公布产品排除并修订既有条目', '本批次准予附件中的特定产品排除，并调整既有排除条目的描述。'),
    (r'^(?:Notice of Product Exclusion Extensions?|Notice of Extensions? (?:of|for) |USTR Extends (?:Certain |Reinstated |Exclusions|COVID))', '延长部分产品关税排除', '本批次延长特定产品的排除期限。适用对象由公告列明的商品和海关税则描述共同界定。'),
    (r'^Notice of Product Exclusions?:', '批准部分产品关税排除', '附件列出本批次获准排除的具体商品，相关产品可按公告条件免缴该项额外关税。'),
)
MONTH = r'(?:January|February|March|April|May|June|July|August|September|October|November|December) \d{1,2}, \d{4}'


# These Federal Register API records have no abstract. The excerpts are from
# the official GovInfo edition identified by publication date and document number.
GOVINFO = {
    '2018-06304': (
        '美国总统要求USTR在15天内公布对华301拟加税清单',
        '总统备忘录要求USTR在15天内公布拟加税商品及幅度，征求意见后再决定最终清单。同时要求就技术许可问题寻求世贸组织争端解决，并要求财政部就涉及重要行业及技术的对美投资提出措施。',
        '总统备忘录第1至3节', 'publish a proposed list of products and any intended tariff increases within 15 days'),
    '2020-25459': (
        '美国总统限制美国人交易指定中国军工企业证券',
        '第13959号行政令规定，首批指定企业的公开交易证券及提供相关投资敞口的工具自2021年1月11日美东时间9:30起受限。按当时条款，此前已持有的证券可在规定期限内为撤资而交易。',
        '第13959号行政令第1节(a)至(c)', 'beginning 9:30 a.m. eastern standard time on January 11, 2021, any transaction in publicly traded securities'),
    '2021-01228': (
        '美国总统修订中国军工企业证券撤资期限届满后的持有规定',
        '第13974号行政令当时规定，美国人对首批指定企业证券可在2021年11月11日美东时间23:59前为撤资而交易，届时禁止继续持有。对后续认定企业，期限为认定后365天。该行政令随后由第14032号令撤销。',
        '第13974号行政令第1节', 'possession of any such securities by a United States person is prohibited'),
    '2021-12019': (
        '美国总统重订涉华军工和监控技术企业证券投资限制',
        '第14032号行政令授权财政部指定在中国国防及相关装备、监控技术行业经营的主体，以及与其存在规定控制关系的主体。美国人对附件所列主体的证券买卖限制自2021年8月2日起适用，对后续指定主体自认定后第60天起适用，并设撤资窗口。',
        '第14032号行政令第1节', 'the defense and related materiel sector or the surveillance technology sector of the economy of the PRC'),
    '2024-11193': (
        '美国总统要求USTR分批上调中国电动车、半导体等产品301关税',
        '四年期复审备忘录要求USTR公布拟议清单并征求意见。指示中的目标包括2024年将中国电动汽车税率提至100%、太阳能电池提至50%，2025年将半导体提至50%，2026年将非电动车用锂电池提至25%。',
        '总统备忘录第1节(a)、(b)', 'Electric vehicles: Increase rate to 100 percent in 2024'),
    '2025-02408': (
        '美国以合成阿片供应链为由对中国商品加征10%关税',
        '第14195号行政令对规定范围内的中国原产商品额外加征10%从价税，适用于美东时间2025年2月4日00:01起报关进口或自保税仓提取供消费的货物。2月1日00:01前已按规定装船或在途且由进口商申报的货物可获例外。',
        '第14195号行政令第2节(a)、(b)', 'subject to an additional 10 percent ad valorem rate of duty'),
    '2025-02512': (
        '美国暂时保留符合条件的中国低值商品免税待遇',
        '第14200号行政令修订低值进口条款。符合条件的商品可继续享受小额免税，直到商务部长通知总统，处理货件并征收相应税款的系统已就绪。',
        '第14200号行政令第1节', 'shall cease to be available for such articles upon notification by the Secretary of Commerce to the President'),
    '2025-03775': (
        '美国将涉合成阿片供应链的对华附加税率由10%调至20%',
        '第14228号行政令直接修改第14195号令第2节(a)，将该项中国原产商品额外从价税率由10%替换为20%。',
        '第14228号行政令第2节', "striking the words ``10 percent'' and inserting in lieu thereof the words ``20 percent''"),
    '2025-06027': (
        '美国确定中国内地及香港低值货件取消小额免税的实施安排',
        '第14256号行政令原定自2025年5月2日起，价值不超过800美元且原本符合小额免税条件的货件改按规定征税。国际邮政货件另设两种税法，原定按价值30%或每件25美元征收，后者原定6月1日升至50美元。后续行政令曾调整这些税率。',
        '第14256号行政令第2节(a)至(c)', '30 percent of the value of the postal item containing goods'),
    '2025-06378': (
        '美国将对华对等关税税目由34%调至84%，并调整低值邮包税',
        '第14259号行政令规定，自美东时间2025年4月9日00:01起，对应税目9903.01.63由34%改为84%。该令另将原定低值邮包从价税率从30%提高到90%，原定5月、6月两档从量税分别由25、50美元改为75、150美元。',
        '第14259号行政令第2、3节', "deleting ``34%'' each place that it appears and by inserting ``84%''"),
    '2025-09297': (
        '中美日内瓦磋商后，美国将适用的对华对等关税暂调至10%',
        '第14298号行政令规定，自美东时间2025年5月14日00:01起，对中国内地、香港及澳门商品，原34%对等关税中的24个百分点先暂停90天，保留10%，并撤去4月两道行政令对该税率的进一步上调。原有商品例外继续适用。',
        '第14298号行政令第2节', 'suspending 24 percentage points of that rate for an initial period of 90 days'),
    '2025-15554': (
        '美国将较高对华对等关税的暂缓期延至2025年11月10日',
        '第14334号行政令继续暂停税目9903.01.63及相应税则备注，暂缓期限延至美东时间2025年11月10日00:01。',
        '第14334号行政令第2节', 'shall continue to be suspended until 12:01 a.m. eastern standard time on November 10, 2025'),
    '2025-19825': (
        '美国将涉合成阿片供应链的对华附加税率由20%降至10%',
        '第14357号行政令规定，适用于第14195号令的中国商品，其额外从价税率由20%降至10%，适用于美东时间2025年11月10日00:01起报关进口或自保税仓提取供消费的货物。',
        '第14357号行政令第2节(a)', 'shall instead be subject to an additional ad valorem rate of duty of 10 percent'),
    '2025-19826': (
        '美国将较高对华对等关税的暂缓期延至2026年11月10日',
        '第14358号行政令实施中美经贸安排，继续暂停税目9903.01.63及相应税则备注，至美东时间2026年11月10日00:01。行政令要求有关部门跟踪中方履行安排的进展。',
        '第14358号行政令第2、3节', 'shall continue to be suspended until 12:01 a.m. eastern standard time on November 10, 2026'),
}

for doc, person, reason, end, end_en in (
    ('2016-17033', 'Fang Liwu', '涉及未经许可将三台CC-10真空计从美国出口至伊朗', '2025年7月20日', 'July 20, 2025'),
    ('2022-26518', 'Tian Min Wu', '涉及未经美国国务院许可安排和企图出口列为国防物项的解码器', '2031年6月9日', 'June 9, 2031'),
    ('2023-00710', 'Ge Song Tao', '涉及合谋填报虚假出口资料并企图向中国欺诈出口海上突击艇及发动机', '2031年7月14日', 'July 14, 2031'),
    ('2023-03985', 'Qingshan Li', '涉及未经许可企图将列为国防物项的Harris Falcon III无线电台从美国出口到中国', '2030年6月12日', 'June 12, 2030'),
):
    GOVINFO[doc] = (
        f'BIS暂停{person}出口权限至{end}',
        f'美国法院定罪事由{reason}。BIS命令即日生效，限制{person}参与受美国出口管理条例约束的交易，有效期至{end}。',
        'BIS命令事实说明、第一及第六条', f'this Order is effective immediately and shall remain in effect until {end_en}')

for doc in ('2021-24848', '2022-24787', '2023-24776', '2024-26227', '2025-19832', '2026-22688'):
    year = doc[:4]
    GOVINFO[doc] = (
        f'美国总统将涉华证券投资国家紧急状态延续一年（{year}年）',
        f'总统通知依据《国家紧急状态法》第202(d)条，将第13959号令宣布、经第14032号令扩展的国家紧急状态自{year}年11月12日之后再延续一年。该框架涉及为指定中国企业融资的证券投资以及特定监控技术。',
        '总统通知末段', 'I am continuing for 1 year the national emergency declared in Executive Order 13959')


def exclusion_brief(title, facts):
    if not re.search(r'\bChina|Chinese', title, re.I) or not re.search('exclu', title, re.I):
        return None
    rule = next(((label, fact) for pattern, label, fact in EXCLUSIONS if re.search(pattern, title, re.I)), None)
    if not rule:
        return None
    label, fact = rule
    source = ' '.join(facts)
    batches = set(re.findall(r'\$(34|16|200|300) billion(?: action| of Chinese imports)|(?:annual trade value of approximately )\$(34|16|200|300) billion', title + ' ' + source, re.I))
    batches = {first or second for first, second in batches}
    if len(batches) == 1:
        size = int(batches.pop()) * 10
        fact += f'原文涉及约{size}亿美元中国商品的加税批次。'
    if re.search(r'do(?:es)? not extend the period for the original exclusion', source, re.I):
        fact += '技术修订追溯适用，原排除期限保持不变。' if 'retroactive' in source.lower() else '原排除期限保持不变。'
    if retro := re.search(r'exclusions? announced in this notice will apply as of the (' + MONTH +
                           r') effective date.{0,65}extend for one year after the publication of this notice', source, re.I):
        start = datetime.strptime(retro[1], '%B %d, %Y').date().isoformat()
        fact += f'本批排除追溯至{start}，有效期至本公告发布满一年。'
    # Dates following historical background clauses are not the current deadline.
    applicable = re.search(r'(?:exclusion(?:s| extensions?)? (?:announced|granted|extended) in this notice.{0,120}?'
                           r'(?:extend|apply) through |modifications announced in .{0,50}?extend the exclusions through )'
                           r'(' + MONTH + r')', source, re.I)
    if applicable:
        end = datetime.strptime(applicable[1], '%B %d, %Y').date().isoformat()
        fact += f'本公告所列排除的适用截止日为{end}。'
    return '对华301关税 · ' + label, fact


def entity_brief(title, facts):
    if not re.search(r'Entity List', title) or not title.startswith(('Addition', 'Removal', 'Revision', 'Entity List')):
        return None
    if re.search('correction|clarification|unverified|military end|end-user|validated|conforming', title, re.I):
        return None
    actions = []
    for action, label in [(r'add(?:ition|ing)', '新增'), (r'modif|revis', '修订'), (r'remov', '移除')]:
        if re.search(action, title, re.I):
            actions.append(label)
    if not actions:
        return None
    joined = ' '.join(facts)
    if not re.search(r'\bChina\b', joined, re.I):
        return None
    action_text = '、'.join(actions)
    fact = 'BIS在出口管理条例的实体清单中' + action_text + '指定条目。公告涉及中国目的地，名单中的其他目的地及逐项许可要求见原文。'
    if match := re.search(r'\b(?:adds?|adding) (\d+) entities to the Entity List\b', joined, re.I):
        fact += f'公告列明新增总数为{match[1]}个实体。'
    return 'BIS' + action_text + '出口管制实体清单条目', fact


def enrich_us_row(row):
    """Return a new row if a reviewed document or unambiguous notice pattern matches."""
    key = row.get('id', '').split(':', 1)[0]
    if not key.startswith(('fr-', 'intl-')) or row.get('originalTitle'):
        return row
    title, facts = row['title'], row.get('facts') or []
    if key.startswith('fr-') and (document := GOVINFO.get(key[3:])):
        label, summary, section, excerpt = document
        url = f"https://www.govinfo.gov/content/pkg/FR-{row['known']}/html/{key[3:]}.htm"
        return dict(row, title=label, facts=[summary], evidenceUrl=url, originalTitle=title,
                    originalFacts=[section + ' · ' + excerpt, *facts], quality='已提取')
    brief = BRIEFS.get(key)
    if not brief:
        if row.get('issuer') == '美国贸易代表办公室':
            brief = exclusion_brief(title, facts)
        elif row.get('issuer') == '美国商务部 BIS':
            brief = entity_brief(title, facts)
    if not brief:
        return row
    label, summary = brief
    if label == '对华301关税 · 批准部分产品关税排除' and key.startswith('fr-'):
        label += '（FR ' + key[3:] + '）'
    return dict(row, title=label, facts=[summary], originalTitle=title, originalFacts=list(facts), quality='已提取')

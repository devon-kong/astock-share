"""Verified replacement copies of Chinese notices whose index links no longer resolve."""

# The archive group fixes the identity across stages; 文号 identifies the official
# replacement. In particular, two March 4 decisions share an issuer and date.
NOTICES = {
    'extra-0d9356797b11fee56ecd': (
        '商务部公告2025年第13号',
        'https://policy.mofcom.gov.cn/claw/clawContent.shtml?id=102163',
        ('2025年3月4日起，莱多斯、斯凯迪奥、通用动力陆地系统等15家美国实体被列入出口管制管控名单。',
         '向名单内实体出口两用物项的业务须立即停止。特殊情形下确需出口的，经营者须向商务部申请。'),
        '向这15家实体供货的出口商须核对受管制物项和未完成订单。已开始但尚未完成的相关出口活动也须停办。'),
    'extra-b977b54059e0d9787cfe': (
        '不可靠实体清单工作机制公告2025年第6号',
        'https://policy.mofcom.gov.cn/claw/clawContent.shtml?id=102164',
        ('美国因美纳公司已于2025年2月4日被列入不可靠实体清单。',
         '3月4日公告规定具体处理措施，自当日起禁止因美纳向中国出口基因测序仪。'),
        '直接涉及因美纳测序仪的对华供货，以及中国医疗、科研机构通过进口采购该公司测序仪的渠道。'),
    'extra-cc14a4bf90d5509331d0': (
        '不可靠实体清单工作机制公告2025年第5号',
        'https://policy.mofcom.gov.cn/claw/clawContent.shtml?id=102165',
        ('特科姆、特励达·布朗工程、亨廷顿·英格尔斯工业等10家美国企业被列入不可靠实体清单。',
         '自2025年3月4日起，这10家企业不得开展与中国有关的进出口业务，也不得在中国境内新增投资。'),
        '贸易限制覆盖涉华进口和出口两个方向，投资限制针对名单内企业在中国境内新投入的项目。'),
    'extra-d2a89580d00b34072978': (
        '商务部、科技部公告2025年第28号',
        'https://www.most.gov.cn/satp/kjzc/zh/202507/t20250716_194194.html',
        ('2025年7月15日起，目录新增电池正极材料制备技术限制条目，涵盖符合规定条件的磷酸铁锂、磷酸锰铁锂和磷酸盐正极原材料制备技术。',
         '有色金属冶金条目新增5项锂相关控制要点，并修改金属镓提取技术要点。目录同时删除中国传统建筑技术等3项条目。'),
        '符合所列控制要点的正极材料制备、提锂等技术向境外转移时，需要办理技术出口许可。管制对象依据目录中的技术参数判断。'),
    'extra-a99155c62ee42304eb02': (
        '商务部令2026年第1号',
        'https://policy.mofcom.gov.cn/claw/clawContent.shtml?id=106003',
        ('欧盟于2026年4月23日宣布撤销对两家中国金融机构的制裁。',
         '自北京时间4月24日起，中方取消2025年第5号商务部令对UAB Urbo Bankas和AB Mano Bankas两家银行采取的反制措施，并将两家银行移出反制清单。'),
        '境内组织、个人与这两家银行交易或合作时，2025年第5号商务部令设置的禁止条件自4月24日起解除。'),
}


def verified_cn_row(row):
    notice = NOTICES.get(row.get('group'))
    if notice is None:
        return row
    number, url, clauses, impact = notice
    result = dict(row, facts=[f'{number}。{clauses[0]}', *clauses[1:]], impact=impact,
                  evidenceUrl=url, quality='已提取')
    if '尚待提取' in row.get('next', ''):
        result['next'] = ''
    return result

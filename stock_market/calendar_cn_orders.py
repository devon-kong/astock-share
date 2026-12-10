"""Verified provisions from relocated Ministry of Commerce orders in the historical calendar."""
import unicodedata


def normalized_title(value):
    return ''.join(unicodedata.normalize('NFKC', value).split())


ORDERS = {
    '商务部公告2024年第15号关于原产于美国的进口丙酸反倾销调查初步裁定的公告': (
        'https://www.mofcom.gov.cn/zcfb/zgdwjjmywg/art/2024/art_d9bc6e74f567411a9d15d8a347f51ac1.html',
        ('商务部初步认定，原产于美国的进口丙酸存在倾销，并对国内丙酸产业造成实质损害。',
         '自2024年4月20日起，进口经营者须向海关提供保证金，美国公司的保证金比率为43.5%。'),
        '进口商须为临时保证金预留资金，使用美国丙酸的食品、饲料和精细化工企业面临采购成本变化。'),
    '商务部公告2018年第3号关于对原产于美国和欧盟的进口乙二醇和二甘醇的单丁醚所适用反倾销措施进行期终复审立案的公告': (
        'https://cacs.mofcom.gov.cn/cacscms/articleDetail/jkdc?articleId=152406&id=53d8a6e26120b17201613fee86470aaf',
        ('商务部自2018年1月28日起对美国和欧盟原产的涉案单丁醚启动期终复审，调查停止措施后倾销和产业损害是否可能延续或再度发生。',
         '调查期间沿用商务部2013年第5号公告确定的产品范围和税率，继续征收反倾销税。'),
        '复审期间，采购美国和欧盟涉案溶剂的进口商仍需按原措施核算到岸税负。'),
    '商务部公告2024年第27号关于原产于日本和美国的进口光纤预制棒所适用反倾销措施期终复审裁定的公告': (
        'https://www.mofcom.gov.cn/zcfb/zgdwjjmywg/art/2024/art_f4d088624b074201ae0bd516170d751a.html',
        ('期终复审后，自2024年7月11日起对原产于日本和美国的涉案进口光纤预制棒继续征收反倾销税，期限为5年。',
         '税率按生产商区分，日本公司适用14.4%至31.2%，美国公司适用17.4%至41.7%。'),
        '采购进口预制棒的光纤制造商需按生产商测算税后成本，延续措施也影响国产预制棒的相对价格。'),
    '商务部海关总署公布2026年度《两用物项和技术进出口许可证管理目录》': (
        'https://www.mofcom.gov.cn/zcfb/zgdwjjmywg/art/2026/art_5f049bc04a094e0cb7ef669a98ee503f.html',
        ('商务部、海关总署2025年第91号公告更新两用物项和技术进出口许可证管理目录，自2026年1月1日起施行，2024年第67号公告同时废止。',
         '进口放射性同位素须先获生态环境部审批，再向商务部配额许可证事务局申领进口许可证，凭证办理海关手续。'),
        '企业需以新年度目录核对许可范围，涉及放射性同位素进口的企业还需在通关前完成审批和领证。'),
    '商务部海关总署国防科工局总装备部公告2015年第20号关于对军民两用无人驾驶航空飞行器实施临时出口管制措施的公告': (
        'https://interview.mofcom.gov.cn/mofcom_interview/front/opdata/downlodePdf?id=20150601028468',
        ('四部门决定自2015年7月1日起，对公告范围内的军民两用无人驾驶航空飞行器实施临时出口管制。',
         '出口经营者须取得两用物项和技术出口许可证，海关凭证验放。'),
        '当时出口公告所列航空器的企业需在发运前取得许可，审批进度可能影响交付时间。'),
}


def enrich_order(row):
    """Match the entire archived order title to avoid mixing preliminary and final actions."""
    order = ORDERS.get(normalized_title(row.get('title', '')))
    if not order:
        return row
    url, facts, impact = order
    return dict(row, facts=list(facts), impact=impact, evidenceUrl=url, quality='已提取')

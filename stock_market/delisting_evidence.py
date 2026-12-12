"""Dated delisting reconciliation for the trading roster, preserving reported listings."""
from hashlib import sha256
from pathlib import Path

from .objects import lookup

# Signed off by the issuer code and effective date in the archived public notice.
NOTICES = {
    "2025-07-25": ("600190", "https://www.sse.com.cn/disclosure/announcement/listing/stock/c/c_20250718_10785880.shtml",
                   "62b3b7e052714aa05349a617585e6049356a3de5506591fcc221e2f64a2aabd0"),
}


def reconcile(root: Path, db, day, symbols, reported):
    if len(symbols) == reported:
        return None
    if day not in NOTICES or reported != len(symbols)+1:
        raise ValueError(f"{day} 沪市挂牌差额无摘牌证据")
    code, url, digest = NOTICES[day]
    path = f"data/raw/SSE-delisting/{digest}.raw"
    body = lookup(root,path)
    if sha256(body).hexdigest() != digest:
        raise ValueError("摘牌公告原件不符")
    y,m,d = map(int,day.split('-'))
    announcement = body.decode('utf-8')
    if f'A股证券简称' not in announcement or f'证券代码为“{code}”' not in announcement or (
            f'本所于{y}年{m}月{d}日对其予以摘牌' not in announcement):
        raise ValueError("摘牌代码或生效日不符")
    prior, following = db.execute("""SELECT max(day) FILTER(WHERE day<?),min(day) FILTER(WHERE day>?)
        FROM calendar_day WHERE calendar_code='SSE' AND session IN ('full','half')""",(day,day)).fetchone()
    for other, expected in [(prior,symbols | {'sh'+code}),(following,symbols)]:
        if other is None or 'sh'+code in symbols:
            raise ValueError('摘牌范围异常')
        listed = db.execute("""SELECT value FROM market_daily WHERE scope_id='SSE_A'
              AND trade_date=? AND metric='listed_count'""",(other,)).fetchone()
        actual = {row[0] for row in db.execute("""SELECT symbol FROM stock_money_flow_daily
              WHERE trade_date=? AND scope_id='SSE_A'""",(other,))}
        if not listed or listed[0] != len(expected) or actual != expected:
            raise ValueError("相邻交易日证券集合未证实摘牌差异")
    return dict(path=path,sha256=digest,url=url,code=code,effective=day,
                reported=reported,eligible=len(symbols),prior=prior,following=following)

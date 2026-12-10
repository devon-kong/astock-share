"""Replay archived Sina cross-sectional rankings, yielding only fields the ranking actually published."""
import gzip
import hashlib
import json
import re
from decimal import Decimal
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

import exchange_calendars

from .sina_flow_archive import (
    API, HISTORY, HOST, archive_url, cdx_rows, closed_session, dated_row, stored_bytes, validate_observation,
)
from .sources import ROOT, Snapshot, from_cny

STORE = ROOT / 'data/sina-rank-wayback'
RANK = API + 'ssl_bkzj_ssggzj'
PROVIDER = 'Sina-moneyflow-rank-Wayback'
SIDES = ('gross_in_minor', 'gross_out_minor', 'super_in_minor', 'super_out_minor',
         'retail_in_minor', 'retail_out_minor')


def checked_amounts(stock, dated):
    """Both gross sides, two reported buckets, and the remainder must agree with the dated history."""
    columns = ('inamount', 'outamount', 'r0_in', 'r0_out', 'r3_in', 'r3_out')
    amounts = tuple(from_cny(stock[key]) for key in columns)
    if None in amounts or min(amounts) < 0:
        raise ValueError('排名存在空值或负的单边金额')
    buy, sell, b0, s0, b3, s3 = amounts
    net = from_cny(dated['netamount'])
    if (Decimal(stock['trade']) != Decimal(dated['trade']) or net != from_cny(stock['netamount'])
            or net != buy - sell or buy + sell == 0):
        raise ValueError('排名收盘价、买卖差与当日历史净额未对上')
    for i, incoming, outgoing in ((0, b0, s0), (3, b3, s3)):
        diff = incoming - outgoing
        if (diff != from_cny(dated[f'r{i}_net']) or diff != from_cny(stock[f'r{i}_net'])
                or incoming + outgoing > from_cny(dated[f'r{i}'])):
            raise ValueError('排名单边与该日分档净额或成交额未对上')
    remaining_in, remaining_out = buy - b0 - b3, sell - s0 - s3
    if (min(remaining_in, remaining_out) < 0
            or remaining_in - remaining_out != sum(from_cny(dated[f'r{i}_net']) for i in (1, 2))
            or remaining_in + remaining_out > sum(from_cny(dated[f'r{i}']) for i in (1, 2))):
        raise ValueError('其余两档合计与日期历史记录不一致')
    return dict(zip(SIDES, amounts, strict=True))


def rank_rows(original, body):
    url = urlsplit(original)
    if url.scheme not in ('http', 'https'):
        raise ValueError('排名来源协议不符')
    if body.startswith(b'\x1f\x8b'):
        body = gzip.decompress(body)
    if url.hostname == HOST and url.path == RANK:
        return json.loads(body)
    pattern = r'/quotes_service/api/jsonp_v2.php/(StockList\.fill[45])/MoneyFlow\.ssl_bkzj_ssggzj'
    match = re.fullmatch(pattern, url.path)
    if url.hostname != 'money.finance.sina.com.cn' or not match:
        raise ValueError('非新浪排名来源')
    wrapper = rb"/\*<script>location.href='//sina.com';</script>\*/\s*" + re.escape(match[1].encode())
    payload = re.fullmatch(wrapper + rb'\((\[.*\])\);\s*', body, re.DOTALL)
    if not payload:
        raise ValueError('新浪排名 JSONP 格式不符')
    return json.loads(payload[1])


def iter_verified_ranks():
    """Yield (symbol, date, Snapshot fields, six integer amounts in CNY cents). Offline and deduplicated."""
    manifest = json.loads((STORE / 'manifest.json').read_bytes())
    calendar = exchange_calendars.get_calendar('XSHG')
    indexes = {}
    seen = {}
    with ZipFile(STORE / 'dated-histories.zip') as histories:
        for entry in manifest:
            digest = entry['index']
            if digest not in indexes:
                rows = cdx_rows(stored_bytes(STORE, digest, compressed=True))
                indexes[digest] = {(r['original'], r['timestamp']): r for r in rows}
            row = indexes[digest][entry['original'], entry['timestamp']]
            body = stored_bytes(STORE, entry['body'])
            stamp = validate_observation(row, entry['observation'], body)
            day = closed_session(stamp, calendar)
            if not day or day != entry['day']:
                raise ValueError('收盘交易日不一致')
            origin_date = entry['observation'].get('date')
            if origin_date and closed_session(parsedate_to_datetime(origin_date), calendar) != day:
                raise ValueError('原站响应与归档日期不符')
            stocks = rank_rows(row['original'], body)
            by_code = {r['symbol']: r for r in stocks}
            if len(by_code) != len(stocks):
                raise ValueError('同页证券重复')
            path = (STORE / (entry['body'] + '.raw')).relative_to(ROOT)
            snapshot = vars(Snapshot(PROVIDER, archive_url(row), str(path), entry['body'],
                                     entry['observation']['fetched']))
            for link in entry['stocks']:
                symbol = link['symbol']
                endpoint = urlsplit(link['history_url'])
                if (not re.fullmatch(r'(?:sh6|sz[03]|bj[489])\d{5}', symbol) or endpoint.hostname != HOST
                        or endpoint.path != HISTORY or parse_qs(endpoint.query).get('daima') != [symbol]):
                    raise ValueError('历史原件代码或端点不符')
                raw = histories.read(link['history_sha256'] + '.raw')
                if hashlib.sha256(raw).hexdigest() != link['history_sha256']:
                    raise ValueError('带日期原件 SHA256 不一致')
                amounts = checked_amounts(by_code[symbol], dated_row(raw, day))
                key = symbol, day
                if key in seen:
                    if seen[key] != amounts:
                        raise ValueError(f'同一证券日的归档金额冲突 {key}')
                    continue
                seen[key] = amounts
                yield symbol, day, snapshot, amounts

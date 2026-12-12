"""Verify and replay the BSE 50 backfill and the first Shenzhen Northbound session."""
import argparse
from contextlib import closing
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from io import BytesIO
import json
from pathlib import Path
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from pypdf import PdfReader
import xlrd

from .exchange_replay import read_capture, reader
from .objects import lookup, write_capture
from .pipeline import open_market_writer, snapshot
from .sources import BSE_BACKFILL_PROVIDER, BSE_INDEX_PUBLISHED, BSE_INDEX_START, INDEXES, from_cny

INDEX = '899050.BJ'
BULLETIN_URL = INDEXES[INDEX][-1]
CONNECT_DAY = '2016-12-05'
CONNECT_PROVIDER = 'SZ-connect-first-session-press'
WIND_REPORT = 'https://epaper.cs.com.cn/zgzqb/images/2017-01/05/A03/ZQBA0030105C.pdf'
NO_SELL_REPORT = 'https://www.nbd.com.cn/articles/2016-12-06/1059081.html'


def index_capture(root):
    bulletin, html = read_capture(root, 'BSE-index-bulletin', BULLETIN_URL)
    soup = BeautifulSoup(html, 'html.parser')
    links = {urljoin(BULLETIN_URL, tag['href']) for tag in soup.find_all('a', href=True)
             if tag.get_text(strip=True) == '北证50成份指数历史点位'}
    if len(links) != 1:
        raise ValueError('北交所通知缺少唯一历史点位附件')
    endpoint, = links
    if not endpoint.startswith('https://www.bse.cn/') or not endpoint.endswith('.xls'):
        raise ValueError('北交所历史点位附件地址异常')
    record, content = read_capture(root, BSE_BACKFILL_PROVIDER, endpoint)
    sheet, = xlrd.open_workbook(file_contents=content).sheets()
    if (sheet.cell_value(0, 0) != '北证办发〔2022〕50号附件'
            or [str(v).splitlines()[0] for v in sheet.row_values(1)[:8]]
            != ['日期', '指数代码', '指数名称', '指数英文名称', '开盘', '最高', '最低', '收盘']):
        raise ValueError('北交所历史点位表头异常')
    result = {}
    previous = None
    for i in range(2, sheet.nrows):
        compact, code, name, _, opening, high, low, close, *_ = sheet.row_values(i)
        day = date.fromisoformat(compact).isoformat()
        if (code != INDEX.split('.')[0] or name != '北证50' or day in result
                or (result and day <= next(reversed(result))) or not BSE_INDEX_START <= day < BSE_INDEX_PUBLISHED):
            raise ValueError(f'北交所历史点位代码或日期异常 {day}')
        point = Decimal(close)
        if day == BSE_INDEX_START and all(v == '' for v in (opening, high, low)) and point == 1000:
            values = None, None, None
        else:
            values = tuple(Decimal(v) for v in (opening, high, low))
            op, top, bottom = values
            if not 0 < bottom <= min(op, point) <= max(op, point) <= top:
                raise ValueError(f'北交所历史点位开高低收关系异常 {day}')
        result[day] = tuple(float(v) if v is not None else None for v in (*values, point, previous))
        previous = point
    return result, [(record, content), (bulletin, html)]


def connect_capture(root):
    table, pdf = read_capture(root, CONNECT_PROVIDER, WIND_REPORT)
    news, html = read_capture(root, CONNECT_PROVIDER, NO_SELL_REPORT)
    lines = [line for p in PdfReader(BytesIO(pdf)).pages for line in p.extract_text(extraction_mode='layout').splitlines()]
    matches = []
    for i, line in enumerate(lines):
        row = re.match(r'^2016-12-05\s+(\d+\.\d{4})\s+(\d+\.\d{4})\s+\d+\.\d{4}\s+\d+\.\d{4}\b', line.lstrip())
        if row:
            header = '\n'.join(lines[max(0, i-30):i])
            if ('近一个月深港通成交净买入额一览' in header and '深股通(亿元人民币)' in header
                    and '总成交金额' in header and '净买入' in header):
                matches.append(tuple(from_cny(number, 10**8) for number in row.groups()))
    text = BeautifulSoup(html, 'html.parser').get_text(' ', strip=True)
    if len(matches) != 1 or '2016-12-06' not in text or '12月5日深股通只有买盘没有卖盘' not in text:
        raise ValueError('深股通首日逐通道成交或独立卖出验证缺失')
    total, net = matches[0]
    if total <= 0 or total != net:
        raise ValueError('深股通首日成交额、净买入额与卖出证据不符')
    return (net, total-net, total), [(table, pdf), (news, html)]


def compare_index(db, expected):
    sessions = [row[0] for row in db.execute("SELECT day FROM calendar_day WHERE calendar_code='BSE' "
                "AND session IN ('full','half') AND day>=? AND day<? ORDER BY day", (BSE_INDEX_START, BSE_INDEX_PUBLISHED))]
    if not sessions or sessions != list(expected):
        raise ValueError('北证50官方回溯原件与交易日历的日期不一致')
    actual = {day: fields for day, *fields in db.execute('SELECT trade_date,open_points,high_points,low_points,'
              'close_points,previous_close_points,history_type,snapshot_id FROM index_daily '
              'WHERE index_id=? AND trade_date>=? AND trade_date<? ORDER BY trade_date',
              (INDEX, BSE_INDEX_START, BSE_INDEX_PUBLISHED))}
    for day, fields in actual.items():
        if day not in expected or fields[5] != 'official_backfill':
            raise ValueError(f'北证50历史标记异常 {day}')
        for current, original in zip(fields[:5], expected[day], strict=True):
            if current is not None and (original is None or abs(current-original) > .01):
                raise ValueError(f'北证50已有点位与官方回溯冲突 {day}')
    return actual


def compare_connect(db, expected):
    session = db.execute("SELECT session FROM calendar_day WHERE calendar_code='SZ_NORTH' AND day=?",
                         (CONNECT_DAY,)).fetchone()
    actual = db.execute("SELECT buy_minor,sell_minor,turnover_minor,buy_sell_status,snapshot_id "
                        "FROM connect_daily WHERE channel='SZ_NORTH' AND product_scope='channel_total' "
                        "AND currency='CNY' AND trade_date=?", (CONNECT_DAY,)).fetchone()
    if session != ('full',) or not actual or actual[2] != expected[2] or actual[3] not in ('available', 'missing'):
        raise ValueError('深股通首日交易日历或已有通道成交额未通过独立对账')
    if any(old is not None and old != match for old, match in zip(actual[:2], expected[:2], strict=True)):
        raise ValueError('深股通首日已存买卖金额与原件冲突')
    return actual


def run(root, archive, dataset, *, apply=False):
    is_index = dataset == 'bse-index'
    capture, compare = (index_capture, compare_index) if is_index else (connect_capture, compare_connect)
    expected, originals = capture(archive)
    database = root/'data/market.sqlite'
    with closing(reader(database)) as db:
        before = compare(db, expected)
    output = dict(before=before, expected=expected, sources=[asdict(s) for s, _ in originals])
    if not apply:
        return output
    for record, body in originals:
        write_capture(root, root/record.path, body, None, b'')
        if lookup(root, record.path) != body:
            raise ValueError(f'历史原件持久化失败 {record.path}')
    with closing(open_market_writer(database)) as db, db:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        current = compare(db, expected)
        changes = db.total_changes
        sid, *_ = [snapshot(db, record) for record, _ in originals]
        if is_index:
            for day, fields in expected.items():
                values = (*fields, 'official_backfill', sid)
                if list(values) != current.get(day):
                    db.execute('INSERT OR REPLACE INTO index_daily VALUES(?,?,?,?,?,?,?,?,?)', (INDEX, day, *values))
        elif (*expected, 'available', sid) != current:
            db.execute('UPDATE connect_daily SET buy_minor=?,sell_minor=?,turnover_minor=?,buy_sell_status=?,snapshot_id=? '
                       "WHERE channel='SZ_NORTH' AND trade_date=? AND product_scope='channel_total' AND currency='CNY'",
                       (*expected, 'available', sid, CONNECT_DAY))
        output['sql_changes'] = db.total_changes - changes
    with closing(reader(database)) as db:
        after = compare(db, expected)
    want = {day: [*fields, 'official_backfill', sid] for day, fields in expected.items()} if is_index else (*expected, 'available', sid)
    if after != want:
        raise ValueError(f'{dataset} 写后逐值核验失败')
    return dict(output, after=after)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--dataset', choices=('bse-index', 'sz-connect'), required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    result = run(args.root.resolve(), args.archive.resolve(), args.dataset, apply=args.apply)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

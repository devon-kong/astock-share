from contextlib import closing
from decimal import Decimal
import json

import pytest

from . import daily_breadth, pipeline, sources
from .daily_structure import summarize


DAY = '2026-12-11'
SNAPSHOT = sources.Snapshot('SSE', 'https://example.invalid/report', 'data/raw/report', 'd', DAY+'T08:00:00Z')


def test_one_missing_board_metric_is_retried_and_zero_is_a_value(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, 'ROOT', tmp_path)
    fetched = []
    scopes = sources.daily_scopes('SSE', DAY)
    reports = {scope: dict.fromkeys(sources.METRICS, 0) for scope in scopes}
    reports['SSE_STAR']['listed_count'] = 618

    def fetch(item, refresh):
        fetched.append(item)
        return item, reports, SNAPSHOT, None

    monkeypatch.setattr(pipeline, 'market_day', fetch)
    with closing(pipeline.connect_db(tmp_path/'test.sqlite')) as db:
        pipeline.seed(db, {}, {c: [] for c in sources.CHANNELS}, ({DAY}, set(), set()), DAY, {DAY})
        partial = {scope: dict(vals) for scope, vals in reports.items()}
        partial['SSE_STAR']['listed_count'] = None
        with db:
            pipeline.save_market_results(db, [(('SSE', DAY), partial, SNAPSHOT, 'partial')])
        assert pipeline.daily_report_gaps(db, 'SSE', DAY) == [('SSE_STAR', 'listed_count', 'missing_value')]
        pipeline.get_markets(db, {DAY}, 1, markets=('SSE',))
        assert fetched == [('SSE', DAY)]
        assert not pipeline.daily_report_gaps(db, 'SSE', DAY)
        pipeline.get_markets(db, {DAY}, 1, markets=('SSE',))
        assert fetched == [('SSE', DAY)]
        changes = db.total_changes
        with db:
            pipeline.save_market_results(db, [(('SSE', DAY), reports, SNAPSHOT, None)])
            pipeline.save_market_results(db, [(('SSE', DAY), partial, SNAPSHOT, 'partial')])
        assert db.total_changes == changes


def test_cached_partial_triggers_fresh_fetch_and_is_kept_if_it_fails(monkeypatch):
    refreshes = []

    def fetch(day, refresh):
        refreshes.append(refresh)
        if refresh:
            raise ValueError('temporary failure')
        return {'SSE_TOTAL': {'turnover': 0}}, SNAPSHOT

    monkeypatch.setattr(sources, 'sse_daily', fetch)
    item, report, snapshot, error = sources.market_day(('SSE', DAY))
    assert refreshes == [False, True]
    assert item == ('SSE', DAY)
    assert report == {'SSE_TOTAL': {'turnover': 0}}
    assert snapshot == SNAPSHOT
    assert error == 'temporary failure'


def test_sse_report_rejects_duplicate_same_day_rows_and_drops_wrong_day():
    row = {'TRADE_DATE': DAY, 'PRODUCT_CODE': '01', 'TRADE_AMT': '0'}
    old = {**row, 'TRADE_DATE': '2026-12-10'}
    assert sources.parse_sse_daily(json.dumps({'result': [old, row]}), DAY)['SSE_MAIN_A']['turnover'] == 0
    with pytest.raises(ValueError, match='Duplicate SSE board'):
        sources.parse_sse_daily(json.dumps({'result': [row, row]}), DAY)


def test_shanghai_block_evidence_detects_missing_page_overlap_and_wrong_day(monkeypatch):
    first = {'SECURITY_CODE': '600000', 'SECUCODE': '600000.SH', 'TRADE_DATE': DAY,
             'SECURITY_TYPE': 'EQA', 'DEAL_AMT': 100, 'DAILY_RANK': 1}
    second = {**first, 'DAILY_RANK': 2, 'DEAL_AMT': 75}

    def page(rows):
        return json.dumps({'success': True, 'result': {'count': 2, 'pages': 2, 'data': rows}})

    monkeypatch.setattr(daily_breadth, 'BLOCK_PAGE_SIZE', 1)
    monkeypatch.setattr(daily_breadth, 'read_record', page)
    codes = {'600000.SH'}
    assert daily_breadth.shanghai_block_amount([[first], [second]], DAY, codes) == 175
    with pytest.raises(ValueError, match='分页不全'):
        daily_breadth.shanghai_block_amount([[first]], DAY, codes)
    with pytest.raises(ValueError, match='跨页重复'):
        daily_breadth.shanghai_block_amount([[first], [first]], DAY, codes)
    with pytest.raises(ValueError, match='日期或金额异常'):
        daily_breadth.shanghai_block_amount([[first], [{**second, 'TRADE_DATE': '2026-12-10'}]], DAY, codes)


def test_return_distribution_denominator_excludes_noncomparable_stocks():
    prices = {'600000.SH': (Decimal('3.1'), Decimal('9')), '000001.SZ': (Decimal('-3.1'), Decimal('11'))}
    own = {'SSE_A': dict(up_count=1, down_count=0, flat_count=0, listed_count=2, turnover=1000),
           'SZSE_A': dict(up_count=0, down_count=1, flat_count=0, listed_count=3, turnover=1100)}
    breadth, _ = summarize(prices, {}, own, DAY, {'SSE_A': Decimal(1)})
    assert breadth['SSE']['covered'] == breadth['SZSE']['covered'] == 1
    assert breadth['SSE']['listed'] == 2 and breadth['SZSE']['listed'] == 3
    assert breadth['SSE']['above3'] == breadth['SZSE']['below3'] == 1

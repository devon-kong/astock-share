import { LegacyData, num, type Row } from './db.ts';

export function hasFlowQuality(d: LegacyData) {
  return d.all("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='sina_flow_quality'").length > 0;
}

export function flowQualityRange(d: LegacyData, from: string, to: string, scope: string): Map<string, Row> {
  if (!to || !hasFlowQuality(d)) return new Map();
  const hasSnapshots = d.all("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='source_snapshot'").length > 0;
  // A persisted audit covers the complete independent traded roster or no row
  // is published. Differences without any observations are unknown, not zero.
  const providerSelect = hasSnapshots ? ',s.provider AS valuation_provider' : '';
  const providerJoin = hasSnapshots ? ' LEFT JOIN source_snapshot s ON s.snapshot_id=q.valuation_snapshot_id' : '';
  return new Map(d.all(`SELECT q.trade_date,q.scope_id,q.traded_count,q.traded_count AS price_compared,
    CASE WHEN q.traded_count>0 THEN q.price_differences END AS price_differences,q.tencent_compared,
    CASE WHEN q.tencent_compared>0 THEN q.tencent_differences END AS tencent_differences,q.same_day_sides,
    CASE WHEN q.same_day_sides>0 THEN q.side_amount_differences END AS side_amount_differences,
    q.valuation_snapshot_id,q.source_through${providerSelect}
    FROM sina_flow_quality q${providerJoin}
    WHERE q.trade_date BETWEEN ? AND ? AND q.scope_id=?`,
    [from,to,scope], '新浪资金来源对账').map(r=>[String(r.trade_date),r]));
}

export function flowQuality(d: LegacyData, day: string, scope: string) {
  return flowQualityRange(d,day,day,scope).get(day);
}

export function flowQualityNote(quality?: Row, archived?: Row): string {
  if (!quality || !num(quality.traded_count)) {
    if (archived?.supplemental && num(archived.price_differences) !== null) {
      return `资金为新浪逐股日表口径，未独立核实。旧补充归档记录 ${archived.price_differences}/${archived.traded_count} 只新浪报价与独立日行情不同；缺少完整的来源审计。`;
    }
    return '资金为新浪口径，未独立核实；该交易日没有可用的逐股收盘来源对照，差异数未知，不能将新浪资金报价当作收盘价。';
  }
  const historicalRoster = quality.valuation_provider === 'Sina-history-roster';
  const quote = historicalRoster
    ? `逐股收盘价及涨跌幅以独立历史名册为准；新浪资金表报价 ${quality.price_differences}/${quality.traded_count} 只与独立收盘价不同${quality.price_differences ? '（均经日内高低区间核验，多源于收盘集合竞价或历史收盘价口径差异）' : ''}。`
    : `逐股收盘价及涨跌幅以东财日行情为准；新浪资金表报价 ${quality.price_differences}/${quality.traded_count} 只与东财收盘价不同${quality.price_differences ? '，差异原因未确定' : ''}。`;
  const cross = num(quality.tencent_compared) ? `腾讯同日盘后报价与东财对照 ${quality.tencent_compared} 只，${quality.tencent_differences} 只不一致。` : '没有可用的腾讯同日盘后报价复核。';
  const sides = `新浪同日盘后单边与其日期历史表核对 ${quality.same_day_sides}/${quality.traded_count} 只；不以跨日响应补齐。`;
  const nonadditive = num(quality.side_amount_differences) ? `其中 ${quality.side_amount_differences} 只至少一档总额不等于两侧之和（容差 2 分），保留原字段，不由总额或净额倒推。` : '';
  return `资金为新浪口径，已与新浪原件对账，金额未独立核实。${quote}${cross}${sides}${nonadditive}`;
}

export function flowRetryPending(d: LegacyData, day: string) {
  return !!day && d.all("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='sina_flow_session'").length > 0 &&
    d.all('SELECT 1 FROM sina_flow_session WHERE trade_date=? AND (completed=0 OR retry_for IS NOT NULL)',[day],'资金重试状态').length > 0;
}

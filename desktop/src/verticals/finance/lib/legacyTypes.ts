/**
 * 前后端冻结技术契约（docs/fe-be-contract.md v1.0）第 0~5 节全部 TypeScript 类型定义。
 *
 * 单位约定：
 * - 无特殊后缀金额字段：人民币元（number | null）
 * - `_yi` 后缀金额字段：亿元（number | null）
 * - 百分比字段：百分点数（如 +1.25 表示 +1.25%，54.3 表示 54.3%）
 * - 任何缺失/未披露/历史不适用字段均为 null，前端渲染为 "—"。
 */

/* ==================== 0. 全局元信息 ==================== */

export interface LegacyMetricMeta {
  value: number | null;
  state: string;
  revision: number;
  observed_at?: string | null;
  source?: string;
  source_url?: string | null;
  source_refs?: unknown[];
  last_attempt?: { at?: string | null; day?: string | null; state?: string | null; error?: string | null };
  retained_since?: string | null;
  previous_value?: number | null;
  previous_observed_at?: string | null;
  companions?: Record<string, string | null>;
}

export interface LegacyMeta {
  available: boolean;
  db_latest_day: string | null;
  requested_date: string | null;
  resolved_date: string | null;
  is_historical: boolean;
  sync_last_ok_at: string | null;
  gaps: string[];
}

export type MarketFilter = "ALL" | "SSE" | "SZSE" | "BSE";

/* ==================== 1. market_sync（M1） ==================== */

export type SyncScope = "market_close" | "post_disclosure" | "all" | "range";
export type SyncStorageMode = "compact" | "full";
export interface SyncPrefs {
  years: number;
  storage: SyncStorageMode;
}

export interface SyncTaskSummary {
  id: string;
  label: string;
  status: "ok" | "failed" | "skipped" | "running";
  started_at: string | null;
  finished_at: string | null;
  exit_code: number | null;
  summary: string;
}

export interface TableCoverage {
  table: string;
  label: string;
  min_date: string | null;
  max_date: string | null;
  rows: number;
}

export interface MarketSyncStatus {
  available: boolean;
  legacy_root: string;
  sqlite_exists: boolean;
  unlocks_exists: boolean;
  python_exists: boolean;
  db_latest_day: string | null;
  running: boolean;
  current_scope: SyncScope | null;
  last_run_at: string | null;
  last_ok_at: string | null;
  last_error: string | null;
  tasks: SyncTaskSummary[];
  coverage: TableCoverage[];
  gaps: string[];
  prefs?: SyncPrefs;
}

export interface MarketSyncTriggerResult {
  accepted: boolean;
  already_running: boolean;
  scope: SyncScope;
  message: string;
  status: MarketSyncStatus;
}

export interface MarketPrunePreview {
  mode: "keep_years" | "cold_stock_only";
  keep_years: number | null;
  cutoff_day: string | null;
  ma_buffer_day: string | null;
  latest_day: string | null;
  days_to_delete: number;
  total_rows_to_delete: number;
  table_counts: Record<string, number>;
  dated_names_files_to_delete: number;
  dated_names_bytes: number;
  current_db_bytes: number;
  estimated_reclaim_bytes: number;
  skipped_days: Record<string, string[]>;
  has_deletable_data: boolean;
}

export interface MarketPruneResult {
  mode: "keep_years" | "cold_stock_only";
  keep_years: number | null;
  before_bytes: number;
  after_bytes: number;
  reclaimed_bytes: number;
  cutoff_day: string | null;
  ma_buffer_day: string | null;
  deleted_days: number;
  deleted_rows_by_table: Record<string, number>;
  deleted_dated_names: number;
  skipped_days?: Record<string, string[]>;
  vacuumed: boolean;
}

export interface MarketPruneApplyResponse {
  accepted: boolean;
  result: MarketPruneResult;
  status: MarketSyncStatus;
}

/* ==================== 2. daily_review_legacy（M2） ==================== */

export interface LegacyIndexSnapshot {
  code: string;
  name: string;
  exchange: "ALL" | "SSE" | "SZSE" | "BSE";
  close: number | null;
  prev_close: number | null;
  open: number | null;
  high: number | null;
  low: number | null;
  change_pct: number | null;
  intraday: {
    day_change_pct: number | null;
    overnight_gap_pct: number | null;
    open_to_close_pct: number | null;
    amplitude_pct: number | null;
    close_pos_pct: number | null;
    drawdown_20d_pct: number | null;
  };
}

export interface MarketCompareRow {
  market: "SSE" | "SZSE" | "BSE";
  label: string;
  up_ratio_pct: number | null;
  rep_index_code: string;
  rep_index_name: string;
  rep_index_pct: number | null;
  turnover: number | null;
  turnover_chg: number | null;
  turnover_chg_pct: number | null;
  turnover_share_pct: number | null;
  listed_count: number | null;
  comparable_count: number | null;
  up_count: number | null;
  down_count: number | null;
  flat_count: number | null;
}

export interface StockDistRow {
  scope: "SSE" | "SZSE" | "HS_ALL";
  label: string;
  covered: number | null;
  median_pct: number | null;
  above3_count: number | null;
  above3_pct: number | null;
  below3_count: number | null;
  below3_pct: number | null;
}

export interface LegacyIndexTrendRow {
  code: string;
  name: string;
  close: number | null;
  change_pct: number | null;
  r5: number | null;
  r20: number | null;
  r60: number | null;
  r250: number | null;
  ytd: number | null;
  off_high_pct: number | null;
  ma20: number | null;
  ma60: number | null;
  ma250: number | null;
  above_ma20: boolean | null;
  above_ma60: boolean | null;
  above_ma250: boolean | null;
}

export interface LegacyHistoryIndustryFlow {
  industry: string;
  stock_count: number;
  total_net: number | null;
  large_net: number | null;
  amount: number | null;
  ew_day_pct: number | null;
}

export interface LegacyHistoryTurnoverStock {
  symbol: string;
  name: string | null;
  amount: number;
  return_pct: number | null;
  industry: string | null;
}

export interface LegacyHistoryFlows {
  available: boolean;
  source: "stock_archive";
  amount_source: "sina_moneyflow";
  return_source: "eastmoney_change_rate" | "verified_daily_bars";
  stocks: number;
  industries: number;
  unclassified: number;
  unclassified_amount: number | null;
  amount: number | null;
  classified_amount: number | null;
  turnover: number | null;
  amount_coverage_pct: number | null;
  classified_coverage_pct: number | null;
  valid_scopes: string[];
  buckets: { key: number; label: string; count: number | null }[];
  bucket_covered: number;
  bucket_unknown: number;
  bucket_scope: "ALL" | "SSE" | "SZSE" | "BSE";
  bucket_sample: number;
  bucket_exclusive: boolean;
  limit_pool_scope: string | null;
  limit_pool_available: boolean;
  net_inflow: LegacyHistoryIndustryFlow[];
  net_outflow: LegacyHistoryIndustryFlow[];
  turnover_top: LegacyHistoryTurnoverStock[];
  note: string | null;
}

export interface StyleCompareRow {
  key: "HS300" | "CSI1000" | "SPREAD";
  label: string;
  day_pct: number | null;
  cum_5d_pct: number | null;
}

export interface IndustryPerfItem {
  industry: string;
  stock_count: number | null;
  ew_day_pct: number | null;
  ew_5d_pct: number | null;
  excess_5d_pct: number | null;
  turnover_share_pct: number | null;
  turnover_share_chg_pp: number | null;
}

export interface ConnectChannelRow {
  channel: "SH_NORTH" | "SZ_NORTH" | "SH_SOUTH" | "SZ_SOUTH";
  label: string;
  currency: "CNY" | "HKD";
  turnover: number | null;
  buy: number | null;
  sell: number | null;
  net: number | null;
  buy_sell_status: "available" | "not_disclosed" | "missing";
}

export type EventSlotKey =
  | "prev_earliest_today"
  | "pre_open"
  | "intraday"
  | "post_close"
  | "closed_day"
  | "other_reaction"
  | "unverified";

export interface DailyEventItem {
  event_id: number;
  title: string;
  category: string;
  issuer: string;
  published_local_date: string;
  published_at_utc: string | null;
  effective_date: string | null;
  reaction_date: string | null;
  reaction_phase: string;
  summary: string;
  source_url: string | null;
}

export interface DailyEventSlotGroup {
  slot: EventSlotKey;
  label: string;
  items: DailyEventItem[];
}

export interface DailyReviewLegacyResponse {
  meta: LegacyMeta;
  market: MarketFilter;
  calendar_nav: {
    min_date: string | null;
    max_date: string | null;
    prev_date: string | null;
    next_date: string | null;
  };
  kpi: {
    flow_note?: string | null;
    turnover: number | null;
    turnover_chg: number | null;
    turnover_chg_pct: number | null;
    turnover_ma20: number | null;
    turnover_ma20_ratio: number | null;
    total_cap: number | null;
    float_cap: number | null;
    turnover_rate_pct: number | null;
    large_net: number | null;
    large_net_ratio_pct: number | null;
    total_net: number | null;
    total_net_ratio_pct: number | null;
    median_pct: number | null;
    above3_pct: number | null;
    below3_pct: number | null;
    style_spread_1d_pp: number | null;
    style_spread_5d_pp: number | null;
  };
  indices: LegacyIndexSnapshot[];
  market_compare: MarketCompareRow[];
  stock_dist: {
    source?: "official" | "stock_archive" | null;
    counts_source?: "official" | "stock_archive" | null;
    return_source?: "eastmoney_change_rate" | "verified_daily_bars" | null;
    amount_source?: "sina_moneyflow" | null;
    rows: StockDistRow[];
    note: string | null;
  };
  style_compare: {
    rows: StyleCompareRow[];
    note: string | null;
  };
  trend_indices: {
    rows: LegacyIndexTrendRow[];
    note: string | null;
  };
  margin_history?: {
    date: string | null;
    scopes: number;
    buy: number | null;
    repay: number | null;
    net: number | null;
    /** 全市场两融余额(元);与三所融资净买入分开归档 */
    balance: number | null;
    financing: number | null;
    short: number | null;
    financingBuy: number | null;
    floatPct: number | null;
    chg5: number | null;
    chg20: number | null;
    netBuy5: number | null;
    series: { date: string; balance: number | null; netBuy: number | null }[];
    status: "observed" | "partial" | "missing";
    market: "CN";
    market_label: string;
    unit: "CNY";
    source: string;
    source_label: string;
    source_url: string | null;
    source_window: [string, string] | null;
    fetched_at: string | null;
    as_of: string | null;
    missing: string[];
    missing_days: number;
    coverage: { archived: number; expected: number };
    metric_states?: Record<string, string>;
    metrics?: Record<string, LegacyMetricMeta>;
    retained_metrics?: string[];
    errors?: Record<string, string>;
    value_revision?: number | null;
    last_attempt_at?: string | null;
    /** 逐字段最终采用的来源；仅同日完整三所合计或可信全国事实。 */
    flow_sources?: Record<"buy" | "repay" | "net", "exchanges" | "national" | "retained_national" | "conflict" | "missing">;
    flow_coverage?: Record<"buy" | "repay" | "net", number>;
    flow_note?: string;
    net_note?: string;
    note: string;
  };
  valuation_history?: {
    date: string | null;
    /** 中证官网总股本口径;peCalc/dyCalc 是计算用股本口径,不混用 */
    pe: number | null;
    dy: number | null;
    peCalc: number | null;
    dyCalc: number | null;
    pe_fallback?: number | null;
    dy_fallback?: number | null;
    valuation_caliber?: "csindex_xls" | "csindex_perf_fallback" | null;
    y10: number | null;
    y10Date: string | null;
    ey: number | null;
    dySpread: number | null;
    eySpread: number | null;
    series: {
      date: string;
      pe: number | null;
      dy: number | null;
      y10: number | null;
      pe_fallback?: number | null;
      dy_fallback?: number | null;
      valuation_caliber?: "csindex_xls" | "csindex_perf_fallback" | null;
    }[];
    status: "observed" | "partial" | "missing";
    market: "CN";
    market_label: string;
    index_code: string;
    index_name: string;
    unit_pe: string;
    unit_yield: string;
    source: string;
    source_label: string;
    source_url: string | null;
    source_window: [string, string] | null;
    fetched_at: string | null;
    as_of: string | null;
    revision: number | null;
    missing: string[];
    missing_days: number;
    coverage: { archived: number; expected: number };
    metric_states?: Record<string, string>;
    metrics?: Record<string, LegacyMetricMeta>;
    retained_metrics?: string[];
    errors?: Record<string, string>;
    value_revision?: number | null;
    last_attempt_at?: string | null;
    note: string;
  };
  history_flows: LegacyHistoryFlows;
  public_history?: {
    day: string;
    pools: {
      provider: "BaoStock" | "Dabanke";
      limit_up: number;
      limit_down: number;
      broken: number;
      highest_board: number | null;
      first_base: number | null;
      first_promoted: number | null;
      listed_match: number | null;
      multi_board_count?: number | null;
      yesterday_size?: number | null;
      returned_size?: number | null;
      mean_return_pct?: number | null;
      median_return_pct?: number | null;
      deep_loss5?: number | null;
    }[];
    coverage: {active: number; matched: number; absent: number; differences: number; empty_trades: number} | null;
  } | null;
  shortline_history: {
    available: boolean;
    date: string | null;
    limit_up: number | null;
    limit_down: number | null;
    broken: number | null;
    broken_rate: number | null;
    highest_board: number | null;
    boards: { board: number; count: number }[];
    boards_complete?: boolean;
    promotion_base: number | null;
    promotion_promoted: number | null;
    promotion_rate: number | null;
    money_effect_sample: number | null;
    money_effect_avg_ret: number | null;
    money_effect_median_ret: number | null;
    deep_loss5: number | null;
    dragon_rows: number | null;
    dragon_stocks: number | null;
    dragon_detail_pointer: string | null;
    dragon_detail_available: boolean;
    sources?: Record<string, unknown>[];
    fetched_at: string | null;
    note: string;
  };
  industry_perf: {
    day_top: IndustryPerfItem[];
    day_bottom: IndustryPerfItem[];
    cum5_top: IndustryPerfItem[];
    cum5_bottom: IndustryPerfItem[];
    top_turnover_industry: IndustryPerfItem | null;
    note: string | null;
  };
  connect: {
    rows: ConnectChannelRow[];
    note: string | null;
  };
  events: {
    calendar_day_count: number;
    calendar_top3: {
      event_key: string;
      title: string;
      country: string;
      topic: string;
      time: string | null;
      status: string;
      url: string | null;
    }[];
    slots: DailyEventSlotGroup[];
  };
}

/* ==================== 3. market_trends（M2） ==================== */

export type TrendInterval = "auto" | "day" | "week" | "month";
export type ResolvedInterval = "day" | "week" | "month";
export type TurnoverScope = "ALL_A" | "HS_A" | "EXCHANGE_TOTAL" | "EXCHANGE_A";

export interface TrendBar {
  date: string;
  start_date: string;
  end_date: string;
  open: number | null;
  high: number | null;
  low: number | null;
  close: number | null;
  prev_close: number | null;
  change_pct: number | null;
  ma5: number | null;
  ma10: number | null;
  ma20: number | null;
  ma60: number | null;
  turnover: number | null;
  turnover_ma20: number | null;
  up_ratio_pct: number | null;
  up_ratio_ma5: number | null;
}

export interface TrendEventMarker {
  date: string;
  reaction_date: string;
  count: number;
  titles: string[];
  categories: string[];
}

export interface MarketTrendsResponse {
  meta: LegacyMeta;
  index: { code: string; name: string; source: "sqlite" | "live_endpoint" };
  market: MarketFilter;
  requested_interval: TrendInterval;
  resolved_interval: ResolvedInterval;
  turnover_scope: TurnoverScope;
  date_bounds: { min_date: string | null; max_date: string | null };
  bars: TrendBar[];
  overlays: {
    connect?: {
      dates: string[];
      north_turnover: (number | null)[];
      north_net: (number | null)[];
      south_turnover: (number | null)[];
      south_net: (number | null)[];
    };
    flow?: {
      dates: string[];
      large_net: (number | null)[];
      total_net: (number | null)[];
    };
    mcap?: {
      dates: string[];
      total_cap: (number | null)[];
      index_base100: (number | null)[];
      mcap_base100: (number | null)[];
      corr_60d: (number | null)[];
    };
    events?: TrendEventMarker[];
  };
}

/* ==================== 4. money_flow（M3） ==================== */

export type FlowSignal = "net" | "gross_in" | "margin_buy";
export type FlowHorizon = "same_day" | "next_day";

export interface FlowTierRow {
  tier: "super" | "large" | "small" | "retail";
  label: string;
  net: number | null;
  inflow: number | null;
  outflow: number | null;
  amount: number | null;
}

export interface FlowMarketRow {
  market: MarketFilter;
  label: string;
  large_net: number | null;
  total_net: number | null;
  index_name: string;
  index_pct: number | null;
  margin_buy: number | null;
  margin_net: number | null;
  margin_date: string | null;
}

export interface FlowSectorRow {
  dimension: "board" | "industry";
  name: string;
  stock_count: number;
  traded_count: number;
  large_net: number | null;
  total_net: number | null;
  amount: number | null;
  intensity_1d_pct: number | null;
  intensity_5d_pct: number | null;
  large_net_5d: number | null;
  buy_coverage_pct: number | null;
  top3_share_pct: number | null;
  excess_5d_pct: number | null;
  up_ratio_pct: number | null;
}

export interface IndustryDrilldown {
  industry: string;
  kpis: {
    large_net_5d: number | null;
    intensity_5d_pct: number | null;
    avg_buy_coverage_pct: number | null;
    excess_5d_pct: number | null;
  };
  series_5d: {
    date: string;
    large_net: number | null;
    buy_coverage_pct: number | null;
    up_ratio_pct: number | null;
  }[];
  top_buy: {
    symbol: string;
    name: string | null;
    large_net: number | null;
    return_pct: number | null;
    amount: number | null;
  }[];
  top_sell: {
    symbol: string;
    name: string | null;
    large_net: number | null;
    return_pct: number | null;
    amount: number | null;
  }[];
}

export interface MoneyFlowResponse {
  latest_detail_date?: string | null;
  latest_flow_date: string | null;
  meta: LegacyMeta;
  market: MarketFilter;
  calendar_nav: {
    min_date: string | null;
    max_date: string | null;
    prev_date: string | null;
    next_date: string | null;
  };
  plain_summary: {
    headline: string;
    bullets: string[];
    source_note?: string | null;
    caliber_note: string;
  };
  kpis: {
    large_net: number | null;
    total_net: number | null;
    margin_net: number | null;
    margin_date: string | null;
    index_name: string;
    index_pct: number | null;
    streak_days: number;
    large_ratio_pct: number | null;
  };
  trend_20d: {
    date: string;
    large_net: number | null;
    total_net: number | null;
    index_pct: number | null;
  }[];
  tiers: {
    rows: FlowTierRow[];
    gross_coverage_note: string;
  };
  markets: FlowMarketRow[];
  connect_trend: {
    dates: string[];
    north_turnover: (number | null)[];
    north_net: (number | null)[];
    south_turnover: (number | null)[];
    south_net: (number | null)[];
    latest_rows: ConnectChannelRow[];
    live_supplement_note: string | null;
  };
  boards: FlowSectorRow[];
  industries: FlowSectorRow[];
  drilldown: IndustryDrilldown | null;
  correlation: {
    signal: FlowSignal;
    horizon: FlowHorizon;
    benchmarks: {
      code: string;
      name: string;
      n: number;
      pearson_r: number | null;
    }[];
    scatter_benchmark: { code: string; name: string };
    points: {
      date: string;
      x_yi: number;
      y_pct: number;
      is_selected: boolean;
    }[];
  };
}

/* ==================== 5. macro_calendar（M4） ==================== */

export interface MacroCalendarRevision {
  observed: string;
  known_day: string;
  source: string;
  summary: string;
}

export interface MacroCalendarItem {
  event_key: string;
  event_group: string;
  date: string | null;
  time: string | null;
  title: string;
  country: string;
  topic: string;
  kind: string;
  issuer: string;
  status: string;
  industries: string[];
  facts: string[];
  english_notes: string[];
  impact: string | null;
  next: string | null;
  source: string;
  url: string | null;
  available_from: string | null;
  revisions: MacroCalendarRevision[];
}

export interface MacroCalendarResponse {
  meta: LegacyMeta;
  month: string;
  pit_day: string | null;
  calendar_meta: {
    as_of: string | null;
    checked_at: string | null;
    policy_history: string | null;
  };
  unlock_banner: {
    month: string;
    amount_yi: number | null;
    is_forecast: boolean;
    snapshot_date: string | null;
    note: string | null;
  };
  filters: {
    countries: string[];
    topics: string[];
    industries: string[];
  };
  month_days: Record<string, MacroCalendarItem[]>;
  upcoming_7d: MacroCalendarItem[];
  upcoming_30d: MacroCalendarItem[];
  tbd_items: MacroCalendarItem[];
  coverage: {
    source: string;
    checked: string | null;
    count: number;
    note: string;
  }[];
}

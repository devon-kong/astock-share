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

export type SyncScope = "market_close" | "post_disclosure" | "all";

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
}

export interface MarketSyncTriggerResult {
  accepted: boolean;
  already_running: boolean;
  scope: SyncScope;
  message: string;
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
    rows: StockDistRow[];
    note: string | null;
  };
  style_compare: {
    rows: StyleCompareRow[];
    note: string | null;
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

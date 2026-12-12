# Vibe AStock 优化改造 — 前后端技术对接契约（冻结版 v1.0）

> 本文档由统筹管理员在派发前后端开发 Agent 前冻结，作为 `orchestrator/`（后端）与 `desktop/`（前端）的**唯一接口事实源**。
> - 后端目录边界：`orchestrator/src/finance/legacy/*`、`orchestrator/src/finance/register_tasks.ts`、`orchestrator/src/finance/schedule.ts`、`orchestrator/test/legacy_views.test.ts`
> - 前端目录边界：`desktop/src/verticals/finance/*`
> - 禁止任一方私自重命名接口路径、查询参数或响应字段；如联调阶段必须微调，须同步更新本文档与两端类型。

---

## 0. 全局约定

1. **挂载方式**：全部新增接口使用 `registerView()` 注册。除 `agent_snapshot` 外，前端通过 `backend.ts` 的 `call("/view/<id>...")` 访问（Vite 注入 `.local/api.token` 并以 `Via` 标记代理请求）。`agent_snapshot` 只接受本机直连，不经过前端代理。
2. **金额与百分比单位**：
   - `market.sqlite` 与 `calendar-unlocks.json` 中的原始金额按各自币种以**分（minor）**存储。
   - **后端统一转换**：
     - 凡字段名无特殊后缀的金额字段（如 `turnover`, `total_cap`, `float_cap`, `net`, `super_net`, `large_net`, `buy`, `sell`, `margin_buy`, `margin_net`），单位为**元（`number | null`）**（`minor / 100`）；默认人民币，南向互联互通金额为港元、不作汇率换算。
     - 后缀为 `_yi` 的金额字段（如 `unlock_banner.amount_yi`）已转换为**亿元**（`minor / 1e10`），前端直接显示，不再除以 `1e8`。
   - **百分比字段**（如 `change_pct`, `up_ratio`, `turnover_rate`, `median_pct`, `excess_5d_pct`, `intensity_pct`, `coverage_pct`, `top3_share_pct`）：统一为**百分点数**（例：`+1.25` 表示 `+1.25%`，`54.3` 表示 `54.3%`）。
3. **空值与降级**：
   - 任何缺失、未披露、历史不适用字段一律返回 `null`，**严禁以 `0` 顶替**。
   - `daily_review_legacy`、`market_trends`、`money_flow`、`macro_calendar` 携带统一 `meta: LegacyMeta`；`market_sync` 和 `agent_snapshot` 的外层遵循各自的专用结构：
     ```ts
     export interface LegacyMeta {
       available: boolean;           // legacy 数据库是否可读
       db_latest_day: string | null; // market.sqlite 最新交易日 YYYY-MM-DD
       requested_date: string | null;
       resolved_date: string | null; // 实际落到的交易日 YYYY-MM-DD
       is_historical: boolean;       // 每日复盘按显式请求日早于上海今天；其他视图按 resolved_date 早于最新交易日
       sync_last_ok_at: string | null;
       gaps: string[];               // 降级或数据缺口提示
     }
     ```
4. **客观合规口径**：所有面向小白的白话摘要与提示仅陈述统计事实与口径定义，不得含涨跌预测、买卖建议或推荐评级。
5. **参考实现位置**：市场档案默认位于私有数据根下的 `market/data/`，采集代码与建表文件在项目 `stock_market/`；使用与迁移见 [本机 Agent 手册](local-agent.md)。

---

## 1. 视图 1：`market_sync`（M1）

### `GET /view/market_sync`
返回历史库可用性、各表覆盖范围与增量同步任务状态。

同步状态中的 `review_quality` 单独报告目标日缺口、待披露和历史积压。失败时保留其他已核验子项。见[检查规则](review-quality.md)。

页面轮询使用 `?coverage=0`，此时 `coverage` 为空数组，可省去大表覆盖统计。省略参数时返回完整覆盖统计。最新视图的刷新通过 `POST /view/market_sync` 启动 `market_close`；资金流向页选定历史日时，刷新会携带 `flow_date` 补取该日逐股资金；每日复盘的历史日刷新重读已归档数据。同步分项完成后，页面重读已发布的归档。

```ts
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
```

### `POST /view/market_sync`
Request body: `{ scope?: "market_close" | "post_disclosure" | "all", flow_date?: string }`（默认 `"all"`）。
Response:
```ts
export interface MarketSyncTriggerResult {
  accepted: boolean;        // false 表示已有任务运行中（互斥锁生效）
  already_running: boolean;
  scope: SyncScope;
  message: string;
  status: MarketSyncStatus;
}
```

---

## 2. 视图 2：`daily_review_legacy`（M2）

### `GET /view/daily_review_legacy?date=YYYY-MM-DD&market=ALL|SSE|SZSE|BSE`
- `date` 可省略（默认 `db_latest_day`，保留实时页契约），显式上海今天亦为实时页；显式早于上海今天的日期为历史态，即使该日仍是库尾。若非交易日或归档滞后，回退至最近 `<= date` 的已归档交易日，原请求保留，按解析日逐模块取数；在 `meta.gaps` 说明。未来日期返回 400。
- `market` 默认 `ALL`。

```ts
export type MarketFilter = "ALL" | "SSE" | "SZSE" | "BSE";

export interface LegacyIndexSnapshot {
  code: string;                 // "399317" | "000001.SH" | "399001.SZ" | "399106.SZ" | "899050.BJ"
  name: string;                 // 国证A指 / 上证综指 / 深证成指 / 深证综指 / 北证50
  exchange: "ALL" | "SSE" | "SZSE" | "BSE";
  close: number | null;
  prev_close: number | null;
  open: number | null;
  high: number | null;
  low: number | null;
  change_pct: number | null;
  intraday: {
    day_change_pct: number | null;       // 日涨跌 %
    overnight_gap_pct: number | null;    // 隔夜跳空 (open/prev_close - 1)*100
    open_to_close_pct: number | null;    // 开盘至收盘 (close/open - 1)*100
    amplitude_pct: number | null;        // 振幅 (high-low)/prev_close*100
    close_pos_pct: number | null;        // 收盘区间位置 (close-low)/(high-low)*100
    drawdown_20d_pct: number | null;     // 距近20日高点回撤 (close/max20_high - 1)*100
  };
}

export interface MarketCompareRow {
  market: "SSE" | "SZSE" | "BSE";
  label: string;                // 沪市A股 / 深市A股 / 北交所
  up_ratio_pct: number | null;  // 上涨占比 % (up / comparable * 100)
  rep_index_code: string;
  rep_index_name: string;
  rep_index_pct: number | null;
  turnover: number | null;      // 元
  turnover_chg: number | null;  // 较前日增减元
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
  label: string;                // 沪市A股 / 深市A股 / 沪深合计
  covered: number | null;
  median_pct: number | null;
  above3_count: number | null;
  above3_pct: number | null;
  below3_count: number | null;
  below3_pct: number | null;
}

export interface StyleCompareRow {
  key: "HS300" | "CSI1000" | "SPREAD";
  label: string;                // 沪深300 / 中证1000 / 300 减 1000（百分点）
  day_pct: number | null;
  cum_5d_pct: number | null;
}

export interface IndustryPerfItem {
  industry: string;
  stock_count: number | null;
  ew_day_pct: number | null;       // 当日等权涨跌幅 %
  ew_5d_pct: number | null;        // 近5日等权累计 %
  excess_5d_pct: number | null;    // 近5日较国证A指超额(百分点)
  turnover_share_pct: number | null;
  turnover_share_chg_pp: number | null; // 成交份额较前日变化(百分点)
}

export interface ConnectChannelRow {
  channel: "SH_NORTH" | "SZ_NORTH" | "SH_SOUTH" | "SZ_SOUTH";
  label: string;
  currency: "CNY" | "HKD";
  turnover: number | null;      // 元/港元
  buy: number | null;
  sell: number | null;
  net: number | null;
  buy_sell_status: "available" | "not_disclosed" | "missing";
}

export type EventSlotKey =
  | "prev_earliest_today"   // 此前发布·本日最早可反应
  | "pre_open"              // 当日盘前
  | "intraday"              // 当日盘中
  | "post_close"            // 当日盘后
  | "closed_day"            // 休市日发布
  | "other_reaction"        // 其他可反应日
  | "unverified";           // 待核实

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

export interface LegacyIndexTrendRow {
  code: string; name: string;
  close: number | null; change_pct: number | null;
  r5: number | null; r20: number | null; r60: number | null; r250: number | null;
  ytd: number | null; off_high_pct: number | null;
  ma20: number | null; ma60: number | null; ma250: number | null;
  above_ma20: boolean | null; above_ma60: boolean | null; above_ma250: boolean | null;
}

export interface LegacyHistoryFlows {
  available: boolean;
  source: "stock_archive";
  amount_source: "sina_moneyflow";            // 四档金额/净额：新浪
  return_source: "eastmoney_change_rate";     // 兼容字段。主源为东财 CHANGE_RATE，历史补证见 valuation_snapshot_id
  stocks: number; industries: number; unclassified: number;
  unclassified_amount: number | null;         // 未分类/空行业金额；不进具名行业排名
  amount: number | null;              // 逐股四档成交额合计（元，含未分类）
  classified_amount: number | null;   // 具名行业合计（元）
  turnover: number | null;           // 所选市场官方成交额（元）
  amount_coverage_pct: number | null;// 逐股合计 / 官方成交额；可 >100，不据此调整
  classified_coverage_pct: number | null; // 具名行业合计 / 官方成交额
  valid_scopes: string[];             // 当日涨跌幅审计通过、可用的 scope
  buckets: { key: number; label: string; count: number | null }[]; // 保留 23 键；11/-11 及无样本时为 null，前端只展示 21 档，独立池另列
  bucket_covered: number;             // 可计算涨跌幅档的股票数
  bucket_unknown: number;             // 缺审计/空涨跌幅的股票数
  limit_pool_available: boolean;      // 独立涨停/跌停池是否可用；不表示已与 21 档互斥去重
  bucket_scope: "ALL" | "SSE" | "SZSE" | "BSE";
  bucket_sample: number;              // 本口径参与分档的股票数
  bucket_exclusive: boolean;          // 保留字段；当前恒为 false，21 档不与独立池宣称互斥
  limit_pool_scope: "ALL_A" | null;   // 只有全 A 才应用全国池
  net_inflow: { industry: string; stock_count: number; total_net: number | null;
    large_net: number | null; amount: number | null; ew_day_pct: number | null }[];
  net_outflow: { industry: string; stock_count: number; total_net: number | null;
    large_net: number | null; amount: number | null; ew_day_pct: number | null }[];
  turnover_top: { symbol: string; name: string | null; amount: number;
    return_pct: number | null; industry: string | null }[]; // 未分类股票保留在榜内，industry=null
  note: string | null;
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
    turnover: number | null;            // 元（按 market 口径）
    turnover_chg: number | null;        // 较前日增减元
    turnover_chg_pct: number | null;
    turnover_ma20: number | null;       // 前20日均额（元）
    turnover_ma20_ratio: number | null; // 倍数，如 1.15
    total_cap: number | null;           // 总市值（元）
    float_cap: number | null;           // 流通市值（元）
    turnover_rate_pct: number | null;   // 成交额 / 流通市值 * 100
    large_net: number | null;           // 大单(超大单+大单)净流入（元）
    large_net_ratio_pct: number | null; // 大单净流入占成交额 %
    total_net: number | null;           // 全单净流入（元）
    total_net_ratio_pct: number | null;
    median_pct: number | null;          // 沪深个股中位数 %
    above3_pct: number | null;
    below3_pct: number | null;
    style_spread_1d_pp: number | null;  // 沪深300 - 中证1000 当日百分点
    style_spread_5d_pp: number | null;  // 沪深300 - 中证1000 近5日百分点
  };
  indices: LegacyIndexSnapshot[];
  market_compare: MarketCompareRow[];
  stock_dist: {
    // source 指中位数/±3% 的来源；counts_source 指涨跌家数来源。两者可不同：
    // 2026-12-09 的中位数来自收盘补充归档，涨跌家数来自已审计逐股归档。
    // stock_archive 的涨跌幅优先用东财 CHANGE_RATE，历史缺项需用同期名册、独立日线和交易状态核对。金额来自新浪。
    source: "official" | "stock_archive" | null;
    counts_source: "official" | "stock_archive" | null;
    return_source: "eastmoney_change_rate" | null;
    amount_source: "sina_moneyflow" | null;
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
  margin_history: {
    date: string | null;
    scopes: number;                  // 正确且唯一的 SSE/SZSE/BSE 行数，最多 3；逐字段有效数见 flow_coverage
    buy: number | null;              // 融资买入（元）
    repay: number | null;            // 融资偿还（元）
    net: number | null;              // 融资净买入（元）；与余额分开，不一致时不展示
    balance: number | null;          // 全市场（沪深京）两融余额（元），东财 RPTA_RZRQ_LSHJ
    financing: number | null;        // 融资余额（元）
    short: number | null;            // 融券余额（元）
    financingBuy: number | null;     // 与 buy 同一最终口径（元），非未经核对的全国原始值
    floatPct: number | null;         // 融资余额占流通市值（%）
    chg5: number | null;             // 与 5 个交易日前余额的差（元），只按交易日
    chg20: number | null;            // 与 20 个交易日前余额的差（元），只按交易日
    netBuy5: number | null;          // 近 5 个交易日融资净买入合计（元），缺一天即 null
    series: { date: string; balance: number | null; netBuy: number | null }[]; // 近 60 个交易日，缺日为 null
    status: "observed" | "partial" | "missing";
    market: "CN"; market_label: string; unit: "CNY";
    source: string; source_label: string; source_url: string | null;
    source_window: [string, string] | null; // 最近有效归档所记的滚动数据源窗口；不由所选日的旧记录推断
    fetched_at: string | null; as_of: string | null;
    missing: string[]; missing_days: number;
    coverage: { archived: number; expected: number };
    // 同日同指标保留:state=observed 本次成功;retained 本次失败/缺行,
    // value 沿用同一交易日上次成功值;last_attempt 记错误与尝试日。
    metric_states?: Record<string, string>;
    metrics?: Record<string, {
      value: number | null; state: string; revision: number;
      observed_at?: string | null; source?: string; source_url?: string | null;
      source_refs?: unknown[];
      last_attempt?: { at?: string | null; day?: string | null; state?: string | null; error?: string | null };
      retained_since?: string | null; previous_value?: number | null; previous_observed_at?: string | null;
      companions?: Record<string, string | null>;
    }>;
    retained_metrics?: string[];     // 本次失败/缺行、沿用上次同日值的指标
    errors?: Record<string, string>;
    value_revision?: number | null;  // 指标值最大修订号;不会因采集失败递增
    last_attempt_at?: string | null;
    flow_sources: Record<"buy" | "repay" | "net", "exchanges" | "national" | "retained_national" | "conflict" | "missing">;
    flow_coverage: Record<"buy" | "repay" | "net", number>; // 三所正确、唯一、有效字段数；重复/未知所拒绝合计
    flow_note: string;               // 每字段披露范围、最终来源和缺口；序列与单日用同一裁决规则
    net_note: string;                // 主卡净买入精简说明
    note: string;                    // 缺日/窗口边界/retained/源内校验说明
  };
  valuation_history: {
    date: string | null;
    pe: number | null;               // 中证 000300 总股本口径 P/E1
    dy: number | null;               // 总股本口径 D/P1（%）
    peCalc: number | null;           // 计算用股本口径 P/E2；不与总股本混用
    dyCalc: number | null;           // 计算用股本口径 D/P2（%）
    y10: number | null;              // 同日中债国债 10Y（%）
    y10Date: string | null;
    ey: number | null;               // 1 / PE (%)
    dySpread: number | null;         // 股息率 - 10Y（百分点）
    eySpread: number | null;         // 盈利收益率 - 10Y（百分点）
    series: { date: string; pe: number | null; dy: number | null; y10: number | null }[];
    status: "observed" | "partial" | "missing";
    market: "CN"; market_label: string; index_code: string; index_name: string;
    unit_pe: string; unit_yield: string;
    source: string; source_label: string; source_url: string | null;
    source_window: [string, string] | null;
    fetched_at: string | null; as_of: string | null; revision: number | null;
    missing: string[]; missing_days: number;
    coverage: { archived: number; expected: number };
    // 与 margin_history 相同的 per-metric 保留结构;treasury_10y_percent
    // retained 时 y10 仍是同日上次成功值,PE 等独立指标照常更新。
    metric_states?: Record<string, string>;
    metrics?: Record<string, {
      value: number | null; state: string; revision: number;
      observed_at?: string | null; source?: string; source_url?: string | null;
      source_refs?: unknown[];
      last_attempt?: { at?: string | null; day?: string | null; state?: string | null; error?: string | null };
      retained_since?: string | null; previous_value?: number | null; previous_observed_at?: string | null;
      companions?: Record<string, string | null>;
    }>;
    retained_metrics?: string[];
    errors?: Record<string, string>;
    value_revision?: number | null;
    last_attempt_at?: string | null;
    note: string;                    // 文件窗口/缺日/未披露/retained 说明
  };
  history_flows: LegacyHistoryFlows;
  shortline_history: {
    available: boolean;
    date: string | null;
    limit_up: number | null; limit_down: number | null;
    broken: number | null; broken_rate: number | null;
    highest_board: number | null;
    boards: { board: number; count: number }[];
    boards_complete?: boolean; // 连板分布与同日涨停计数一致才可推导多板数
    promotion_base: number | null; promotion_promoted: number | null; promotion_rate: number | null;
    money_effect_sample: number | null; money_effect_avg_ret: number | null; money_effect_median_ret: number | null; deep_loss5: number | null;
    dragon_rows: number | null; dragon_stocks: number | null;
    dragon_detail_pointer: string | null;  // 同日原始行指针，不复制明细
    dragon_detail_available: boolean;
    sources?: Record<string, unknown>[]; // 同日压缩事实来源、快照与原件指针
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
```

---

## 3. 视图 3：`market_trends`（M2）

历史短线事实（2026-12-10 起）：`shortline_history` 从 `vra_review_close(kind='shortline_facts')` 读取按日压缩事实，只含涨跌停/炸板/最高板/连板分布/1进2/赚钱效应（平均与中位分列）/龙虎榜条数，保留原始快照引用，不保存全量池；无该行时 `available=false`，不得把 0 当事实。分所请求一律 `available=false`，全国池不混入分所。`history_flows.buckets` 的 21 档来自同日东财 CHANGE_RATE；全 A 时 21 档保持真实收益档，涨停/跌停作为独立池另列（不扣减、不宣称互斥）；分所只展示本所 21 档，独立池留空。`review_facts` 在收盘保存入口自动调用，同日合并保留旧字段，错日/缺源不覆盖。

历史缺口恢复规则以实际归档为准。对**已过去的交易日**，只有精确到 `trade_date × scope_id` 的 `sina_flow_quality` 审计行、且该 scope 的归档非空涨跌幅数量与 `traded_count` 在 0.5% 首日上市容差内一致时，才用逐股归档补该 scope 的涨跌家数/中位数。一个日期的一所审计不能放行另一所或整窗；行业等权必须同一天沪深两所都通过，5 日窗口逐日检查，不足即空。单日结构已有行业榜但前序缺日时，可用连续五个交易日的双所已核逐股归档独立计算五日复合收益，保留单日榜和成交份额。上海今天的实时读数不把当日归档当作东财当日分所家数，保留缺口。`trend_indices` 只读 SQLite 指数日线归档（5 个指数）；`history_flows` 只对历史交易日返回。未来日期、早于归档起点的日期返回 400。

每日复盘另用 `POST /view/review_dashboard` 加载页面数据包，请求体含 `action: "load"`、可选的 `mode: "live"` 和 `refresh: true`。交易日北京时间 15:35 之后可复用同日收盘快照，此时响应额外返回 `close_saved_at`。当日收盘包龙虎榜未完成时允许回读截止时间内同日较晚且已验证的完整披露，保留原包及其保存时间。盘中沿用当期取数，显式刷新重新请求。15:40 的收盘摘要复用同一份取数结果，在本机只保留最近一个收盘数据包。历史交易日的查询由 `daily_review_legacy` 处理。收盘事实逐块校验同日、完整状态；缺龙虎榜不阻断涨停池，缺涨停池不阻断已披露龙虎榜。常规收盘/披露同步重放本机已收盘快照，并在最近 30 自然日窗口每轮优先尝试库尾及轮转一个待补日，以已注册的同日端点补缺，失败记录在同步任务摘要，后续继续轮转。

资金页可通过 `GET /view/review_dashboard?date=YYYY-MM-DD` 读取当天收盘包里的行业资金块。所有证据日期必须与请求一致，否则返回 `null`。行业净额按提供方口径单独展示，四档净额和历史行业序列仍从 SQLite 读取。

### `GET /view/market_trends`
Query Params:
- `index`: `"399317" | "000001.SH" | "399001.SZ" | "399106.SZ" | "899050.BJ" | "000300" | "000905" | "000852" | "399006" | "000688"`（默认 `"399317"`）
- `market`: `"ALL" | "SSE" | "SZSE" | "BSE"`（默认 `"ALL"`，控制上涨占比、市值、资金流口径）
- `interval`: `"auto" | "day" | "week" | "month"`（默认 `"auto"`：日线超过 260 根切周线，超过 1200 根切月线）
- `from`: `YYYY-MM-DD`（可选）
- `range=all` 读取归档交易日历覆盖的完整区间；未给 `from` 或 `range` 时默认最近 250 个交易日。各指数的可用起点取决于自己的记录。周线和月线的同一根 K 线可含多个反应日，每个反应日保留所有事件标题。
- `to`: `YYYY-MM-DD`（可选）
- `turnover_scope`: `"ALL_A" | "HS_A" | "EXCHANGE_TOTAL" | "EXCHANGE_A"`（默认 `"ALL_A"`）
- `overlays`: 逗号分隔，如 `"connect,flow,mcap,events"`（可选，默认空）

```ts
export type TrendInterval = "auto" | "day" | "week" | "month";
export type ResolvedInterval = "day" | "week" | "month";
export type TurnoverScope = "ALL_A" | "HS_A" | "EXCHANGE_TOTAL" | "EXCHANGE_A";

export interface TrendBar {
  date: string;           // 该周期结束日 YYYY-MM-DD（日线即当日）
  start_date: string;     // 该周期起始日（供周/月下钻到日线使用）
  end_date: string;       // 该周期结束日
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
  turnover: number | null;       // 元
  turnover_ma20: number | null;  // 元
  up_ratio_pct: number | null;   // %
  up_ratio_ma5: number | null;   // %
}

export interface TrendEventMarker {
  date: string;           // 对齐到对应 bar 的 date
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
      north_turnover: (number | null)[]; // 元
      north_net: (number | null)[];      // 元（2024-08-19 后未披露为 null）
      south_turnover: (number | null)[]; // 港元
      south_net: (number | null)[];      // 港元
    };
    flow?: {
      dates: string[];
      large_net: (number | null)[];      // 大单(超大+大)净流入 元
      total_net: (number | null)[];      // 全单净流入 元
    };
    mcap?: {
      dates: string[];
      total_cap: (number | null)[];      // 总市值 元
      index_base100: (number | null)[];  // 起点 100 指数序列
      mcap_base100: (number | null)[];   // 起点 100 市值序列
      corr_60d: (number | null)[];       // 60日滚动相关系数 (-1~1)
    };
    events?: TrendEventMarker[];
  };
}
```

---

## 4. 视图 4：`money_flow`（M3）

### `GET /view/money_flow?date=YYYY-MM-DD&market=ALL|SSE|SZSE|BSE&industry=&signal=net|gross_in|margin_buy&horizon=same_day|next_day`

```ts
export type FlowSignal = "net" | "gross_in" | "margin_buy";
export type FlowHorizon = "same_day" | "next_day";

export interface FlowTierRow {
  tier: "super" | "large" | "small" | "retail";
  label: string;          // 超大单 / 大单 / 小单 / 散单
  net: number | null;     // 元
  inflow: number | null;  // 元（未全覆盖时 null）
  outflow: number | null; // 元
  amount: number | null;  // 元
}

export interface FlowMarketRow {
  market: MarketFilter;
  label: string;          // 全市场 / 沪市 / 深市 / 北交所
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
  large_net: number | null;          // 当日大单(超大+大)净额 元
  total_net: number | null;          // 当日全单净额 元
  amount: number | null;             // 当日成交额 元
  intensity_1d_pct: number | null;   // 当日大单强度 % (large_net / amount * 100)
  intensity_5d_pct: number | null;   // 近5日大单强度 %
  large_net_5d: number | null;       // 近5日大单累计净额 元
  buy_coverage_pct: number | null;   // 买盘覆盖率 %（大单净流入个股占比）
  top3_share_pct: number | null;     // 前三集中度 %（净流入前3股占行业净流入绝对值占比）
  excess_5d_pct: number | null;      // 近5日等权较国证A指超额(百分点)
  up_ratio_pct: number | null;       // 当日行业上涨占比 %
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
  latest_detail_date?: string | null; // 截至所选日的完整明细归档日
  latest_flow_date: string | null; // 当前市场口径下，截至所选交易日最近一次有四档大单净额的日期
  meta: LegacyMeta;
  market: MarketFilter;
  calendar_nav: {
    min_date: string | null;
    max_date: string | null;
    prev_date: string | null;
    next_date: string | null;
  };
  plain_summary: {
    headline: string;       // 客观事实主句
    bullets: string[];      // 2-3 条纯事实白话
    caliber_note: string;   // 口径声明（含非投资建议）
  };
  kpis: {
    large_net: number | null;
    total_net: number | null;
    margin_net: number | null;
    margin_date: string | null;
    index_name: string;
    index_pct: number | null;
    streak_days: number;    // 连续大单净流入(>0)或净流出(<0)天数
    large_ratio_pct: number | null; // 大单净流入占全市场成交额 %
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
      x_yi: number;          // 资金信号（亿元）
      y_pct: number;         // 对应指数涨跌幅 %
      is_selected: boolean;
    }[];
  };
}
```

---

## 5. 视图 5：`macro_calendar`（M4）

### `GET /view/macro_calendar?month=YYYY-MM&country=&topic=&industry=&pit_day=YYYY-MM-DD&mode=month|upcoming`

```ts
export interface MacroCalendarRevision {
  observed: string;
  known_day: string;
  source: string;
  summary: string;
}

export interface MacroCalendarItem {
  event_key: string;
  event_group: string;
  date: string | null;          // YYYY-MM-DD，待定为 null
  time: string | null;          // 北京时间 HH:MM
  title: string;
  country: string;
  topic: string;
  kind: string;
  issuer: string;
  status: string;               // 已公布 / 已排期 / 待定 ...
  industries: string[];
  facts: string[];              // 中文/原文要点
  english_notes: string[];      // 抽取的英文原文（如有，供前端折叠）
  impact: string | null;
  next: string | null;
  source: string;
  url: string | null;
  available_from: string | null;
  revisions: MacroCalendarRevision[];
}

export interface MacroCalendarResponse {
  meta: LegacyMeta;
  month: string;                // YYYY-MM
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
  month_days: Record<string, MacroCalendarItem[]>; // date -> items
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
```

---

## 6. 视图 6：`agent_snapshot`（M5.1 / M5.2A）

### `GET /view/agent_snapshot?scope=all|daily_review|trends|money_flow|calendar|portfolio|sync&date=&market=&month=`
- 严格只读（**不提供 `act` 写动作**），依赖 API 层本机回环 + `.local/api.token` Bearer 鉴权。
- 复用上述 5 个只读函数 + `ledgerList` / `holdingsView` / `journalView` / `notifyOverview` / 研报索引（只读）。

```ts
export interface AgentSnapshotResponse {
  schema_version: 1;
  generated_at: string;
  read_only: true;
  scope: string;
  sync?: MarketSyncStatus;
  daily_review?: DailyReviewLegacyResponse;
  trends?: MarketTrendsResponse;
  money_flow?: MoneyFlowResponse;
  calendar?: MacroCalendarResponse;
  portfolio?: {
    watchlist: unknown[];
    holdings: unknown;
    journal: unknown;
    notes: unknown[];
    reports: unknown[];
    inbox: unknown;
    gaps: string[];
  };
}
```

当行业归档缺少前序数据时，收盘同步可分别补存交易所指数风格、沪深个股涨跌分布和新浪市场分档汇总。补充表按日期和指标类型读取，仅在对应原归档缺失时使用。资金明细按当日挂牌名录、当时已公布的行业分类及有日期的新浪逐股记录归档；其中金额/净额来自新浪，逐股涨跌幅由同日 `RPT_VALUEANALYSIS_DET.CHANGE_RATE` 写入，是独立日行情而非新浪报价。行业合计、上市板块和个股下钻使用同一份明细；空行业和字符串“未分类”不进入具名行业排名/覆盖分子，但保留在个股成交额榜。历史日期缺少收盘留存的单边买卖额时保留空值。新浪资金表报价与东财收盘价的差异随资金读数展示（仅价格对照，不改变涨跌幅来源）。

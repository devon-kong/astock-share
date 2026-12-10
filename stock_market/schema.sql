-- 初版逻辑表结构。日期使用 YYYY-MM-DD，采集时间使用带时区的 ISO 8601。
-- 沪深京股票金额以人民币分存储，互联互通金额以原披露币种的分存储。
-- 原始文件和原单位用于复核。换算不增加数据源原有的有效位数。
PRAGMA foreign_keys = ON;

CREATE TABLE source_snapshot (
    snapshot_id INTEGER PRIMARY KEY,
    provider TEXT NOT NULL,
    source_url TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    raw_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    UNIQUE (source_url, sha256)
);

-- 日历编码分别对应交易所或具体通道，如 SSE、BSE、SH_NORTH、SH_SOUTH。
CREATE TABLE calendar_day (
    calendar_code TEXT NOT NULL,
    day TEXT NOT NULL,
    session TEXT NOT NULL CHECK (session IN ('full','half','closed','not_launched')),
    reason TEXT,
    snapshot_id INTEGER NOT NULL REFERENCES source_snapshot,
    PRIMARY KEY (calendar_code, day)
);

-- 每个范围有独立标识，如 SSE_STOCK_TOTAL、SSE_A、SZSE_SME_A。
CREATE TABLE market_scope (
    scope_id TEXT PRIMARY KEY NOT NULL,
    exchange TEXT NOT NULL CHECK (exchange IN ('SSE','SZSE','BSE')),
    label TEXT NOT NULL,
    scope_type TEXT NOT NULL CHECK (scope_type IN ('exchange_stocks','a_shares','board')),
    valid_from TEXT NOT NULL,
    valid_to TEXT,
    definition TEXT NOT NULL,
    CHECK (valid_to IS NULL OR valid_to >= valid_from)
);

-- 每行一个指标。总市值和成交额即使来自两份不同的报表，也可分别追溯。
CREATE TABLE market_daily (
    scope_id TEXT NOT NULL REFERENCES market_scope,
    trade_date TEXT NOT NULL,
    metric TEXT NOT NULL CHECK (metric IN (
        'turnover','total_cap','float_cap','listed_count',
        'up_count','down_count','flat_count','suspended_count','unclassified_count'
    )),
    value INTEGER CHECK (value IS NULL OR (typeof(value) = 'integer' AND value >= 0)),
    status TEXT NOT NULL CHECK (status IN ('observed','reconstructed','missing','not_disclosed')),
    snapshot_id INTEGER REFERENCES source_snapshot,
    method_note TEXT,
    PRIMARY KEY (scope_id, trade_date, metric),
    CHECK ((status IN ('observed','reconstructed')) = (value IS NOT NULL)),
    CHECK (value IS NULL OR snapshot_id IS NOT NULL),
    CHECK (status <> 'reconstructed' OR method_note IS NOT NULL)
);

CREATE TABLE index_definition (
    index_id TEXT PRIMARY KEY NOT NULL,
    name TEXT NOT NULL,
    exchange TEXT NOT NULL CHECK (exchange IN ('SSE','SZSE','BSE')),
    official_history_from TEXT NOT NULL,
    publication_from TEXT NOT NULL,
    methodology_url TEXT NOT NULL
);

CREATE TABLE index_daily (
    index_id TEXT NOT NULL REFERENCES index_definition,
    trade_date TEXT NOT NULL,
    open_points REAL, high_points REAL, low_points REAL,
    close_points REAL NOT NULL CHECK (close_points > 0),
    previous_close_points REAL,
    history_type TEXT NOT NULL CHECK (history_type IN ('published','official_backfill')),
    snapshot_id INTEGER NOT NULL REFERENCES source_snapshot,
    PRIMARY KEY (index_id, trade_date),
    CHECK (high_points IS NULL OR high_points >= close_points),
    CHECK (low_points IS NULL OR low_points <= close_points)
);

-- 成交合计可能包含 ETF。保留产品范围，按原披露币种核对后再汇总。
CREATE TABLE connect_daily (
    channel TEXT NOT NULL CHECK (channel IN ('SH_NORTH','SZ_NORTH','SH_SOUTH','SZ_SOUTH')),
    trade_date TEXT NOT NULL,
    product_scope TEXT NOT NULL CHECK (product_scope IN ('channel_total','stock_only','etf_only')),
    currency TEXT NOT NULL CHECK (currency IN ('CNY','HKD')),
    buy_minor INTEGER CHECK (buy_minor >= 0 AND typeof(buy_minor) IN ('integer','null')),
    sell_minor INTEGER CHECK (sell_minor >= 0 AND typeof(sell_minor) IN ('integer','null')),
    turnover_minor INTEGER CHECK (turnover_minor >= 0 AND typeof(turnover_minor) IN ('integer','null')),
    buy_sell_status TEXT NOT NULL CHECK (buy_sell_status IN ('available','not_disclosed','missing')),
    snapshot_id INTEGER NOT NULL REFERENCES source_snapshot,
    PRIMARY KEY (channel, trade_date, product_scope, currency),
    CHECK ((buy_sell_status = 'available' AND buy_minor IS NOT NULL AND sell_minor IS NOT NULL)
        OR (buy_sell_status <> 'available' AND buy_minor IS NULL AND sell_minor IS NULL))
);

CREATE VIEW connect_daily_analysis AS
SELECT c.*, buy_minor - sell_minor AS net_buy_minor
FROM connect_daily AS c;

-- 公告日期总是来自原文或有出处的首发记录。有准确时刻时另存 UTC 时间戳。
CREATE TABLE market_event (
    event_id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    issuer TEXT NOT NULL,
    published_local_date TEXT NOT NULL,
    published_timezone TEXT NOT NULL,
    published_at_utc TEXT,
    effective_date TEXT,
    summary TEXT NOT NULL,
    snapshot_id INTEGER NOT NULL REFERENCES source_snapshot,
    UNIQUE (issuer, title, published_local_date)
);

-- 一个事件可影响多市场，同一交易日可有多个事件。
CREATE TABLE event_market (
    event_id INTEGER NOT NULL REFERENCES market_event,
    calendar_code TEXT NOT NULL,
    reaction_date TEXT,
    reaction_phase TEXT NOT NULL CHECK (reaction_phase IN ('open','intraday','uncertain')),
    PRIMARY KEY (event_id, calendar_code),
    FOREIGN KEY (calendar_code, reaction_date) REFERENCES calendar_day (calendar_code, day),
    CHECK (reaction_date IS NOT NULL OR reaction_phase = 'uncertain')
);

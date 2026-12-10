-- Incremental writer tables (DDL only; no archived rows).
CREATE TABLE benchmark_close_daily (
            benchmark_code TEXT NOT NULL, trade_date TEXT NOT NULL,
            close_points REAL NOT NULL CHECK (close_points>0),
            snapshot_id INTEGER NOT NULL REFERENCES source_snapshot(snapshot_id),
            PRIMARY KEY (benchmark_code,trade_date));
CREATE TABLE stock_money_flow_daily (
        symbol TEXT NOT NULL,trade_date TEXT NOT NULL,scope_id TEXT NOT NULL,board TEXT NOT NULL,
        industry TEXT NOT NULL, snapshot_id INTEGER NOT NULL REFERENCES source_snapshot,
        close_snapshot_id INTEGER REFERENCES source_snapshot, net_minor INTEGER,super_net_minor INTEGER,large_net_minor INTEGER,small_net_minor INTEGER,retail_net_minor INTEGER,super_amount_minor INTEGER,large_amount_minor INTEGER,small_amount_minor INTEGER,retail_amount_minor INTEGER,super_in_minor INTEGER,large_in_minor INTEGER,small_in_minor INTEGER,retail_in_minor INTEGER,super_out_minor INTEGER,large_out_minor INTEGER,small_out_minor INTEGER,retail_out_minor INTEGER, return_pct REAL, rank_snapshot_id INTEGER REFERENCES source_snapshot, rank_in_minor INTEGER, rank_out_minor INTEGER,
        PRIMARY KEY(symbol,trade_date)) WITHOUT ROWID;
CREATE TABLE market_money_flow_daily (trade_date TEXT,dimension TEXT,scope_id TEXT,stock_count INTEGER,traded_count INTEGER,net_minor INTEGER,super_net_minor INTEGER,large_net_minor INTEGER,small_net_minor INTEGER,retail_net_minor INTEGER,super_amount_minor INTEGER,large_amount_minor INTEGER,small_amount_minor INTEGER,retail_amount_minor INTEGER,super_in_minor INTEGER,large_in_minor INTEGER,small_in_minor INTEGER,retail_in_minor INTEGER,super_out_minor INTEGER,large_out_minor INTEGER,small_out_minor INTEGER,retail_out_minor INTEGER, gross_in_minor INTEGER, gross_out_minor INTEGER,PRIMARY KEY(trade_date,dimension,scope_id)) WITHOUT ROWID;
CREATE TABLE margin_flow_daily (scope_id TEXT,trade_date TEXT,
        buy_minor INTEGER NOT NULL,repay_minor INTEGER NOT NULL,net_minor INTEGER NOT NULL,
        snapshot_id INTEGER NOT NULL REFERENCES source_snapshot,PRIMARY KEY(scope_id,trade_date),
        CHECK(buy_minor-repay_minor=net_minor)) WITHOUT ROWID;
CREATE TABLE event_calendar_revision (
    event_key TEXT NOT NULL, observed TEXT NOT NULL, known_day TEXT NOT NULL,
    source TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(event_key, observed)
);
CREATE TABLE event_calendar_check (
    source TEXT PRIMARY KEY, checked TEXT, attempted TEXT NOT NULL, note TEXT NOT NULL
);
CREATE TABLE event_calendar_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE event_calendar_entry (
    event_key TEXT PRIMARY KEY, event_group TEXT NOT NULL, calendar_date TEXT, kind TEXT NOT NULL,
    issuer TEXT NOT NULL, content TEXT NOT NULL
);
CREATE TABLE vra_review_close (trade_date TEXT, kind TEXT, payload TEXT, PRIMARY KEY(trade_date,kind)) WITHOUT ROWID;
CREATE TABLE vra_stock_flow (
            trade_date TEXT, symbol TEXT, scope_id TEXT, board TEXT, industry TEXT,
            net_minor INTEGER, super_net_minor INTEGER, large_net_minor INTEGER,
            super_amount_minor INTEGER, large_amount_minor INTEGER, small_amount_minor INTEGER,
            retail_amount_minor INTEGER, return_pct REAL, PRIMARY KEY(trade_date,symbol)) WITHOUT ROWID;
CREATE INDEX stock_flow_date ON stock_money_flow_daily(trade_date);
CREATE INDEX event_calendar_entry_by_day ON event_calendar_entry(calendar_date);

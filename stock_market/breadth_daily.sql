CREATE VIEW IF NOT EXISTS market_breadth_daily AS
WITH venue AS (
    SELECT c.day AS trade_date, s.scope_id,
           max(CASE m.metric WHEN 'listed_count' THEN value END) AS listed_count,
           max(CASE m.metric WHEN 'up_count' THEN value END) AS up_count,
           max(CASE m.metric WHEN 'down_count' THEN value END) AS down_count,
           max(CASE m.metric WHEN 'flat_count' THEN value END) AS flat_count
    FROM market_scope s
    JOIN calendar_day c ON c.calendar_code=s.exchange AND c.session IN ('full','half')
        AND c.day>=s.valid_from AND (s.valid_to IS NULL OR c.day<=s.valid_to)
    LEFT JOIN market_daily m ON m.scope_id=s.scope_id AND m.trade_date=c.day
        AND m.metric IN ('listed_count','up_count','down_count','flat_count')
    WHERE s.scope_id IN ('SSE_A','SZSE_A','BSE_TOTAL')
    GROUP BY c.day,s.scope_id
), checked AS (
    SELECT *, CASE WHEN up_count+down_count+flat_count<=listed_count
                   THEN up_count+down_count+flat_count END AS comparable_count
    FROM venue
), scopes(scope_id) AS (VALUES ('SHSZ_A'),('ALL_A')), totals AS (
    SELECT v.trade_date,s.scope_id,
           CASE WHEN count(listed_count)=count(*) THEN sum(listed_count) END AS listed_count,
           CASE WHEN count(comparable_count)=count(*) THEN sum(up_count) END AS up_count,
           CASE WHEN count(comparable_count)=count(*) THEN sum(down_count) END AS down_count,
           CASE WHEN count(comparable_count)=count(*) THEN sum(flat_count) END AS flat_count,
           CASE WHEN count(comparable_count)=count(*) THEN sum(comparable_count) END AS comparable_count
    FROM checked v JOIN scopes s ON s.scope_id='ALL_A' OR v.scope_id<>'BSE_TOTAL'
    GROUP BY v.trade_date,s.scope_id
), series AS (
    SELECT * FROM checked UNION ALL SELECT * FROM totals
)
SELECT *, 1.0*up_count/nullif(comparable_count,0) AS up_ratio FROM series;

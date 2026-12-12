# 每日复盘历史态:两融余额与沪深300估值逐日归档

历史复盘页不再从实时端点补两融余额/沪深300估值,而是读本机 SQLite 的
`vra_review_close` 小型按日事实。页面、下方图表/表的数值和 Agent 复盘摘要
共用同一份事实,切换日期只读库,不逐请求联网。

## 事实种类与来源

| kind | 内容 | 来源 | 单位/口径 | 源实际窗口 |
|------|------|------|-----------|-------------|
| `margin_balance` | 全市场两融余额、融资余额、融券余额、融资买入、融资净买入、融资余额占流通市值 | 东方财富数据中心 `RPTA_RZRQ_LSHJ` | 元、`%`，T 日通常在 T+1 披露 | 近期一页，历史固定日期范围后分页，每页最多 250 日 |
| `index_valuation` | 沪深300 `pe_total` / `pe_calculation` / `dividend_yield_total_percent` / `dividend_yield_calculation_percent` | 中证指数官网 `000300indicator.xls` | 倍、`%`，总股本与计算用股本分列 | 当前文件约最近 20 个交易日，可重放有字节证据的历史 XLS |
| `index_valuation` | `treasury_10y_percent` | 中债国债收益率曲线 | `%`，按日期匹配中债国债 10 年档 | 单独按不超过 92 个自然日分段，与中证文件窗口无关 |

- **净买入与余额分开**：每个买入/偿还/净买入字段独立要求当日适用交易所
  各唯一一行且有效数完整，才合计（分先求和再转换元；合法的 0 是有效数）。缺所、重复、未知所、
  部分字段均不将部分金额冒充全国。买入/净买入若三所不完整，允许回退可信同日东财全国事实，
  沿用值单标；偿还无全国事实则留空。三所完整且同日全国本次观测矛盾（容差 1 元）时留空；
  若全国仅沿用旧值，优先三所本日完整披露。`flow_sources`、`flow_coverage`、`flow_note`
  与 `net_note` 明示最终口径；序列、近 5 日和单日使用同一个规则，冲突/缺日不凑合计。
- **分所融资历史**：`RPTA_WEB_RZRQ_LSSH` 的分所买入、偿还和净买入以分存入
  `margin_flow_daily`，逐行验证买入减偿还等于净买入。北交所于
  [2023-02-13 启动融资融券](https://www.bse.cn/important_news/200015060.html)，此前的分所合计只要求沪深。
  首日该源仅提供北交所买入实值，存入 `margin_flow_partial`，其余两字段仍空。
- **交易日精确匹配**:回补时先读 SQLite `calendar_day`(SSE full/half),源里出现的
  周末/节假日/日历外日期不写事实。差值(`chg5`/`chg20`/`netBuy5`)按交易日数组计算,
  不用自然日,也不拿邻近日补缺日。
- **部分来源成功**:估值有行、10Y 缺日时,事实 `status=partial`。若此前没有该日
  10Y,则为 `null`;否则保留该日上次成功值并标 `retained`。不跨日匹配、不填 0。
- **未披露/超出窗口**:历史态返回 `null` 和 `note`(源窗口、缺日、T+1 未发布等),
  页面显示 `—`,不显示 0。
- **单源失败**:两融源或中证源一边失败时,另一边仍会落盘;国债源失败时估值照写、
  10Y 按上述同日保留规则处理。CLI 在 `errors` 里列出失败源并以退出码 2
  结束,正常同步任务会显示失败;不会因一个源挂了就把整段事实当成 0。

## 写入语义

- 指标值写入既有 `vra_review_close(trade_date,kind,payload)`。同一指标有经过验证的新版本时，
  `vra_disclosure_revision` 保留原值与来源。后到的旧原件、离线补缺的冲突和已观测值分别核对。
- 原件先按内容 SHA-256 归档于数据库旁 `raw/margin-valuation/raw/`，每字段绑定实际所在的分页、分段或
  XLS。分所报告通过 `source_snapshot` 引用公共原件仓库。历史 XLS 若从 Wayback 找回，
  原件记录官网 URL、归档 URL 和 CDX 摘要，GZIP 传输件也保留。
- 数据库沿用 WAL。写入 `BEGIN IMMEDIATE`, `busy_timeout` 默认 5 s;按日提交。
  逐指标状态和来源引用会增加少量 JSON 体积(隔离真实同步 270 条约 1.67 MB),
  不复制原始 XLS/JSON/HTML 响应。
- **同日同指标保留**:本次采集失败/缺行时,不把已有的同日值改成 `null`。
  该指标 `state=retained`,`value` 保留上次成功值,`last_attempt` 记错误、尝试日
  和失败类型(`failed` / `missing_row`);旧 `observed_at` 和 `source_refs` 不动，
  本次缺行的原件引用单列于 `last_attempt`。真正源修订才让该指标 `revision+1`;PE 等独立指标照常更新,
  不因中债 10Y 失败被阻塞。
- **首次为空**:没有旧值又采集失败时,事实可写为 `value=null`、`state=failed`、
  `status=partial|missing`,并带 `errors`;页面显示 `—` 和错误,不显示 0。
- **恢复**:后续源成功,状态回到 `observed`,记 `recovered_metrics`;同值恢复
  不增加指标值修订号,更新状态、成功时间和本次来源引用。
- **内容去重**:同一天同 kind 的值、状态、错误、尝试日都相同不写;`source_window`
  / `source_rows` / URL / `fetched_at` 等元数据变化不伪装成值修订。成功重抓同值
  不因“今天又抓了一次”每天写库;失败/保留状态跨天最多每天写一次。
- 读取只查所选交易日及近 60 个交易日的事实/披露行；来源窗口独立读最新有效归档的
  元数据，不反序列化全库。沿用 `LegacyData.all` 的缓存/`data_version` 与数据库文件身份
  机制；按原始查询数组生命周期缓存解析，无跨 WAL 修订或换库的陈旧结果。
- **自动覆盖**：`sync --day` 查近期窗口的逐字段缺口。仅有 10Y 的估值行仍可补 PE 和股息率。
  同时为两融和中债各取一个旧区间。10Y 单独补档时保留中证指标的值、修订号和字段来源。
  同步返回各字段的 `missing_fields`，提交后从新连接重新读取。

## 命令

下例用源码安装的 `.venv/bin/python`;免安装包把同一命令的 `PY` 换成
`runtime/python/bin/python3`。

```bash
PY=.venv/bin/python

# 正常同步(首次安装/手动/每日 08:30、18:30):自动补缺,日常回看 10 天
$PY -m stock_market.margin_valuation --db .local/market/data/market.sqlite \
  sync --day 2026-12-10 --lookback 10

# 显式区间回补(幂等,可复跑;只写传入的库)
$PY -m stock_market.margin_valuation --db .local/market/data/market.sqlite \
  backfill --start 2026-11-13 --end 2026-12-10

# 检查某日两条事实
$PY -m stock_market.margin_valuation --db .local/market/data/market.sqlite \
  inspect --day 2026-12-08

# 独立原件核对(原始 JSON/XLS/HTML ↔ 隔离库 ↔ HTTP)
$PY scripts/verify-margin-valuation.py \
  --db .local/.../market.sqlite --raw-dir .local/.../evidence/raw \
  --http-dir .local/.../evidence --dates 2026-11-27,2026-12-08,2026-12-09

# 固定日期范围及审计时点，从只读库逐字段生成明细
$PY scripts/audit-margin-valuation.py --db .local/.../market.sqlite \
  --start 2014-12-01 --end 2026-12-11 --as-of 2026-12-11T21:07:00+08:00 --out disclosure.csv

# 含分页、区间、日期、来源和 SHA-256 的本机清单，适用于离线回放
$PY scripts/replay-margin-valuation.py --db .local/.../market.sqlite \
  --manifest .local/.../originals.json --start 2014-12-01 --end 2026-12-11
$PY -m stock_market.margin_flow_history --db .local/.../market.sqlite \
  --manifest .local/.../venues-originals.json --start 2014-12-01 --end 2026-12-11
```

验收/测试必须显式传隔离库(`--db`)且设置 `VRA_MARKET_ROOT`;不要对正式库跑回补。

## 沪深300历史同口径来源复核

- 当前中证 XLS 带日期参数查询 2020 年仍返回近期相同文件。已重放本机早期 XLS 和 Wayback
  保存的三份官网传输原件。归档窗口为 2020-11-30 至 12-29、2025-05-26 至 06-20、
  2026-10-12 至 11-06；四列标题与近期 XLS 一致，逐日验收。现用和旧用官网路径在
  2014-12-01 至 2026-12-11 的 CDX 查询共找到这三份 HTTP 200 捕获。合计写入 61 个交易日，
  2025-06-02 按上交所端午休市公告排除。 [休市公告](https://www.sse.com.cn/disclosure/announcement/general/c/c_20250522_10779724.shtml)
- [官网历史行情接口](https://www.csindex.com.cn/csindex-home/perf/index-perf?indexCode=000300&startDate=20261208&endDate=20261211)
  样本覆盖 2020 年和 2026 年，提供 `peg` 一列。2026-12-11 为 13.02，官方 XLS
  P/E1 为 13.71，P/E2 为 15.02，历史行情接口没有两列股息率。
  [乐咕乐股沪深300](https://legulegu.com/stockdata/index-basic?indexCode=000300.SH) 单列年度报告与滚动净利润两种
  口径，未提供可与 P/E1、P/E2、D/P1、D/P2 四项逐日对齐的同口径原件。
- 用逐股数据复算仍缺每日有效成分、总股本、计算用股本和当日可见的利润、股利等完整时点输入。
  [沪深300编制方案](https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/indices/detail/files/zh_CN/000300_Index_Methodology_cn.pdf#page=4)
  明确调整股本随样本及股本结构变化。剩余日期保留待补项。后续有新原件时按同口径验证后重放。
- **独立口径历史回补（选项 B）**：在中证官网 XLS 未覆盖的历史日期，`stock_market.margin_valuation perf-backfill`
  直连零鉴权 `perf/index-perf` 采集 `000300`（价格指数与官方 `peg` 滚动市盈率）及 `H00300`（全收益指数），
  按滚动 1 年公式 `((H00300_t / H00300_{t-1y}) / (000300_t / 000300_{t-1y}) - 1) * 100` 计算 1 年全收益推导股息率，
  写入 `vra_review_close(kind='index_valuation')` 的独立字段 `pe_perf_ttm` 与 `dividend_yield_tri_1y_percent`，
  并记录来源 URL 与 SHA-256。**绝不覆盖或修改**官网 XLS 的 `pe_total` / `pe_calculation` / `dividend_yield_*` 字段；
  已有 `pe_total` 或 `pe_perf_ttm` 的交易日严格跳过（零重复请求）。前端在 XLS 缺失时展示 `pe_fallback` / `dy_fallback`
  并显式标注 `中证历史(PE-TTM/全收益股息) · 中债`。

短线按日回补的跳过判断不能只看核数(涨停/连板等):同一天后来补齐的
`dragon_rows`、`dragon_stocks`、`dragon_detail_available`、
`dragon_detail_pointer` 和 `sources[].raw_refs` 也是新信息,要允许更新;
重复同一份完整快照则仍不写。`stock_market/shortline_backfill.py` 的比较在
`review_facts.publish` 写事务中对合并后的同日内容执行。

## 页面边界

- 两融:全市场(沪深京),金额单位亿元;T 日数据 T+1,顶部卡与下方曲线同一事实。
- 沪深300:跨沪深两市指数,PE/股息率总股本口径,10Y 中债同日;缺国债时差值留空。
- 历史态缺日显示 `—` 和来源窗口说明;不会用今日实时端点或 AI 估计补数。

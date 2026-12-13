# 每日复盘数据完整性检查

在仓库根目录执行。检查器以 SQLite 只读事务读取事实和日历，原件只读，结果写入单独目录。默认检查全部登记的组。

```sh
python -m stock_market.review_quality \
  --db /path/to/market/data/market.sqlite \
  --start 2014-12-01 --end 2026-12-11 \
  --as-of 2026-12-12T20:00:00+08:00 \
  --out /path/to/before
```

可选 `--groups market_daily,index_valuation` 或 `--gaps-only`。仅检查某一组时仍会列出相关日历异常。只有休市日且日历完整的区间返回范围错误。当前日期不能晚于截止时间所在的北京时间日。历史检查和复验应显式传入相同的 `--as-of`。对于同一数据库的事后验收，截止时间须允许纳入要核对的回补捕获记录。由于历史快照的恢复规则因表而异，截止参数核对可见版本中的采集时间。它无法还原在随后写入中被覆盖的每个旧版本。

独立复制市场库及同级原件目录后可以离线运行。市场归档包含 `data/raw/`、`data/raw-objects.sqlite3` 及配套持久数据。如果一部分旧短线快照仍保存在用户数据根，可附加 `--shortline-root /path/to/user-root`，只在该根的短线快照、收盘包与对应原件目录解析已引用证据。归档根或原件缺失会出现在明细里。调用者可固定截止时间后重跑，并用 SQLite Backup API 生成包含已提交 WAL 的隔离库。

## 检查口径

| 组 | 基准与测试 |
|---|---|
| `calendar` | SSE、SZSE、BSE、XHKG 及四个互联互通通道。自然日连续性，交易所／通道有效期、归档原件 SHA256 和开闭市成员集合。仅依赖境内市场组时，静态通道的历史日历缺失独立由 `calendar`／`connect` 报告。 |
| `market_daily` | 交易所股票总计、A 股和各有效板块的成交额、总市值、流通市值、上市家数。逐字段确认来源链接，按上交所和北交所日报复算日期、口径和实值，按深交所日报的单位和金额重算，核对原件日期请求及哈希。金额为人民币分，家数为只。 |
| `breadth` | 各有效 A 股市场上涨、下跌、平盘、停牌、未分类计数。检查状态、列值和原件可读性，具体历史涨跌幅重算依赖行情。 |
| `index` | 官方沪深京指数日线、国证 A 指收盘及四个扩展指数 PIT 日线。北证 50 基准日只期待收盘，始于 2022-04-29 的后续回溯日继续检查开高低。点位采用发布单位。 |
| `connect` | 通道总成交额、买入、卖出。北向为人民币分，南向为港币分。北向买卖分项从 2024-08-19 起不适用。通道开闭市无明确证据时待核。 |
| `margin_flow` | 各交易所融资买入、偿还、净买入，人民币分。完整披露优先，逐所部分归档补缺行。北交所融资融券自 2023-02-13 开展。 |
| `margin_balance` | 全国两融六字段，从原件核对同日值，以及融资加融券的恒等式。金额人民币元、比例为百分数。 |
| `index_valuation` | PE 和股息率各两套股本口径，10Y 独立。按文件列、标识、哈希及原始业务日逐值核对，数值单位为倍或百分数。 |
| `shortline_facts` | 涨跌停、炸板、连板、晋级、昨日池、深跌和龙虎榜。检查可重读的同日原件、分布计数和比例。年度龙虎榜以全量分页索引、逐页哈希、逐日唯一记录数及股票去重数核对。零分母须有有效同日证据。 |
| `stock_flow` | 分市场逐股的净额、成交、买卖分档、涨跌幅及行业字段。以独立的同日原始名册核对挂牌分母，列出缺少和多余的股票代码。涨跌幅排除可证明的停牌和上市首日。无独立名册的历史日期仍列为待核。单只股票所有金额原表的逐日实值复算另走逐股对账。 |
| `market_flow` | 分所与全国聚合的户数、成交、资金净额和档位字段。未汇总或含空读数按字段报告。 |
| `derived` | 成交额窗口、换手率、两融余额变化、同日估值利差，以及经校验的 PIT 快照、逐股已核日线与同日行情归档所支持的个股分布、行业榜和指数风格。历史结构修复归档需要校验 PIT 版本、深交所逐股原件和分市场对账，5 日榜按连续交易日合并这些已核输入。前序交易日从目标范围前的日历取，缺少时报告依赖缺口。 |
| `events` | 读取已存公告及日期索引的条数，核对公告字段与原件。缺少外部历史全集时一律保留待核，即使本地确有记录。 |

披露时限按实际上线检查窗口登记。普通收盘组当天 16:00，互联互通、估值、龙虎榜和事件当天 18:30，两融为下一已知交易日 08:30。日历没有覆盖下一交易日时，以未标为休市的首个工作日作为复核时点。该时点是检测阈值。跨节假日运行应先加载覆盖节后开市日的日历。北证 50 基准日及北交所两融开通规则可核对交易所原文。 [北证 50 发布通知](https://www.bse.cn/important_news/200013826.html) · [北交所融资融券启动通知](https://www.bse.cn/important_news/200015060.html)

## 结果与复验

- `summary.json` 含规则版本、时间、范围、各组计数、最早未解决业务日、真实覆盖率和显式未覆盖项。到期数等于已核有效、有据不可得和未解决数之和。当前没有自动批准的不可得例外。
- `keys.csv` 的业务键为 `trade_date,scope,entity,metric,definition`。`value` 为 JSON 编码，合法数值 0、布尔 false 和缺值 null 可区分。核对失败时保留可用值、状态、原因、来源和快照编号，以便回放或复核。股票逐字段覆盖值是有值条数，列内另有零值条数和已核分母。逐代码的出入另有明细键。
- 退出码 `0` 表示选择范围内已到期的键全部通过，`1` 表示仍有缺口或基线退化，`2` 表示参数、数据库结构或输出错误。未到期及不适用单列，退出码 0 不代表未到期字段已披露。全组检查含事件历史全集待核项，完成目标批次时可指定该批次的组。
- 复验用同一范围、组和截止时点，并加 `--baseline /path/to/before --out /path/to/after`。基线和复验都要保留完整的 `keys.csv`。差集位于 `difference.csv`，列出恢复、已核值退化和已核实值变化，并保留新旧值与状态。观察到的实值变化即使来自公开修订也需要复核说明。
- 检查器不访问网络。股票名册、行业分类、科创 50 的非 SQLite 行情、旧版收盘包、分所原件冲突和读端行为还有未自动化的范围，见 `summary.json` 的 `not_checked`。验收公开读端须另取同日和历史两条入口并核对。

隔离回归：

```sh
python -m pytest -p no:cacheprovider -q stock_market/test_review_quality.py
```

## 互联互通日历重放

2014 至 2023 年的通道日历，以当年沪深港通公告和港交所年历的明确闭市标记复核。2014、2015 年的图示日历逐页核对图例，南向单向或南向半日的单元格证明对应北向休市。重放时用已人工核对的 PDF 页标题及 SHA256 固定图示版原件。新确认的开放日使用同日交易所成交报表，在同一事务补齐会话和数据。 [港交所 2014–2015 互联互通简报原件索引](https://www.hkex.com.hk/Mutual-Market/Stock-Connect/Reference-Materials/Newsletter?sc_lang=en) · [港交所 2022 年通道年历](https://www.hkex.com.hk/-/media/HKEX-Market/Mutual-Market/Stock-Connect/Reference-Materials/Trading-Hour%2C-Trading-and-Settlement-Calendar/2022-Calendar_pdf_e.pdf) · [港交所 2023 年通道交易日调整通知](https://www.hkex.com.hk/-/media/HKEX-Market/Services/Circulars-and-Notices/Participant-and-Members-Circulars/SEHK/2023/CT02623E.pdf)

在隔离市场根下复跑，`--originals` 指向已归档的 PDF、HTML、对应 `.url` 和人工确认图例所需的 `.json`。缺省为只读预览。PDF 读取需要用当前运行时安装 `pdfplumber`。检查器对写后的休市键同时校验投影摘要及交易所原件摘要。

```sh
VRA_MARKET_ROOT=/path/to/isolated-market python scripts/backfill-connect-calendar.py \
  --db /path/to/isolated-market/data/market.sqlite --originals /path/to/official-originals
VRA_MARKET_ROOT=/path/to/isolated-market python scripts/backfill-connect-calendar.py \
  --db /path/to/isolated-market/data/market.sqlite --originals /path/to/official-originals --apply
VRA_MARKET_ROOT=/path/to/isolated-market python -m stock_market.connect_close 2026-12-08
```

## 2015 年起的公开历史补档

历史回放只用免登录、无需积分和授权的公开原件。资金回放处理 2015 至 2024 年，2025 年起已有逐日采集，按现有对账入口修补。原件响应可包含区间外日期，业务事实按交易日筛选。新证据先在市场库副本重放，不用当前证券名单回填历史。保留既有更早的归档。

- 名册由 `free_roster` 从固定的未复权行情快照按挂牌期、换码日和行业披露日期生成。`free_roster_acquire` 与 `free_roster_extend` 补深圳逐股日报，`free_roster_tdx` 交叉检查沪市逐股成交集合、收盘价和交易所总成交额，`free_roster_industry` 读取已有协会公告。北交所按开市后日历和换码日处理。
- 新浪使用 `free_sina_queue`、`free_sina_capture`、`free_sina_stage` 分页、去重并留存响应。重放前运行 `python -m stock_market.free_sina_stage --root <采集目录> --calendar-db <市场库文件> --verify`，逐列核对原件、分页和代码映射。空页、零成交占位、分档方向不可得要分别记录。
- `python -m stock_market.free_flow --root <独立市场副本目录> --captures <采集目录> --roster <最终名册文件> --out <新建明细库路径>` 仅在副本上运行。所有开放交易所均须通过独立成交名单、全量覆盖（零缺行、零空成交、零停牌冲突）、分档自洽性及逐股日内区间硬核验（新浪 `trade` 须落在独立未复权日线 `[low, high]` 区间内，越界记为 `price_out_of_range` 并硬拦截发布）。日内区间内的新浪报价与独立收盘价差异保留为 `price_difference`，并在 `sina_flow_quality` 透明记录差异家数（与 2025–2026 实时库一致；逐股涨跌幅始终取独立名册，不以新浪报价作为收盘价）。沪深两市（`SSE_A`、`SZSE_A`）新浪分档成交额与对应的逐股成交总计和交易所日报偏差均须在 3% 以内（对齐 2025–2026 实时上限 2.69%）；北交所（`BSE_TOTAL`）在满足 100% 股票覆盖、日内区间和分档自洽性的前提下，于 `reconciliation` 与 `free_flow_coverage` 透明记录新浪观测额、交易所日报额和独立逐股成交额，不因北交所系统性正偏差拒发当日数据。严禁对新浪分档金额做任何放缩、改写或补算。整日存在硬异常时保留单股证据，不发布全国排名。同步器的短周期重试不吞入已由历史回放负责的日期。
- 查看 `market.sqlite` 内 `free_flow_coverage` 的日期、交易所、缺口计数、越界计数及三方成交额对比。相应明细文件 `data/free-history.sqlite` 的 `history` 记录交易状态（含 `matched`、`price_difference`、`price_out_of_range`、`suspended` 等）、收盘、来源、当时行业和原始分档。`observed_ranks` 及 `observed_industries` 只计算价格完全相符（`status='matched'`）的样本，不能当成完整市场。`page.sid` 对应同版本市场库的 `source_snapshot.snapshot_id`。历史分档无可验证单边值时保持 NULL，真实零与缺失分开验收。
- `free_pools`、`free_pools_dabanke`、`free_pools_export` 输出分来源的复算结果。`free_public.publish_pools` 用于将新的独立文件及摘要装入尚未装入该批次的副本。市场库 `free_pool_summary` 和 `data/free-pools.sqlite` 分别保存摘要与可追溯成员。BaoStock 沪深非 ST 日线不能还原全部特殊价格限制。打板客非 ST 短线池覆盖沪深京，跌停数包含 ST。两种来源均不覆盖东财 `shortline_facts`。
- `free_breadth` 对照深交所逐股快照或通达信收盘和独立逐股行情，只补缺失的宽度读数。遇交易所挂牌数与摘牌生效日错位，`delisting_evidence` 需核对已归档公告摘要、证券代码、生效日和相邻开市日完整代码集合。日报挂牌原值继续保留。

交付前应备份市场库、对象库、原件及相关状态。回放后逐日比较成交集合、净额、分档、行业及全国合计、既有事实未变和重复导入零新增。切换时同时保留两份明细库及其关联的原件，核对摘要。重启后另跑正式 SQL 和接口验收。全量检查的原始来源缺口仍应进入队列，独立样本不得关闭同日的原口径缺口。

## 精简存储模式（`compact`）与冷明细裁剪

- `stock_market.storage_compact` 提供紧凑表与 Tier 3 透明压缩：
  - `security_name_span`：将历史 `dated-names/*.json` 压缩为按 `(symbol, valid_from, valid_to)` 连续区间表，读端优先查表，缺失时无缝回退至 `dated-names/*.json`。
  - `sector_daily_stats`（v2）+ `sector_dict`：以整数 `market_scope_id` 与字典 `sector_id` 存储与 `money_flow.ts` 完全同口径的板块/行业日统计，并将行业大单买卖前 3 只压缩存入 `top_flows_blob`；`money_flow.ts` 与 `review_quality` 兼容 v1/v2 双读，缺失时回退 `stock_money_flow_daily`。
  - `vra_review_close` 透明压缩：长度 `>= 256` 字节的 JSON 载荷经 `payload_codec` 透明以 `ZLIB\x01` BLOB 存储，所有 Python/TS 读端统一解码并兼容历史纯文本行；存量库可通过 `python -m stock_market.storage_compact tier3-migrate --db <path> [--vacuum]` 幂等迁移。
- `prune_cold_stock_flow(db, keep_days=5)` 在裁剪早于最近 `keep_days` 个交易日的 `stock_money_flow_daily` 前，会逐日校验 `market_money_flow_daily(ALL_A)`、`sector_daily_stats`、`sina_flow_quality` 与 `vra_review_close(flow_day / history_flow_day)` 均已齐全；任一项缺失即拒绝裁剪该日。
- `review_quality` 识别精简聚合日：当某日 `stock_money_flow_daily` 已按策略裁剪且上述四类汇总/质量/收盘事实齐全时，不误报为 `missing_row`；需要单只个股历史明细时，经 `stock_market.ondemand_stock_flow` 按需拉取并仅作轻量 LRU/TTL 临时缓存。

# 公开行情 SQLite：兼容压缩与增量写入复测

## 决策

**兼容压缩与相同行免写两个候选均不默认启用，不切换现有市场库；本轮已实现的生产节省是 0（磁盘与写入均未因本轮改动减少）。** 新旧库都保持 `stock_money_flow_daily WITHOUT ROWID PRIMARY KEY(symbol,trade_date)` 和 `stock_flow_date(trade_date)`。日期优先的生产路径已撤掉：它只比原键 VACUUM 大 40 KiB，却把整行个股历史的 warm p95 从约 0.75 ms 拉到 2.03 ms。Parquet、PIT DuckDB、原始证据和个人数据均未改布局。

`stock_market/money_flow.py` 与 `f18a9c8` 逐字节相同，默认 CLI、服务与调度仍走原逐股写入。免写代码及测试只保存在 `scripts/market_layout_replay.py` 和隔离 benchmark 路径；须显式加 `--candidate-skip-unchanged` 才在第二份临时库启用。候选在临时库跳过相同行，仍处理变更、陈旧行、旧排行字段及独立证据确认的真实零成交停牌行，有相关触发器或表引用时退回删除后插入。`compact` 仍是显式离线工具，只生成新文件，不自动替换源库。

## 尺寸与性能

同一 Apple Silicon / APFS 工作机、同一截至 2026-12-09 的公开快照。逻辑文件大小：原库 **841,412,608 B**，同键 VACUUM **519,188,480 B**（少 **322,224,128 B，38.3%**）。逐股表从 694,706,176 B 至 383,733,760 B，日期索引从 69,312,512 B 至 61,911,040 B。不是 APFS clone 额外占用，也不是永久增长率。

- 21 轮交错读测试的 warm p95（原库 → 压缩）：单股整行历史 0.554 → 0.565 ms，日排名 8.134 → 6.189 ms，多日行业 438.707 → 401.815 ms；查询计划相同。服务函数 p95：资金流 fresh 228.6 → 195.3 / warm 4.0 → 2.7 ms；每日复盘 fresh 69.1 → 69.2 / warm 19.2 → 19.0 ms。这里 fresh 分别指新的 SQLite 连接或清空应用缓存，不是驱逐 OS 缓存后的物理冷读。真实 HTTP 有单次慢首读，未据此断定冷启动等价。
- 原库实际为 DELETE journal。60 个交易日配对追加：原库本轮复用空闲页（主文件零增长），压缩库涨约 1.39 MB/日；排除空闲页后，原库 0.84、压缩 1.39 MB/日。串行 journal 日均 41.81 → 43.29 MB。另一组 21 日、两个交错试次为 36.87 → 42.56 MB，排除空闲页的增长为 0.43 → 1.92 MB/日。测试统一删掉尾段来制造可复放起点，仅候选重压尾段；洞和满页显著影响追加成本，不能把这些数字直接外推至生产。
- 21 日 DELETE 串行追加 p95 两轮 248.7 → 228.0 ms、246.4 → 257.7 ms；并发首轮 writer p95 223.6 → 213.0 ms、reader p95 25.6 → 25.5 ms，第二轮两侧均有秒级尖峰，reader 30.8 → 49.5 ms。旧 WAL 试次 85.2 → 148.2 ms 并非稳定的倍数，另一轮 89.5 → 85.8 ms；新增 21 日两轮串行 p95 为 88.9 → 98.2、89.6 → 96.8 ms，并发 85.2 → 93.0、91.9 → 130.6 ms。候选按日 WAL 长度由 37.43 增至 44.63 MB，符合紧凑起点需要改动更多页的解释，但未隔离出 148 ms 尖峰的唯一原因。不得当作实际 DELETE 模式的生产差异。计时不含主动 WAL checkpoint，journal/WAL 文件长度采样不是设备写入量。
- 空闲空间试验：8 KiB 页面恶化并发读（中位数约 0.92 → 24.31 ms）和 journal。对压缩试验副本以临时未来日期插入再删除 2/7/15 天真实行形状，只有 15 天的单轮表现较好：60 日 append 串行 journal 41.81 → 39.86 MB，排除空闲页增长 0.844 → 0.894 MB/日，读写并发 p95 writer 332.5 → 309.6、reader 24.8 → 19.3 ms；小批量方案 writer 尾部仍更慢。15 天方案仍增长约 0.825 MB/日，尚未证明对持续新增日期、多种初始页状态及同日重写稳健。不把人工预留页方案放进产品。
- 在**相同原布局**的配对控制组，逐股完全相同重放的 DELETE journal 日均从 23.80 MB 降至 0，10% 变更从 23.33 降至 2.52 MB。全变更约 23.27 → 21.42 MB，但 writer p95 并发 170.3 → 192.1 ms、串行 253.8 → 486.2 ms，因全变更写入回归不采用。零 journal 只发生在逐股同值重放样本，不代表全同步零写入，也不能折算成生产写入节省。这些数字是上一轮实测；复跑脚本现在将压缩与免写分开，布局比较默认两边均用原写入。

## 等价检查和边界

- 原库与压缩库逐表、逐视图核对：对象 DDL / 列序 / 类型 / 外键、键及 rowid、有序记录的 SQLite 存储类型和 REAL 位值、NULL / BLOB / 整数金额 / 证据。23 张表、2 个视图，逐股 2,566,710 行（SHA256 `8d128d71e4e6c8c1ebbc5230ce1d9c099d09d79a693dfce1713b4717a62e2be6`），源记录 42,702 条。12-07/08/09 的价格差异 2650 / 1610 / 3104 与可核验双边 5578 / 0 / 0 保留，不以合成值填缺口。
- 上一轮用当时基线及候选 CLI，在同一公开原始归档上重放 12-07 至 12-09（含重复、审计，以及从临时副本删除派生行后的 12-09 新增），并回补 11-30 至 12-01（含历史 wayback），结果整库相等。迁移到新根再比对通过；六份 CSV 字节一致，HTML 仅归一化 Plotly 随机图 ID 后一致。保留同一份外部公开证据和 PIT 输入；本轮不重建 PIT 数据，也不核验上游实时准确性。
- Node 服务五种视图结果深度相等，实际 UI 代理 18 个 HTTP 案例状态和正文一致（只归一化公开市场根路径）；空用户的 `review_dashboard` 返回 `null`。浏览器比对文本、可见表格、控件和图表像素：侧栏、默认资金流及每日复盘、日期切换和周末、北交所 / 沪市筛选、真实排序变化、完整列、60 日图、行业下钻、提示切换、盯盘和盘中路径离线态。资金流排名为表内滚动、无下一页按钮；滚动至表尾后偏移及可见末行一致。未验收其他页面的分页。
- 首次未控制盯盘上游状态时，大票名单一侧有 335 只、另一侧缺失；名单来自新浪端点 `cn_shortline_bigcaps`，不是行情 SQLite 查询。端点支持会话快照和一小时缓存；未证实首次差异究竟是缓存、进程状态还是请求差别。两边使用相同隔离空用户、固定时钟及相同失败的 watch fetch 复测，缺失状态逐字一致；不能外推至实时上游或带缓存场景。刷新按钮在两边均启动 `stock_flow`，离线测试没有证明成功刷新；离线真实归档更新另由 CLI 重放验证。
- 上一轮全套检查：Python 1,695 项通过（另 4 个子测试）；mypy 116 个文件通过；Node typecheck、桌面 410 项和构建通过。干净基线与候选的 orchestrator 各 1,466 通过 / 8 同名失败 / 10 跳过（端点、计算、新版提示）。免安装源码清单通过；完整包构建停在运行时下载，未声称内置运行时端到端通过。
- 回退默认免写后只复验受影响范围：12 项隔离测试通过，覆盖原 Sina 增量写入、候选逐股同值/混合/全变更/新日期及触发器、benchmark 默认和显式启用分流、压缩安全性；另以临时 SQLite 夹具运行显式 `market.mts compact`，源文件哈希未变、逻辑等价验证通过。CLI `refresh` 与产品服务、调度仍汇入 `legacy/sync.ts` 的 `stock_market.money_flow.refresh`，后者与基线一致；未重跑全套或构建桌面产物。

## 复跑

仅对隔离路径运行。无需公开快照即可复验受影响的夹具：`python -m pytest -p no:cacheprovider -q stock_market/test_compact.py stock_market/test_market_writer.py scripts/test_market_layout_replay.py .agents/skills/data-access/scripts/tests/test_phase1_sina.py`，运行时将 `VRA_MARKET_ROOT` 与 `VRA_DATA_ROOT` 分别指向两个空临时目录并断网。

复跑真实归档实验时，准备同一公开快照的 `old.sqlite`、两份市场根（分别放 `data/market.sqlite` 及相同的公开 JSON、原始对象/PIT 证据）和独立的空用户目录；不要用符号链接替代原始证据物理副本。需要临时空间至少约 3 GiB（不含证据和回滚副本）。

```sh
python -m stock_market.compact "$work/old.sqlite" "$work/compact.sqlite"
python scripts/verify-market-layout.py "$work/old.sqlite" "$work/compact.sqlite"
python scripts/bench-market-layout.py "$work/old.sqlite" "$work/compact.sqlite" --scratch "$work"
python scripts/bench-market-layout.py "$work/old.sqlite" "$work/compact.sqlite" --journal wal --writes-only --scratch "$work"
for days in 2 7 15; do
  python scripts/bench-market-layout.py "$work/old.sqlite" "$work/compact.sqlite" --candidate-reserve-days "$days" --writes-only --scratch "$work"
done
cp "$work/old.sqlite" "$work/same-layout.sqlite"
python scripts/bench-market-layout.py "$work/old.sqlite" "$work/same-layout.sqlite" --keep-candidate-pages --candidate-skip-unchanged --writes-only --scratch "$work"
PYTHON="$(command -v python)" VRA_UPDATE_CHECK=0 node scripts/bench-market-views.mts "$work/old-root" "$work/compact-root"
VRA_DATA_ROOT="$work/user" VRA_MARKET_ROOT="$work/old-root" node scripts/market.mts compact "$work/cli-compact.sqlite"
# 下列写操作只对归档回放副本运行；对基线和候选各重复一次，再验库。
VRA_MARKET_ROOT="$work/replay" python -m stock_market.money_flow --start 2026-12-07 --end 2026-12-09
VRA_MARKET_ROOT="$work/replay" python -m stock_market.money_flow --start 2026-12-07 --end 2026-12-09 --audit-close
VRA_MARKET_ROOT="$work/replay" python -m stock_market.money_flow --start 2026-11-30 --end 2026-12-01
VRA_MARKET_ROOT="$work/replay" python -m stock_market.flow_report --end 2026-12-09
python scripts/migrate-market.py "$work/replay" --destination "$work/copied"
```

浏览器和 HTTP 用 `scripts/compare-market-browser.js` 与 `scripts/compare-market-http.mts`。启动两份源码副本的隔离 loopback 页面（24840 / 24850），各自初始化空 `.local` 并指向对应隔离市场根；关闭调度、版本检查、外网和代理。在两个**临时源码副本**的 `shortline/register.ts` 用现有依赖注入 `shortlineWatchAct(ctx, body, signal, {clock: () => new Date('2026-12-09T07:30:00Z'), fetch: async () => { throw new Error('Offline fixture'); }})`，不改正式应用。两个脚本都要在相同公开输入下执行：`node scripts/compare-market-http.mts http://127.0.0.1:24840 http://127.0.0.1:24850 "$work/old-root" "$work/compact-root"`；随后按 ego-browser 指南执行 `ego-browser nodejs < scripts/compare-market-browser.js`。仅在两侧均为临时根且需要复验写任务时，为浏览器脚本设 `VRA_BROWSER_REFRESH_ROOTS="$work/old-root:$work/compact-root"`；已比对的离线刷新停留在 running，结束后停止隔离应用。

## 候选安全性与人工切换

停止源库写入后才取快照；Online Backup 纳入已提交 WAL，不能裸拷活跃 WAL 主文件。工具只读源，临时目录内检查市场表范围、DDL、rowid、完整性及外键，拒绝源提交变化或目标/sidecar 已存在，最后硬链接原子创建新文件；父目录须已存在且支持硬链接。只读 WAL 连接可能建立空 sidecar，`data_version` 不是锁。独立逐表校验仍应在生成后运行。试验不授权人工切换：若将来另行批准，先停读写，保护旧主文件配套的 sidecar 和原始证据，不把旧 `-wal`/`-shm` 配新主文件；有新写入后的回退须先保全两份，再确定前向重放和对账范围。

## Tier 3 透明压缩（`vra_review_close` + `sector_daily_stats` v2）

- **共享编解码器**：`stock_market/payload_codec.py` 与 `orchestrator/src/finance/legacy/payload_codec.ts` 使用统一的 `ZLIB\x01`（5 字节魔数）+ zlib level 6 格式。UTF-8 长度 `>= 256` 字节且压缩后更小的 `vra_review_close.payload` 以 SQLite `BLOB` 透明存储，短载荷与历史纯文本行继续兼容读取；表 DDL 保持不变。
- **`sector_daily_stats` v2**：新增字典表 `sector_dict(sector_id, dimension, scope_id)`，将 `market_scope` 编码为整数 `market_scope_id`（`ALL_A=0, SSE_A=1, SZSE_A=2, BSE_TOTAL=3`），并将行业大单买卖前 3 只合并压缩为 `top_flows_blob`（仅在下钻行业时按需解压）。`money_flow.ts` 与 `review_quality.py` 自动识别 v1/v2 双读。
- **幂等迁移入口**：`python -m stock_market.storage_compact tier3-migrate --db <path> [--prune-cold] [--keep-days 5] [--vacuum]`（或 `node scripts/market.mts compact-storage ...`）对存量库执行往返校验压缩与 v1→v2 原子迁移。

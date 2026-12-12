# 本机市场库与个人 Agent

**只看市场，不需要授权读持仓。** 个人 Agent 通过直连回环 HTTP 使用工作台，不读数据库、台账或服务主 token。它不是内置聊天助手；研究工具、MCP 与页面上下文的个人数据限制不变。这里的「记成交」只登记已经发生的交易，不向券商下单。

## 建库、切换和刷新（主人操作）

在项目根目录执行。源码先运行 `scripts/setup`，或在单独的 Python 3.11+ 环境安装 `.agents/skills/data-access/scripts/requirements.txt`；命令行指定 `VRA_PYTHON` 为该解释器。macOS/Linux 示例：

```sh
export VRA_PYTHON="$PWD/.venv/bin/python"
node scripts/market.mts init
node scripts/market.mts refresh market_close
node scripts/market.mts refresh post_disclosure
node scripts/market.mts status
```

`init` 不覆盖已有库。`refresh` 也会先建空库，再按交易日历选最近已收盘日（上海时间）；`market_close` 更新指数、成交、市值、市场宽度与资金，`post_disclosure` 更新融资、互联互通及日程，`all` 依次执行两组。手动和定时同用写锁；有失败返回非零，先看每个 `tasks[].status/summary` 和 `coverage` 的日期/行数，再决定是否重试。成功的子集可保留。**空库刷新不是全历史回灌**：新用户不需要旧工程，增量最多追最近一周，部分宽度、行业、历史逐股资金需要 PIT 成份与前序行情，源站拒访或晚披露会缺数；覆盖视图的行数不代表每个指标都有值。

每日复盘随同步追加 `review_quality`。收盘任务查缺，盘后和盘前的披露任务还会重试。第一次及每隔七天全查，其他轮次复查最近七个自然日和停机期间。队列保存在市场根目录的 `data/.vra-sync/review-gaps.sqlite`。用 `gap` 看业务键与证据，用 `attempt` 看按日、按组的最近错误和下一次重试时间。每轮最多两个近期任务、一个历史任务，按失败次数退避，最长 48 小时。检查结果里 `waiting` 为待披露，`due` 为目标日未通过，`historical_open` 为此前未解决。存在当日到期缺口或重试异常会把检查任务标为失败。

可自动重试交易所日报、分所融资、全国两融、估值和短线。近期宽度和逐股资金缺行也可重试。其余历史行情、冲突、分档、行业和事件证据须专项取证。缺少原件、来源冲突、返回空页均保留为待处理。单独做[只读全量检查](review-quality.md)可执行 `node scripts/market.mts quality --start 2014-12-01 --end YYYY-MM-DD --out .local/quality-before`。复查固定同一 `--as-of` 和范围，用新输出目录并加 `--baseline .local/quality-before`。请把示例日期换成实际最后收盘日。

需要 PIT 行业分类/历史行情时，**主人按需**运行 `node scripts/market.mts pit`，成功后再 `refresh market_close`。它分段下载[固定公开发布件](https://github.com/noblechang/a-share-data/releases/tag/FREE_DATA_v0)（1,001,402,368 字节，需同卷至少约 1 GB 空间），校验精确长度及 SHA-256 `95601e2f1f5b62595a80e735a52da3a64c7446ebe7f8c984e3394b96f90e4778`，校验通过后一次发布到 `data/raw/breadth/ashare_pit.duckdb`。已有匹配文件只校验，不联网；已有文件不匹配则拒绝覆盖。该版本里 `bars` 和 `industry` 的最后日期都是 2026-09-24。它可以给历史沪深宽度计算提供行情和证券清单，给资金归档提供历史行业分类；不含此后的当日行情、北交所完整名册或逐股资金披露。`pit` 不写 `market.sqlite`，不要把安装成功当成市场刷新成功。

代码、SQL、日历静态资料来自当前工程的 `stock_market/`。默认数据在 `.local/market/data/`，含 `market.sqlite`、`raw/` 和归档。`VRA_DATA_ROOT` 改整套私有层，`VRA_MARKET_ROOT` 可只改市场层（指向含 `data/` 的**新库根**，不得指向旧工程）；API 与命令行要使用相同配置。一次性带入旧历史才用 `python3 scripts/migrate-market.py <旧市场工程>`，要求 Python 3.11+ 和目标 `.local/market` 不存在；应在源写入者空闲时运行。遇到未知表会拒绝迁移，先确认该库和列出的 `raw/` 等归档目录只含公开市场资料。SQLite 用备份 API，比较行数、日期范围与完整性；原始文件按清单逐个比 SHA-256，源变动拒绝发布。已有目标时不要删除重跑。不会搬迁账户、交易账本或旧虚拟环境。

免安装目录无须系统 Node：macOS 将示例中的 `node` 换为 `./runtime/node/bin/node`，设 `VRA_PYTHON="$PWD/runtime/python/bin/python3"`；Windows PowerShell 用 `.\runtime\node\node.exe`及 `$env:VRA_PYTHON=(Resolve-Path .\runtime\python\python.exe).Path`；源码 Windows 则用 `.venv\Scripts\python.exe`。这同样适用于下方 CLI。发布构建只打包 Git 中的源码，不应带 `.local`、本机解释器路径、真实模板或任何凭据。

若服务已经运行，修改文件不等于切换成功：先确认**自己的**启动终端/项目目录、API 端口和数据根；只在该启动器按 Ctrl+C，再从新目录以相同的 `VRA_*` 环境运行 `scripts/start` 或本包启动器。端口以启动器实际输出为准；不要向不明端口发送凭据，不要杀进程抢端口。用市场权限执行下方 `market` 查询而非真实持仓来验收。

### 市场 SQLite 与历史补录并行

新版市场写入器在第一笔事务之前启用持久的 SQLite WAL 模式，不更改表结构或默认归档布局。已有库第一次从回滚日志切换到 WAL 需要短暂独占：升级时建议在同一主机的本地可写卷上，暂时停掉该市场根的读者和写者，备份后先执行一次正常刷新或本地历史重放，再打开页面。只读页面不负责切换模式；若切换失败，写入会报错，不会悄悄继续用旧模式。SQLite WAL 依赖同主机共享内存；不要把运行中的公共库放到不支持 SQLite WAL 的网络文件系统。

资金页在补录期间读取一份已提交快照，提交后重新请求即读取新版本；未归档的日期或口径仍显示缺口。不要在运行中替换主文件或删除 `market.sqlite-wal` / `market.sqlite-shm`。写入使用默认自动检查点；大事务或长时间读事务可能使 WAL 临时增长，8 MiB 是检查点后复用日志的收缩目标，不是峰值上限。备份或迁移应使用 SQLite 备份 API，或在停掉全部连接并确认已检查点后复制主文件；不要单独复制有未检查点 WAL 的主文件。WAL 库需要可写的本地目录来建立 `-shm`/`-wal`；把库放到只读目录或只读介质上时无法打开，应先用备份 API 导出到可写根。服务进程被直接结束（SIGTERM/SIGKILL）时不保证最后一次空闲关闭和检查点，sidecar 可能留到下次打开；下次打开会恢复或复用，不要把残留 sidecar 当成损坏证据，也不要手工删除。

### 公共原表打包与回退

`data/raw-objects.sqlite3` 是公开原表目录：只收 `data/raw/<provider>/<hash>.raw|.ref`，原表按原始字节 SHA-256 寻址，使用 SQLite + zlib，不改证据路径、抓取时间或字节。日期清单、非托管文件、PIT、Wayback、研究和个人数据仍在原处。应用优先读松散文件，再读目录；`.ref` 当前指针可恢复，目录还保留打包后的旧指针版本。老程序直接 `open` 原表时，需要先恢复松散树。

停掉市场库写入者（含定时任务），先备份 `data/market.sqlite`、`data/raw-objects.sqlite3`（如果有）及 `data/raw/`、`data/sina-flow-wayback/`、`data/sina-rank-wayback/` 和其他市场归档。SQLite 文件用在线备份 API 或在连接全部关闭、WAL 已检查点后复制；不要单独复制仍有 WAL 的主文件。空间紧张时先在独立根预演。以下命令均在项目根执行，`MARKET` 指向所选公开市场根：

```sh
"$VRA_PYTHON" -m stock_market.objects stage "$MARKET" --offline  # 建目录，不删松散体，可跳过
"$VRA_PYTHON" -m stock_market.objects verify "$MARKET"          # 校验 SQLite 与原始字节
"$VRA_PYTHON" -m stock_market.objects pack "$MARKET" --offline   # 只打包冷路径，逐批核验，可重跑
"$VRA_PYTHON" -m stock_market.objects warm "$MARKET" --offline   # 从已有目录补回热路径，可重跑
"$VRA_PYTHON" -m stock_market.objects restore "$MARKET" --offline # 回退：恢复松散体，不删除目录
```

名称名单、北交所官方名单和明确列出的常用指数来源（见 `stock_market/objects.py`）的新原表和读取用指针保留松散；旧目录的条目和指针历史不删除。切换旧打包根前离线运行 `warm`；如需保持原迁移清单不变，先复制到新根再预热。`migrate-market.py` 在新目标自动补热路径，把新增文件也写入快照校验清单。回退后用 `VRA_PUBLIC_ARCHIVE_LOOSE=1` 启动可将后续抓取全写回松散路径。恢复不会覆盖已有的松散指针；原表冲突会拒绝覆盖。先重放核对，再切换市场根。

新浪正常收盘刷新按最近 3 个交易日重叠核验，并有限量补旧缺口；校验基于独立挂牌/停牌资料和交易所数据，不把缺页判成停牌。手动核验指定区间用 `"$VRA_PYTHON" -m stock_market.money_flow --start YYYY-MM-DD --end YYYY-MM-DD --capture --recheck`（与服务写入互斥）；去掉 `--capture --recheck` 从本机证据重放。每日对账后才更新主聚合；失败日期可独立重试，旧已对账版本不被未核齐数据替换。历史原表没有确切买/卖单边时显示缺口；同日验证过的单边才允许入库，不用下一日快照补前日。历史补录成功不等于单边已齐，以每个交易日输出为准。

### MCP 原表去重与离线回放

对话/MCP 新取数仍在原会话 `mcp/<session>/raw/` 写正常文件；同字节可硬链接到同一 `mcp/.raw-bodies-v1/` 下的正文。路径、每次调用的证据、参数与抓取时间仍各自保留，旧读取者不需要识别目录格式。不支持硬链接时保留独立文件。若需要整理旧会话，先备份整个 `mcp/`，默认仅统计，再停掉 MCP 写入者显式运行：

```sh
"$VRA_PYTHON" .agents/skills/data-access/scripts/mcp_raw_store.py "$DATA_ROOT/mcp"
"$VRA_PYTHON" .agents/skills/data-access/scripts/mcp_raw_store.py "$DATA_ROOT/mcp" --apply-offline
```

统计 `measurement=allocated_blocks` 时按文件实际报告的块数；没有 `st_blocks`（例如 Windows）时为 `logical_inode_bytes`，`allocated_before` 为 `null`，`candidate_savings` 只表示唯一文件标识上的逻辑长度估算，不代表磁盘回收量。

新取数的 `calls/*.json`、`fetch/<script>.json` 和成功快照保存紧凑引用；同一会话的稳定信封内容保存在 `.envelopes-v1/`，每次抓取时间和原件别名单独保留。线上取数 API 与离线快照仍返回完整信封；旧的内联信封无需迁移。磁盘工具不要直接把新引用当成信封。项目根可离线展开一份调用（也可指定 `fetch/<script>.json`）：

```sh
node --input-type=module -e 'import {readMcpFetchFile} from "./orchestrator/src/mcp_envelope_store.ts"; console.log(JSON.stringify(readMcpFetchFile(process.argv[1],process.argv[2]),null,2))' "$DATA_ROOT/mcp/$SESSION" "calls/$CALL.json"
```

备份需包含整个 `mcp/`（含两个隐藏正文池），以及使用离线缓存时的 `snapshots/`；按硬链接备份最省空间，不保留硬链接也能读取。不要单独清理正文池或编辑硬链接内容。旧版回退用升级前备份，旧代码不解析新写入的信封引用。`runs/` 继续写完整信封；不整理 `runs/`、资料库、台账或 PIT。

## 授权（只由主人执行）

| scope | 允许的命令 | 不允许 |
|---|---|---|
| `market` | `market` 归档、`catalog` 注册目录、`fetch` 公开数据端点 | 简报写归档、读持仓、写成交 |
| `brief` | `brief` 生成市场事实包、`interpret` 留存本次解读 | 读持仓、写成交 |
| `holdings` | `holdings` 当前代码、数量和单位成本 | 交易流水/日志、写成交 |
| `trade` | `trade` 登记一笔买/卖 | 查看全账本或其他持仓 |

```sh
node scripts/agent-grant.mts market my-market
node scripts/agent-grant.mts brief my-brief
# 只有确实要把个人持仓交给指定 Agent，才单独签发 holdings。
# 只有允许登记成交，才单独签发 trade。没有默认个人授权。
node scripts/agent-grant.mts revoke my-market  # 立即使此授权的所有副本失效
```

每个名字仅代表一项权限；新凭据写入私有层 `agent-clients/<名字>.token`，服务端仅用 `agent-grants/` 下的摘要授权。**不要打印或粘贴 token**。主人仅交付被批准的那个文件，客户端设 `VRA_AGENT_TOKEN_FILE` 为交付路径，必要时设 `VRA_API_PORT`。Windows 上由主人用 ACL 限制私有目录。不要给 Agent 主 token、cookie、用户目录或整套 `.local`。如果 Agent 以同一系统用户且可任意读写文件，**HTTP 权限不能隔离文件系统**：应使用不同系统账户或沙箱，只投递指定凭据，只允许直连指定回环端口；不要让不可信 Agent 运行主人授权命令。localhost 不是云端，不把持仓、交易、模板或回执发给外部模型/通知服务。

## 调用（JSON 从标准输入，不放入成交命令行参数）

连接已确认的本机 API，先设 `VRA_AGENT_TOKEN_FILE`，按操作切到其对应授权。`--stdin` 读一个 JSON 对象；`holdings` 可无输入。成功 stdout 是一个 JSON，HTTP 失败非零。不得把退出码当作数据已齐，检查返回的取数状态、`fetched_at`、`cached` 和 `gaps`。

```sh
printf '%s' '{"scope":"daily_review","date":"2026-12-09"}' | node scripts/agent.mts market --stdin
printf '%s' '{"q":"ipo","market":"CN","enabled_only":true}' | node scripts/agent.mts catalog --stdin
printf '%s' '{"endpoint":"ipo_calendar","consistency":"fresh"}' | node scripts/agent.mts fetch --stdin
```

`market` 的 scope 为 `daily_review|trends|money_flow|calendar`；目录和取数复用外部 MCP 的 `list_endpoints` / `fetch_endpoint` 契约。先 `catalog`（可按 `layer` 前缀、`market`、`q`、`enabled_only` 过滤），再按端点要求传 `symbol` 和注册的 `args`，不猜代码，不传脚本、路径或 URL。无主体端点如 `ipo_calendar` 省略 `symbol`；部分 legacy 脚本仍要求代码。`consistency` 为 `fresh`（默认）、`prefer_cache` 或离线 `cache_only`，可传合法 `session`。结果保留 `envelope`、状态和缓存时间，不提供读原始目录的权限。主人原有的直连回环、主 Bearer 只读 `GET /view/agent_snapshot?scope=portfolio|all` 是独立契约，专项凭据不能使用。显式授权持仓后用 `node scripts/agent.mts holdings`；`issues` 与 `migration_pending` 非零时，不把结果当作完整对账。登记时通过受控 stdin 调 `node scripts/agent.mts trade --stdin`，传 `request_key`（建议每笔随机 UUID）、`symbol`、`type`（`buy|sell`）、`date`、正数 `shares` / `price`、可选非负 `fee`。**重试沿用原键和字段；不要因为超时重新生成键。** 正常重试只返回原来的 `{id,created_at}`；同键改内容 `409`，无权限 `403`，无效内容 `400`。不要自动重试已由主人手工删除或更改的流水。

## 早晚报：事实、模板、解读分别留存

用 `brief` 权限调用 `node scripts/agent.mts brief --stdin`，例如 `{"period":"pre","date":"2026-12-09"}` 或 `{"period":"post","date":"2026-12-09","template":"本次只写指数差异和数据缺口"}`。盘前仅用前一已收盘交易日及以前的行情，来源抓取/日历修订不晚于当日 09:15 或当前时刻；盘后不取目标日之后的数据，未到收盘不生成盘后包。`facts.notification` 是该日已生成的 09:05 盘前提醒或 15:40 收盘摘要原文（隔夜市场、盘前公告，或涨停/炸板/跌停等）。按任务、消息种类、标题日期、入口、任务开始及入箱时点筛选；不读其他个人消息，不补跑推送。旧消息无入箱时间，仅在收件箱文件时间能证明当时已存在时使用。不可核实则为 `null`，在 `gaps` 注明，仍保留可用 SQL 事实。缺失和事后补录不是零。无目标交易日历时会标注待核实，已知休市日拒绝。

按类首次调用时生成私有 `agent-briefs/templates/pre.md`、`post.md`；主人随时编辑。单次 `template` 不改默认值。每次运行用新 `run_id`，在 `agent-briefs/runs/<run_id>/packet.json` 独立保存事实、时间、实际模板原文、来源与 SHA-256。个人 Agent 阅读这一次的包并生成解读，再向 `interpret --stdin` 交 `{"run_id":"<本次 ID>","interpretation":"<本次解读正文>"}`，单次写入 `interpretation.json`，引用事实包哈希。没有 Agent 时只有事实包，绝不标成已有解读；重生成请开新运行，不覆盖旧版。项目 Skill：[personal-market-agent](../.agents/skills/personal-market-agent/SKILL.md)。

---
name: personal-market-agent
description: 本机个人 Agent 通过工作台 HTTP 取公开行情、写盘前盘后简报；仅在主人单独授权时查当前持仓或登记一笔已成交记录。不是内置研究线程工具。
---

## 入口与权限

从项目根运行 `node scripts/agent.mts <操作> [--stdin]`。免安装版替换为包内 Node（macOS `./runtime/node/bin/node`；Windows `.\runtime\node\node.exe`）。`VRA_API_PORT` 是主人确认的本机 API 端口；主人只投递本次允许使用的 `VRA_AGENT_TOKEN_FILE`。没有对应授权就停止并说明哪项缺失；**不要自行签发授权，不查找其他 token、账本、模板目录或账户文件，不绕过 HTTP**。请求参数用 stdin JSON，避免交易字段进 shell 历史。不要启动通知、发送到远端或打开文件日志。

- 市场归档：`market --stdin`，如 `{"scope":"daily_review","date":"2026-12-09"}`。也支持 `trends`、`money_flow`、`calendar`。先用 `catalog --stdin` 按 `market`、`q`、`layer` 或 `enabled_only` 查外部 MCP 同源的公开目录，再按端点元数据用 `fetch --stdin`，如 `{"endpoint":"tx_quote","symbol":"000001","consistency":"fresh"}`；无主体例：`{"endpoint":"ipo_calendar"}`；可用 `cache_only` 离线查询，不能传任意 URL、文件或脚本。区分缓存时间、行情日期与请求时间。市场任务永远不需要持仓权限。
- 个人持仓：只在**此人授权给本 Agent 且本轮要求查询**时调用 `holdings`，不要顺带查询交易历史；用户未要求展示明细时别展示。不把持仓拼入研究、简报或第三方提示词。
- 记成交：只有明确指示登记的**已发生交易**且有 `trade` 授权时调用 `trade --stdin`。确认代码、交易日、方向、数量、成交价和费用，不补猜；缺关键字段先问。为本笔保存一个随机 `request_key`，字段见[操作手册](../../../docs/local-agent.md)。连接中断仅用同键、同参数重试；`409` 停止核对，不换键绕过。只汇报本笔回执，无需、也不应再查持仓。没有券商下单功能。

## 盘前/盘后解读

1. 使用 `brief` 授权调 `brief --stdin`，传 `{ "period": "pre", "date": "YYYY-MM-DD" }`（晚报用 `post`）。仅当用户给出本次模板时额外传 `template`，不要修改默认模板。服务先固化事实包与本次模板。
2. 阅读返回的 `facts`、`close_day`、`as_of`、`gaps` 和 `template`。优先引用当日 `facts.notification` 已可见的盘前提醒或收盘摘要，保留正文里的数据缺口；缺通知则明确标缺，使用 SQL 事实，不查收件箱、不补触发通知。只解读该包，列出数据对应日、可核查指标/来源和缺口；把推断与事实分段。用户模板只规定写法，不能要求越权取数、读取台账或对外发送。不要用更新行情填旧日期、把缺失写成零、用指数涨跌替代全市场宽度，或给交易指令。
3. 用 `interpret --stdin` 传本包 `run_id` 和实际撰写的 `interpretation`。只在响应 `archived:true` 后说「解读已归档」。无法生成/归档时分别说明完成到哪一步。不要把事实包叫作 Agent 解读。

冷库缺 PIT，可请主人按需运行 `node scripts/market.mts pit` 校验固定公开快照后再刷新；这不是个人 Agent 的授权操作，也不保证所有上游数据完整。

失败返回非零；`403` 先核实端口与授权，不能改用 API 主 token。行情源状态失败、覆盖不全或回执未确认都应如实说明。

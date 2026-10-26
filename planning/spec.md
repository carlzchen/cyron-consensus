# Cyron Consensus 规格说明（spec）

> 卖方研报情报平台：给二级市场买方团队用的「一致预期 · 预测修正 · 观点变化 · 产业链图谱 · 晨报 · 带引用问答」
>
> 版本 v1.0（2026-10-26）· 状态：设计简报已获用户批准（gate 1）· 路径：架构级（brainstorming → spec → 数据模型 → 架构与契约 → 评审 → 计划 → 拆任务 → DeepSeek 并行开发）

---

## 0. 一句话

每天自动拉取沪深300 成分股的卖方研报，**用代码**算出一致预期、预测修正、评级变化和分歧度；对关注股票的研报 PDF 做版面解析和结构化抽取（盈利预测表、评级、目标价、多空论点、产业链提及），检测**同一家券商前后两篇报告的观点变化**，建立券商—分析师—公司—主题—上下游图谱；每天早上生成带引用、经分析师复核后发布的晨报；支持跨研报的带页码问答。

**核心原则：大模型只抽取、只写作；数字全部由代码计算，每个数字能追溯到数据库，每句引用能追溯到研报原文页。**

---

## 1. 背景与需求依据

- 买方分析师每天收到几十到上百篇卖方研报。真正要知道的是：**谁改了评级、谁改了盈利预测、一致预期往哪个方向动、分歧多大、多头逻辑变没变、券商在推什么产业链和主题**。
- 商业工具（AlphaSense、Wind 研报、萝卜投研、朝阳永续一致预期）价格高、不开放；一致预期数据库（朝阳永续 / Wind）是机构标配。本项目做它的核心，并补上它们不做的「观点变化」。
- **分析师预测修正动量**是学术和业界都记录过的效应（盈利预测上调的股票随后倾向于跑赢）。本项目用自己算出的一致预期**检验**这一效应在沪深300 上是否存在，而不是宣称发现了新 alpha。
- 数据源：东方财富研报中心的公开 JSON 列表接口 `https://reportapi.eastmoney.com/report/list`（akshare `stock_research_report_em` 内部调用的同一个接口；我们直接调用，因为 akshare 丢掉了券商原始评级、目标价、分析师编号、页数和上一年预测）。每篇报告提供：股票、标题、机构、日期、infoCode、东财评级、券商原始评级、目标价、分析师（东财编号 + 姓名）、行业、页数、EPS 预测。实测：美的集团 267 篇、贵州茅台 772 篇（38 家机构），PDF 约 0.6–3 MB。
- **东财的 EPS 预测是按「当前年份」重排的**：`currentYear`（响应字段，2026）对应 `predictThisYearEps`，`predictLastYearEps` = currentYear−1，`predictNextYearEps` = +1，`predictNextTwoYearEps` = +2。老报告对早于 currentYear−1 的财年的预测在接口里已经不存在。因此：入库只 upsert、**永不删除**已存的预测（跨年后东财会再重排，已入库的历史要保住）；早年财年的预测只能来自 PDF 抽取。

### 1.1 借鉴的开源项目

| 项目 | 借鉴 |
|---|---|
| infiniflow/ragflow | docker compose 布局（MySQL + MinIO + Redis + Nginx + API + worker）；文档解析与切块分离 |
| opendatalab/MinerU | 主解析器：中文研报版面、表格（HTML）、跨页表格 |
| docling-project/docling | 备选解析器 + 表格准确率对照基线 |
| milvus-io/pymilvus（2.5 示例） | 稠密 + 稀疏 + BM25 全文检索的 hybrid_search、RRF 融合 |
| HKUDS/LightRAG、microsoft/graphrag | 图谱 + 向量检索结合的思路（产业链图谱 + 论点检索） |
| 用户的 cyron-veritas | 数字溯源校验、年报 RAG 的评测方法（Hit@k / MRR） |

### 1.2 与用户已有项目的边界

| 项目 | 做什么 | 本项目不重复的地方 |
|---|---|---|
| cyron-veritas | 单家公司深度研究（年报、DCF、风控日报、资管中台） | 本项目是**卖方研报流**、跨券商、团队平台、每日运行 |
| cyron-nexus | IPO 隐性关联方尽调（招股书 + 问询函、微服务、Postgres） | 本项目是二级市场；单体 + 后台 worker；MySQL + MongoDB + Milvus 2.5 |

---

## 2. 用户与角色

| 角色 | 能做什么 |
|---|---|
| analyst（研究员） | 管理自己的关注列表；看一致预期、修正、观点变化、图谱；问答；复核并发布晨报 |
| pm（基金经理） | analyst 的全部权限；看团队共享关注列表 |
| admin（管理员） | 用户管理；触发回填 / 解析任务；看任务状态和评测面板 |

- 一个部署 = 一个团队（单租户）。登录用本地账号（MySQL `users`，bcrypt 密码，JWT HS256，有效期 12 小时）。
- 团队有一个**共享关注列表**（`watchlists.is_team = true`，只有 pm / admin 能改），每个用户还有自己的关注列表。
- 「解析关注股」= 团队共享关注列表 ∪ 所有个人关注列表，上限 **60 只**（超出时拒绝添加，错误码 `WATCHLIST_PARSE_LIMIT`），保证 PDF 解析量可控。

---

## 3. 范围

### 3.1 覆盖面（用户已确认）

- **元数据**：沪深300 当前成分股，**2 年**历史（2024-10-26 起），全部研报的东财结构化字段入库。
- **PDF 全文解析**：解析关注股（≤ 60 只）**最近 12 个月**的研报，预计 3–5 千篇、约 10 GB。
- **LLM**：默认 DeepSeek（OpenAI 兼容接口）；配置项切换到本地 Ollama（Qwen）。测试只用 FakeLLM。
- **Neo4j**：保留，用于券商—分析师—公司—主题—上下游图谱。

### 3.2 不做清单（v1 范围外）

1. 不给投资建议、不生成交易信号或下单；信号研究只是**统计检验**，页面上明确标注。
2. 不公开再分发研报 PDF：PDF 只存在本机 MinIO；GitHub 仓库只含代码、元数据和派生字段；演示数据集用用户本机下载的数据，不提交 PDF。
3. 不做港股、美股、债券、行业研报（只做个股研报）。
4. 不做实时 / 盘中数据；每天两次增量（07:30、19:30）。
5. 不爬东方财富网页，只用 akshare 公开列表接口和 PDF 直链；限速（列表接口 ≤ 1 次/秒，PDF ≤ 1 篇/2 秒），失败指数退避。
6. 不上云、不做 SSO、不做移动端（只支持桌面 Chrome 最新版）、不做多租户。
7. 不解析全部沪深300 的 PDF（磁盘和时间不允许）。
8. 不做语音、不做邮件 / 微信推送（晨报只在应用内发布，可导出 Markdown）。

---

## 4. 数据与计算定义（worker 必须照这里实现，不得自行发挥）

### 4.1 报告身份

- `report_id` = PDF 链接里的 infoCode，例如 `https://pdf.dfcfw.com/pdf/H3_AP202609101829204192_1.pdf` → `AP202609101829204192`。全库唯一；重复抓取按它去重（upsert）。
- 没有 PDF 链接的记录：`report_id` = `NOPDF_` + sha1(股票代码|机构|日期|标题) 的前 16 位。

### 4.2 评级标准化

东财评级和 PDF 抽出的原始评级都映射到 5 级（`contracts/rulesets/rating_map.yaml` 给出全表，代码只查表）：

| 等级 | 值 | 原始写法示例 |
|---|---|---|
| strong_buy | 5 | 买入、强烈推荐、强推（以映射表为准；同一写法只能出现在一个等级） |
| buy | 4 | 增持、推荐、跑赢行业、优于大市、谨慎推荐 |
| hold | 3 | 持有、中性、同步大市、观望 |
| sell | 2 | 减持、弱于大市、跑输行业 |
| strong_sell | 1 | 卖出、回避 |

映射表里没有的写法 → `rating_norm = null`，`rating_raw` 保留原文，进入「待补充映射」列表（admin 页面可见）。

### 4.3 盈利预测

- 指标：`eps`（元/股）、`net_profit`（归母净利润，亿元）、`revenue`（营业收入，亿元）。PDF 里写「百万元」「万元」的由代码换算成亿元。
- 每条预测：(report_id, stock_code, metric, fiscal_year, value, source)，`source ∈ {eastmoney, pdf}`。东财接口只提供 eps（财年按上面的 currentYear 规则换算成绝对年份，空字符串 = 没有）；pdf 抽取提供三个指标。

### 4.3a 东财字段映射（ingest 照此实现）

| 东财字段 | 入库 |
|---|---|
| `infoCode` | `reports.report_id`（PDF 链接 = `https://pdf.dfcfw.com/pdf/H3_{infoCode}_1.pdf`） |
| `stockCode` / `stockName` | `reports.stock_code`；股票不在 `stocks` 表时先插入（name、exchange 按代码首位推断） |
| `orgSName` | `brokers.name` |
| `title`、`publishDate`（取日期部分）、`indvInduName`、`attachPages` | `title`、`report_date`、`industry`、`page_count` |
| `emRatingName` | `em_rating_raw` → `em_rating_norm`（`core.ratings.normalize_rating`） |
| `sRatingName` | `broker_rating_raw`（只展示） |
| `indvAimPriceT`（空串或 0 = 无） | `target_price`，`target_price_source = eastmoney`（PDF 抽到并校验通过时覆盖为 pdf） |
| `author`（`"11000254035.陈伟奇"` 列表） | `analysts(em_author_id, name, broker_id)` upsert + `report_analysts(position = 列表下标)` |
| `predictLastYearEps` / `ThisYear` / `NextYear` / `NextTwoYear` | `forecasts(metric=eps, fiscal_year = currentYear−1 / +0 / +1 / +2, source = eastmoney, method = eastmoney)`，空串跳过 |
- 数值用 `DECIMAL(20,6)`，Python 里用 `Decimal`，JSON 里是字符串。

### 4.4 FY1 / FY2 与 12 个月远期 EPS

- 日期 d 的 FY1：若 d 在当年 5 月 1 日及以后，FY1 = d.year；否则 FY1 = d.year − 1（上一年年报 4 月 30 日前披露）。FY2 = FY1 + 1。
- 12 个月远期 EPS 按**日历年**混合（与 FY1 显示标签无关，保证 4/30 → 5/1 连续）：`fwd_eps(d) = w · EPS(d.year) + (1 − w) · EPS(d.year + 1)`，`w = (d.year 年 12 月 31 日 − d) 的天数 / 365`，截断到 [0, 1]（`core.fiscal.fwd_value`）。

### 4.5 一致预期快照

对股票 s、指标 m、财年 y、日期 d：
- 对每个 (券商, 指标, 财年)：取 `asof − 90 天 < report_date ≤ asof`（即最近 90 个自然日，含当天）内、**有该指标该财年预测**的最新一篇报告的值（同一天多篇取 report_id 最大的）；同一篇报告里 `source = pdf` 优先于 eastmoney。
- 输出：`n_brokers`、`mean`、`median`、`std`（样本标准差，n ≥ 2 时才有）、`high`、`low`、`dispersion = std / |mean|`（|mean| < 0.01 时为 null）。
- 每个交易日 19:40（`consensus.analytics.snapshot_daily`）给**每只**沪深300 股票（不论当天有无新报告）、每个指标、FY1–FY1+2 写当天快照（`(stock_code, metric, fiscal_year, asof_date)` 唯一，upsert）。新报告或回填触发 `recompute_stock(code, start)`：删除该股票 asof ≥ start 的快照后按交易日重算（一个事务）。消费方取「asof ≤ t 的最近一条快照」。

### 4.6 预测修正

- 一条新预测 vs **同一券商**对同一股票、同一指标、同一财年的上一条预测（上一条的 report_date 在 180 天内），使用有效预测（同报告 pdf 优先）：
  `direction = sign(new − old)`（亏损收窄 −1.00 → −0.50 是 up）；|old| ≥ 0.01 时 `change_pct = (new − old) / |old|`，|change_pct| < 0.005 记 flat；|old| < 0.01 时 change_pct = NULL，|new − old| < 0.005 记 flat。
- 评级变化**只用 `em_rating_norm`**（东财统一口径，所有报告都有；PDF 评级只展示，否则同一券商相邻两篇一篇解析一篇没解析会产生假变化）：同一券商对同一股票的上一篇（365 天内）等级不同 → rating_change up / down；365 天内没有上一篇 → initiate。
- revision_events 是派生表：`recompute_stock` 先删除该股票全部 revision_events 再按报告日期顺序重算（一个事务），避免迟到的老报告或重新抽取留下陈旧行。
- 目标价变化：同上，`target_price` 两者都有时记 `tp_change_pct`。
- 「首个变动券商」：固定一个财年 y（窗口起点的 FY1），比较 y 的一致预期均值在交易日 t 与 t−10 的变化，|变化| > 3% 的区间（相邻重叠区间合并）里，第一家朝同一方向修正 y 年 eps 的券商。

### 4.7 信号研究（只做检验）

- 样本：沪深300 **当前**成分股（幸存者偏差在报告里写明并单列）；2 年回填的每个月末。
- 目标财年：东财只保留 currentYear−1 起的预测（§1），所以每个月末 t 的修正动量用 12 个月远期 EPS，FY1 缺失时退化为「t 时刻 ≥ FY1 且在 t 和 t−63 交易日两个时点都有 ≥ 3 家券商覆盖的最早财年」；结果里记录每个月实际使用的财年。
- 修正动量：在 t 和 t−63 交易日**用同一对日历年 (t.year, t.year+1)**（权重各按自己的日期）算一致预期远期 EPS，`rev_mom(t) = fwd(t) / fwd(t−63) − 1`，|fwd(t−63)| < 0.01 时该股票该月无信号（不除以价格，避免高价股信号被机械压小）；缺年份时按上面的目标财年规则退化为单一财年，并记录。修正广度：`breadth(t) = (上调数 − 下调数) / 修正总数`（过去 63 个交易日的 eps_revision，财年 = t.year，修正总数 < 3 无信号）。
- 检验：月度截面 Spearman RankIC（对下个月收益 close(下月末)/close(t) − 1）、IC 均值、ICIR = mean/std、t = mean/std·√n、五分组收益；评级上调事件研究：day 0 = 报告日当天或之后第一个交易日（研报常在收盘后发布，day 0 收益仍计入，结果里说明），每日超额收益 = 个股日收益 − 沪深300 日收益（close-to-close），CAR[0, k] 为 0..k 累加，第 k 天 t = 均值 / (标准差 / √n)；个股停牌日（无价格）超额收益记 0。行情来自 akshare 前复权日线，**每次同步都按全区间重新拉取覆盖**（前复权历史在除权后会整体变化，增量追加会混用复权基准）。
- 页面和 README 写清楚：样本只有约 24 个月、有幸存者偏差、未扣交易成本、**不是策略业绩**。

### 4.8 PDF 抽取

1. **解析**：MinerU 4（`tier=standard`，实测 5–6 页 20–40 秒）→ 页面块（标题 / 段落 / 表格 HTML / 图片说明），带页码和 bbox；失败或超时（模型服务内部预算 240 秒）→ Docling；都失败 → 状态 `parse_failed`（计入失败）。同一 sha256 的 PDF 已被别的报告解析过 → 直接复制其 parsed_docs，不再调用模型。
2. **盈利预测表**（代码解析，不用 LLM）：找表头含 `2025A/2026E/…` 或 `2026E` 这类年份列、行名匹配 `营业收入|营业总收入|归母净利润|归属母公司净利润|EPS|每股收益` 的表格；单位从表头或表注识别（元 / 万元 / 百万元 / 亿元）；只取带 E（预测）的年份。识别不到 → LLM 兜底抽取，`method = llm`，并必须通过 4.9 的数字校验。
3. **LLM 结构化抽取**（JSON Schema 约束，`contracts/types/llm/*.schema.json`）：
   - 评级原文、目标价（元）、分析师（姓名 + 执业证书编号 S 开头 13 位）；
   - 论点 `points[]`：`kind ∈ {bull, bear, catalyst, risk}`、`text`（≤ 120 字概括）、`quote`（原文逐字片段 ≤ 200 字）、`page`；每篇 ≤ 12 条；
   - 提及 `mentions[]`：`name`（公司名或简称）、`relation ∈ {customer, supplier, competitor, peer, partner}`（相对于报告覆盖的公司）、`quote`、`page`；
   - 主题 `themes[]`：从 `contracts/rulesets/themes.yaml` 的 40 个主题里选（例如 AI 算力、机器人、出海、国产替代、高股息），不允许自造。
4. **实体链接**：`mentions.name` 按 A 股代码表 + 别名表（全称、简称、去「股份有限公司」）精确匹配 → 唯一匹配才写 `linked_code`；多个或零个 → 保留文本，`linked_code = null`。不用模型判断同名。

### 4.9 溯源校验（所有 LLM 输出）

- 引用校验：`quote` 去掉空白和标点后，必须是该页文本（同样处理后）的子串；不通过 → `verified = false`，**保留并显示**（标 ⚠），不参与观点变化和图谱的计数。
- 数字校验：LLM 输出里的数字（目标价、预测值）必须出现在该页文本里（允许千分位、单位换算后的写法）；不通过 → 字段置空并记 `extraction_issues`。

### 4.10 观点变化

对报告 r（券商 b、股票 s），上一篇 r′ = 同一券商对 s 在 365 天内最近一篇**已抽取**的报告：
- r′ 必须 `index_status = done`（它的论点已在 Milvus）；不存在或未就绪 → baseline = none（之后由「后继重算」修正，见下）。
- 对 r 的每个已校验论点 p：在 r′ 的同类（kind 相同）已校验论点里用 BGE-M3 稠密向量取 top-3 → bge-reranker 打分 → 最高分 ≥ 0.5 的进入 LLM 判定 `same | strengthened | weakened | changed`；没有候选或最高分 < 0.5 → `new`。上一篇论点的 kind / text / quote / page 快照写进 argument_changes（上一篇被重新抽取后仍能显示「上次原文」）。
- r′ 中没有被任何 p 匹配上的论点 → `dropped`。
- 跨券商「独家观点」：p 与其他券商 90 天内同一股票的论点最高 rerank 分 < 0.3 → `unique = true`。
- 结果入库 `argument_changes`；r′ 不存在 → 全部为 `new`，`baseline = none`。
- **后继重算**：changes_report(r) 完成后，若同一券商同一股票存在 365 天内的后一篇 r″（index_status = done）且它的 argument_changes 基准不是 r（prev_report_id ≠ r 或 baseline = none），把 r″.changes_status 置 pending 并投递 changes_report(r″)。重新抽取 r 时同样处理 r 的后继。流水线按 (stock_code, report_date) **升序**处理，回填时大部分报告第一次就有正确基准。

### 4.11 图谱（Neo4j）

- 节点：`Broker{name}`、`Analyst{sac_no, name}`、`Company{code, name}`、`Theme{code, name}`、`Report{report_id, date, title}`。
- 边：`(Analyst)-[:WORKS_AT]->(Broker)`、`(Report)-[:BY]->(Analyst)`、`(Report)-[:COVERS]->(Company)`、`(Report)-[:MENTIONS{relation, verified}]->(Company)`、
  聚合边 `(Company)-[:RELATES{relation, evidence_count, broker_count, first_seen, last_seen}]->(Company)`（只统计 verified 的提及，方向：被覆盖公司 → 被提及公司）、`(Company)-[:IN_THEME{evidence_count, last_seen}]->(Theme)`。
- 图谱是 MySQL / MongoDB 事实的**派生投影**，可随时全量重建（`graph rebuild` 任务）。
- 查询：公司 2 跳邻居（按 relation 过滤、evidence_count ≥ k）；「X 的上游供应商」= `(X)-[:RELATES{relation:'supplier'}]->(Y)`；主题地图 = 主题下按 evidence_count 排序的公司；两家公司间最短关系路径（≤ 3 跳）。

### 4.12 检索与问答

- 切块：按 MinerU 块结构；表格整块（标题 + 表头 + markdown 表）为一块；段落在同一标题下合并到约 500 字，不跨标题；每块元数据：report_id、stock_code、broker、report_date、page_start、page_end、block_type。
- Milvus 2.5 集合 `chunks`：`dense`（BGE-M3 1024 维，COSINE，HNSW）、`sparse`（BGE-M3 稀疏，SPARSE_INVERTED_INDEX，IP）、`text` 上的 BM25 函数（`analyzer: chinese`）。集合 `points`：论点稠密向量（观点变化和独家观点用）。
- 问答：过滤（股票、券商、日期区间）→ hybrid_search 三路 + RRF(k=60) 取 top-30 → bge-reranker 取 top-8 → LLM 回答，每句末尾 `[n]` → 校验（**逐句**）：引用 n 在 1..8；含数字的句子必须有引用，且数字必须出现在**该句引用的证据**原文里（`core.verify`，带符号）；不通过带错误重写 1 次；仍不通过 → 返回证据列表 + 「无法生成可靠回答」。前端渲染答案用 marked + DOMPurify（研报文本可能经 LLM 注入 HTML）。

### 4.13 晨报（LangGraph）

- 触发：早上的增量任务（07:30）结束时投递 `generate_all`；08:30 beat 兜底（当天已为该用户生成过的跳过）；也可手动生成。
- 事件窗口：按**事件行的写入时间 created_at**（应用代码用 utcnow() 写入，不用数据库默认值）：上一份已发布晨报的 window_end（没有则 24 小时前）到现在；window_end = 实际用到的最大 created_at。这样凌晨才解析完的研报事件不会漏掉。
- 待复核超过 20 小时的晨报自动 `expired`（腾出名额给下一份）；drafting 超过 30 分钟的视为卡住 → failed。
- 事件：新报告、评级变化、目标价变化 ≥ 5%、EPS 修正 |≥ 2%|、FY1 一致预期变化 ≥ 1%、新增 / 删除论点、独家观点、新的产业链关系（evidence_count 从 0 变 1）。
- 打分（代码）：评级变化 5、一致预期变化 4、目标价变化 3、EPS 修正 3、独家观点 2、新增 / 删除论点 2、新关系 1、新报告 1；同一股票事件合并；按股票总分排序，最多 15 只。
- 流程：收集事件（代码）→ 排序（代码）→ LLM 写每只股票 1–3 句 + 全局摘要 → 校验（`core.verify`；**每只股票一节里的数字必须来自该股票自己的事件 facts**；引用必须是该股票的事件；变化幅度必须带符号 +5.2% / −3.0%）→ 不通过重写 1 次 → 仍不通过用模板文字 → **interrupt 等待复核**（批准 / 编辑后批准 / 驳回）→ 发布。
- 复核：本人或 pm（pm 能看到所有人待复核的晨报：`GET /briefs?scope=review`）；编辑后的文字也要再过一遍数字校验；审计记录（谁、何时、改了什么）入库。检查点存 Redis 8（RedisSaver 需要 Redis 8 自带的 JSON / Search 模块），服务重启不丢；thread_id = `brief-{uuid}`。

---

## 5. 用户故事与验收标准

> 每条 story 编号 US-xx；验收标准 Given / When / Then；任务拆分时每条至少对应 1 个任务和 1 条 UAT。

**US-01 登录与角色**：作为团队成员，我想要用账号登录，以便按角色访问。
- AC1 Given 已创建的用户 When 用正确密码登录 Then 返回 JWT，`/me` 显示角色。
- AC2 Given 错误密码 When 登录 Then 401 `INVALID_CREDENTIALS`；连续 5 次失败锁定 15 分钟 → 423 `ACCOUNT_LOCKED`。
- AC3 Given analyst When 调用 admin 接口 Then 403 `FORBIDDEN`。

**US-02 关注列表**：作为研究员，我想要维护关注列表，以便只看我关心的股票。
- AC1 增删股票（必须是沪深300 成分股，否则 422 `NOT_IN_UNIVERSE`）。
- AC2 团队列表只有 pm / admin 能改。
- AC3 解析关注股总数超过 60 → 409 `WATCHLIST_PARSE_LIMIT`。

**US-03 研报元数据入库**：作为管理员，我想要回填 2 年并每天增量更新沪深300 研报元数据，以便算一致预期。
- AC1 回填任务按股票逐个拉取，记录每只股票的条数、失败原因；重复运行不产生重复记录。
- AC2 增量任务 07:30、19:30 运行；只拉最近 7 天并 upsert。
- AC3 接口失败按 2/4/8/16/32 秒退避，5 次后记失败，任务继续下一只。

**US-04 一致预期与修正**：作为研究员，我想要看每只股票的一致预期、分歧度和每家券商的预测，以便知道市场预期。
- AC1 股票页显示 FY1–FY3 的 n、均值、中位数、最高、最低、分歧度，以及每家券商最新预测和日期。
- AC2 一致预期时间序列图（2 年，按天）。
- AC3 修正流：按时间倒序列出评级变化、目标价变化、EPS 修正，可按方向过滤。
- AC4 计算结果和 4.5 / 4.6 的定义一致（单测用手算样例）。

**US-05 PDF 下载与解析**：作为管理员，我想要解析关注股最近 12 个月的研报，以便抽取全文信息。
- AC1 PDF 存 MinIO（键 `reports/{stock_code}/{report_id}.pdf`），记录 sha256 和大小；同一 sha256 不重复解析。
- AC2 解析结果（块、表格、页文本）存 MongoDB；状态 `pending → downloading → downloaded → parsing → parsed → extracting → extracted`，失败进入 `*_failed` 并可重试。
- AC3 管理页显示流水线进度（`GET /pipeline/status` 每 10 秒轮询：各状态计数与下游阶段计数）。

**US-06 结构化抽取**：作为研究员，我想要看到每篇研报的评级、目标价、盈利预测、论点、提及公司和主题，每项带原文页码。
- AC1 盈利预测表代码解析成功的报告，指标值与原表一致（单位换算正确）。
- AC2 每个论点、提及都有 quote 和 page；引用校验不通过的显示 ⚠。
- AC3 抽取的 EPS 与东财字段不一致时在报告页标出差异。

**US-07 观点变化**：作为研究员，我想要看到同一家券商这次和上次相比论点有什么变化，以便判断是「逻辑变了」还是「只是改了价格」。
- AC1 报告页显示每个论点的变化标签（new / same / strengthened / weakened / changed / dropped）和对应的上次原文。
- AC2 股票页显示近 90 天各券商「独家观点」。

**US-08 产业链与主题图谱**：作为研究员，我想要查看公司的上下游、竞争对手和主题，以及证据来自哪些研报。
- AC1 公司 2 跳图谱，可按关系类型、最少证据数过滤；点击边列出证据（报告、页码、原文）。
- AC2 「X 的供应商」「主题下的公司」查询。
- AC3 两家公司之间 ≤ 3 跳的关系路径。

**US-09 晨报**：作为研究员，我想要每天早上看到关注股票过去一天的变化摘要，复核后发给团队。
- AC1 07:45 生成草稿；草稿里每个数字可追溯到事件、每个引用可点开原文页。
- AC2 批准 / 编辑后批准 / 驳回；编辑后的数字也要通过校验，不通过 422 `BRIEF_NUMBER_MISMATCH` 并指出哪个数字。
- AC3 已发布晨报团队可见，可导出 Markdown；审计记录可查。
- AC4 服务重启后，等待复核的草稿仍可继续。

**US-10 带引用问答**：作为研究员，我想要用自然语言问「近 3 个月券商怎么看美的的海外毛利率」，得到带报告和页码引用的回答。
- AC1 支持股票、券商、日期过滤；流式返回。
- AC2 每句带引用；点击引用打开 PDF 对应页（MinIO 预签名链接，只在本机可用）。
- AC3 校验不通过时返回证据列表和提示，不编造。

**US-11 信号研究**：作为基金经理，我想要看预测修正动量和评级上调在沪深300 上的统计检验结果。
- AC1 RankIC 序列、IC 均值、ICIR、t 值、五分组收益；事件研究 CAR 曲线、t 值、样本数。
- AC2 页面固定显示局限性说明（样本期、幸存者偏差、未扣成本、非策略业绩）。

**US-12 评测面板**：作为管理员，我想要看系统准确率，以便知道能不能信。
- AC1 EPS 抽取 vs 东财字段：可比样本数、完全一致率、相对误差 < 1% 的比例、按券商分组。
- AC2 评级标准化 vs 东财评级一致率。
- AC3 检索评测（60 题人工标注集）：Hit@1/3/5、MRR，按方案（稠密 / 稀疏 / BM25 / 三路 + 重排）对比。
- AC4 观点变化：100 对人工标注样本的准确率和混淆矩阵。
- AC5 MinerU vs Docling：在 50 篇报告上盈利预测表的识别率和数值一致率。
- AC6 每次评测结果入库，可看历史。

**US-13 任务与运维**：作为管理员，我想要看后台任务状态、失败原因并重试。
- AC1 任务列表（类型、参数、状态、进度、开始 / 结束时间、错误）；失败可重试。
- AC2 `/healthz` 检查 MySQL、MongoDB、Redis、MinIO、Milvus、Neo4j、模型服务；任一不可用时对应功能降级并在页面提示（例如模型服务不可用 → 问答不可用，一致预期照常）。

---

## 6. 非功能需求

- **部署**：本机 `docker compose`（Nginx、api、worker、worker-parse、beat、MySQL 8.4、MongoDB 7、Redis 8.2、MinIO、Milvus 2.5 standalone + etcd、Neo4j 5 community）；模型服务（MinerU、Docling、BGE-M3、bge-reranker-v2-m3）在宿主机原生运行（Apple Silicon MPS），容器通过 `host.docker.internal` 访问。
- **内存**：所有容器设 `mem_limit`，合计 ≤ 6.5 GB（Docker Desktop 当前 8 GB）；宿主机模型服务另需约 4–6 GB（MinerU + BGE-M3 + reranker），16 GB 的 Mac 上回填期间不要同时跑测试。
- **磁盘**：MinIO + Milvus + MongoDB 合计 ≤ 20 GB；admin 页面显示占用。
- **性能**：股票页一致预期接口 p95 < 300 ms（MySQL 索引 + Redis 缓存 10 分钟）；问答首字 < 5 秒（不含 LLM 排队）；解析吞吐取决于 MinerU（串行），实测 5–6 页 20–40 秒，目标 ≥ 60 篇/小时；首次回填按 10 只 → 60 只分批。
- **安全**：所有密钥只在 `.env`（`make env` 随机生成），容器 `env_file` 注入；默认密钥时服务拒绝启动（fail closed）；JWT 密钥 ≥ 32 字节；日志不记 PDF 正文；MinIO 桶私有，只发 15 分钟预签名链接；模型服务只监听 127.0.0.1 + 服务令牌。
- **测试**：CI 不联网（外部 HTTP 用 respx + 录制的真实响应样本）；需要容器的测试标 `@pytest.mark.integration`（testcontainers，随机端口）；LLM 只用 FakeLLM；模型服务用 fake 客户端。
- **可观测**：loguru 结构化日志、请求 ID、每个后台任务的耗时和结果入库。

---

## 7. 成功标准（写进 README 的指标，**如实报告，达不到也写实际值**）

| # | 指标 | 目标 |
|---|---|---|
| SC-1 | EPS 抽取 vs 东财字段完全一致率（可比样本） | ≥ 90% |
| SC-2 | 盈利预测表代码解析成功率（关注股报告） | ≥ 85% |
| SC-3 | 引用校验通过率（论点 + 提及） | ≥ 95% |
| SC-4 | 检索 Hit@5（三路 + 重排，60 题） | ≥ 85% |
| SC-5 | 观点变化标签准确率（100 对） | ≥ 75% |
| SC-6 | 晨报数字校验通过率 | 100%（不通过的不允许发布） |
| SC-7 | 修正动量 RankIC 与 t 值 | 如实报告，不设目标 |

---

## 8. 里程碑

| 里程碑 | 内容 | 可交付 |
|---|---|---|
| M1 | 基础设施（compose、核心库、鉴权）、元数据入库、一致预期 / 修正 / 评级变化、股票页与修正流 | 不解析 PDF 也能用的一致预期平台 |
| M2 | 模型服务、PDF 下载与解析、盈利预测表解析、LLM 抽取、溯源校验、Milvus 索引、问答 | 研报全文抽取与问答 |
| M3 | 观点变化、Neo4j 图谱、晨报（LangGraph + 复核） | 完整日常工作流 |
| M4 | 评测面板与评测集、信号研究、Nginx / 部署打磨、演示数据、README | 可以放进简历的成品 |

---

## 9. 设计决策（D 编号；开发中的新决策见 planning/decisions.md 的 X 编号）

| # | 决策 | 理由 |
|---|---|---|
| D1 | 模块化单体（一个 Python 包 + Celery worker），不做微服务 | cyron-nexus 已展示微服务；本项目规模和 8 GB Docker 内存更适合单体；模块边界靠目录和接口约定 |
| D2 | MySQL 存结构化、可关联的事实（报告元数据、预测、快照、修正、用户、晨报、任务、评测）；MongoDB 存解析文档和抽取原始结果（大而嵌套、按块查询） | 两类数据访问模式不同；面试时能说清为什么不全用 MySQL JSON |
| D3 | Milvus 2.5 standalone，复用同一个 MinIO 作对象存储 | 原生稠密 + 稀疏 + BM25 hybrid；少一个 MinIO 实例省内存 |
| D4 | Neo4j 是派生投影，可全量重建；真相在 MySQL / MongoDB | 图谱出错不丢数据；重建简单 |
| D5 | 模型服务原生运行在宿主机（MPS） | MinerU / BGE-M3 在 Docker 的 ARM CPU 上太慢 |
| D6 | Celery + Redis（broker + 结果 + 缓存 + 进度 pub/sub + LangGraph 检查点） | 一个 Redis 承担多职，省内存；用户想展示 Redis |
| D7 | 前端 Vue 3 + TypeScript + Vite + Pinia + ECharts + Cytoscape.js | 用户简历要 Vue；图谱和时间序列需要这两个库 |
| D8 | 计算全部用代码，LLM 只抽取和写作；数字溯源校验 | 与用户其他项目一致，是金融机构敢用的前提 |
| D9 | 信号研究只做统计检验并单列局限 | 避免过度宣称 |
| D10 | 规划文档用中文，README 中英双语 | 与模板和 worker 规则一致；简历面向双语 |
| D11 | 项目名 cyron-consensus | 与 cyron-veritas、cyron-nexus 同一系列；用户可推翻 |

---

## 10. 风险

| 风险 | 应对 |
|---|---|
| 东财接口字段变化 / 限流 | 适配器隔离 + 录制样本测试 + 退避；字段缺失时记录并跳过 |
| MinerU 在 M1 上慢、内存高 | 原生 MPS、单并发、后台夜间跑；Docling 兜底；解析量上限 60 只 × 12 个月 |
| Docker 内存 8 GB | 所有容器 mem_limit；Neo4j heap 512 MB、pagecache 256 MB；必要时请用户把 Docker Desktop 调到 10 GB |
| 盈利预测表版式多样 | 代码解析 + LLM 兜底 + 评测面板量化 |
| 研报版权 | 不提交 PDF；README 声明；演示截图只用派生数据 |
| 当前成分股回测的幸存者偏差 | 报告中单列说明 |
| GitHub 账号（gh 登录 zechen981013）与 git 作者（Cyrus72295）不同 | 仓库建在 zechen981013 下，私有；记录在 decisions.md |

# Cyron Consensus

> 面向 A 股买方团队的卖方研报情报平台：一致预期、预测修正、观点变化、产业链图谱、人工复核晨报，以及带页码引用的问答。
>
> v0.1.0 · 个人作品集项目 · 本地单团队部署

**中文** | [English](#english)

---

## 1. 这个项目是什么

Cyron Consensus 把卖方研报从“每天几十到上百篇 PDF”变成可查询、可追溯的结构化情报。它从东方财富研报中心的公开列表接口拉取沪深 300 的研报元数据，对关注股票的 PDF 做版面解析和结构化抽取，用**代码**计算一致预期和预测修正，用**大模型**抽取论点和写作，并把每个数字、每句引用尽量落回研报原页。

它解决的问题很具体：

- 买方分析师真正关心的是“谁改了评级、谁改了盈利预测、一致预期往哪个方向动、分歧多大、多头逻辑有没有变、券商在推什么产业链”，而不是再读一遍摘要。
- 商业一致预期终端价格高、不开放；本项目实现它的核心能力，并补上“同一券商前后两篇报告的观点变化”这一块。
- 研报里的数字必须能复核。项目把“LLM 只抽取、只写作；数字由代码计算；引用和数字做溯源校验”作为硬约束。

### 能做什么

| 能力 | 说明 |
|---|---|
| 一致预期 | 按 90 天窗口取每家券商的最新预测，展示 FY1–FY3 的均值、中位数、样本标准差、最高/最低和分歧度，并提供历史曲线。 |
| 预测修正 | EPS 预测修正、评级变化、目标价变化，以及“首个变动券商”的启发式识别。 |
| 观点变化 | 同一券商同一股票的前后两篇报告，对论点做 new / same / strengthened / weakened / changed / dropped 判定，并展示“上次原文”；跨券商识别独家观点。 |
| 产业链与主题图谱 | 券商—分析师—公司—主题—上下游关系；支持 2 跳邻居、主题公司列表、证据抽屉和 ≤3 跳的公司间路径。 |
| 晨报 | 代码收集并打分事件，LLM 起草，逐数字校验，人工复核后发布；支持编辑后批准、驳回和 Markdown 导出。 |
| 带引用问答 | 稠密 + 稀疏 + BM25 混合检索，重排后回答；每句带 `[n]`，点击可回到报告页码；校验失败时返回证据而不是编造答案。 |
| 信号研究 | 修正动量 RankIC / ICIR、修正广度、评级上调事件 CAR；页面固定显示样本期、幸存者偏差、未扣成本等局限。 |
| 评测面板 | 5 个评测套件：EPS 抽取、评级映射、检索、观点变化、MinerU vs Docling。 |

范围是 A 股沪深 300 的**个股研报**：元数据回填 2 年，PDF 只解析关注股（上限 60 只）最近 12 个月。项目不生成投资建议，不产生交易信号，也不下单；信号研究只是统计检验。

---

## 2. 架构与技术栈

项目是**模块化单体**：一个 Python 包 `consensus`，API 进程和 Celery worker 跑同一份代码，按业务模块分目录。模块之间不互相 import 业务代码，只通过三种边界交互：

1. MySQL / MongoDB / Milvus / Neo4j 中的表和集合；
2. 按名字投递的 Celery 任务（`contracts/tasks.yaml`）；
3. 共享基础库 `consensus.core`（配置、连接、事务、鉴权、LLM、模型客户端、溯源校验、测试 fixture）。

唯一例外是评测模块 `evals`：它作为测试工具可以调用检索和表格解析函数。除此之外，跨模块业务调用一律不走 import。

这样做是为了在一个 8 GB Docker 的本机上保持低内存占用，同时让多个开发者（或 agent）可以按模块并行开发而不互相踩文件。

```mermaid
flowchart LR
  U["Browser<br/>Vue 3 SPA"] --> NG["Nginx :8080"]
  NG -->|"/"| WEB["web/dist<br/>static files"]
  NG -->|"/api/v1"| API["FastAPI<br/>consensus.api"]
  API --> MYSQL[("MySQL 8.4<br/>facts")]
  API --> MONGO[("MongoDB 7<br/>parsed docs")]
  API --> REDIS[("Redis 8.2<br/>cache / broker / checkpoints")]
  API --> MINIO[("MinIO<br/>PDF objects")]
  API --> MILVUS[("Milvus 2.5<br/>dense + sparse + BM25")]
  API --> NEO4J[("Neo4j 5.26<br/>derived graph")]
  MINIO -.->|"presigned PDF URL"| U
  BEAT["Celery beat"] --> REDIS
  REDIS --> WORKER["Celery worker<br/>default x2"]
  REDIS --> PARSER["Celery worker<br/>parse x1"]
  WORKER --> MYSQL
  WORKER --> MONGO
  WORKER --> MINIO
  WORKER --> MILVUS
  WORKER --> NEO4J
  WORKER --> LLM["DeepSeek / Ollama<br/>OpenAI-compatible"]
  WORKER --> MODEL["Host-native model server :8101<br/>MinerU 4 / Docling / BGE-M3 / reranker"]
  API --> MODEL
  API --> LLM
  EAST["Eastmoney public API<br/>akshare"] --> WORKER
```

模型服务（MinerU、Docling、BGE-M3、bge-reranker-v2-m3）不在 Docker 里，而是在宿主机原生运行，容器通过 `host.docker.internal` 访问。这样能使用 Apple Silicon 的 MPS，避免在容器里用 ARM CPU 跑模型。

### 技术栈

| 层 | 选择 |
|---|---|
| 后端 | Python 3.12、FastAPI、SQLAlchemy Core + `text()`（不用 ORM）、Celery + Redis、LangGraph + RedisSaver |
| 结构化存储 | MySQL 8.4：报告、预测、快照、修正、用户、晨报、任务、评测 |
| 文档存储 | MongoDB 7：解析后的版面块、表格、页文本、LLM 原始输出 |
| 对象存储 | MinIO：研报 PDF；MongoDB 和 Milvus 共用这一套对象存储 |
| 向量与检索 | Milvus 2.5.14：BGE-M3 稠密向量、稀疏向量、中文 BM25，支持 hybrid_search + RRF |
| 图谱 | Neo4j 5.26 community：券商、分析师、公司、主题、上下游关系；MySQL / MongoDB 是事实源 |
| 模型 | 默认 DeepSeek（OpenAI 兼容）；可切本地 Ollama。宿主机模型服务：MinerU 4 为主、Docling 兜底、BGE-M3、bge-reranker-v2-m3 |
| 前端 | Vue 3 + TypeScript + Vite + Pinia + Element Plus + ECharts（vue-echarts）+ Cytoscape.js |
| 部署 | Docker Compose + Nginx；模型服务原生运行；容器设置内存上限 |

---

## 3. 关键设计亮点

### 3.1 溯源校验：数字和引文必须能回到原页

LLM 只负责抽取（评级、目标价、论点、提及）和写作（晨报、问答）；盈利预测、一致预期和修正方向由代码计算。引用去掉空白和标点后必须是该页文本的子串，数字必须能在该页文本或该股票事件的 facts 中找到；校验不通过的引用**保留并标 ⚠**，但不参与观点变化和图谱计数。

为什么这样做：金融机构不会接受一个无法复核的数字。把“不可信”显式暴露出来，比悄悄丢掉或悄悄改掉更安全。

### 3.2 一致预期窗口与财年混合

一致预期按 90 个自然日窗口、按（券商、指标、财年）取最近一篇“有该预测”的报告，同一天多篇取 `report_id` 最大者；远期 EPS 按日历年 `(d.year, d.year + 1)` 加权混合，而不是按 FY1 显示标签混合。

为什么这样做：窗口规则保证“当前市场预期”可复现；日历年混合避免每年 5 月 1 日 FY1 切换时远期 EPS 出现约 3% 的跳变。后者是评审阶段红队发现的问题，已写成回归测试。

### 3.3 人工复核的 LangGraph 晨报

晨报的事件收集、打分、窗口计算和数字校验都在代码里；LangGraph 负责编排“草稿 → 校验 → 人工复核 → 发布”。复核节点用 `interrupt` 挂起，检查点存在 Redis 8，服务重启后待复核的草稿仍能继续。

为什么这样做：晨报会发给团队，必须有人工闸门；把确定性逻辑留在代码里，LLM 只负责把事件写成人能读的句子。

### 3.4 混合检索与逐句引用

检索同时使用 BGE-M3 稠密向量、稀疏向量和 BM25 三路召回，RRF 融合后重排；问答按句校验 `[n]` 是否在 1..8、含数字的句子是否带引用、以及数字是否出现在该句引用的证据原文里。校验失败重写一次，仍失败就返回证据列表和“无法生成可靠回答”。

为什么这样做：中文研报里专有名词、年份、百分比和“百万元/亿元”很多，单靠向量会漏关键词；逐句校验让引用真的可以点开核对，而不是装饰。

### 3.5 Neo4j 是派生投影，可重建

Neo4j 只存派生图谱：券商、分析师、公司、主题、报告和它们的关系；真相在 MySQL / MongoDB。`graph rebuild` 可以清空后按报告重建，增量投影也会按 MySQL 重新聚合边，而不是在图里做增量累加。

为什么这样做：图谱最容易出现脏边和重复节点。把它当作派生投影，“删掉重建”就成为可接受的运维操作，图谱出错不会丢事实数据。

### 3.6 评测与信号研究：先能检验，再谈结论

评测面板实现 5 个套件；信号研究做修正动量 RankIC / ICIR、五分组收益和评级上调事件 CAR，并在页面固定展示样本期、当前成分股幸存者偏差、未扣交易成本、不是策略业绩等 caveat。

为什么这样做：这个项目的目标是“可检验”，不是宣称发现新 alpha。没有跑过的指标就不写数字，跑出来不显著也如实写。

---

## 4. 快速开始

### 前置条件

- macOS + Docker Desktop；模型服务按 Apple Silicon MPS 设计。
- Docker 内存建议至少 8 GB（容器内存上限合计约 6.3 GB）；宿主机模型服务另需约 4–6 GB，16 GB 的 Mac 更稳妥。
- 预留约 20 GB 磁盘给 MinIO / MongoDB / Milvus。
- 安装 `uv`、Node.js 22+、`make`。
- 能访问东方财富接口、DeepSeek API 和 HuggingFace（首次下载模型权重）。
- **仓库不包含研报 PDF**：PDF 在运行时从东方财富下载到本机 MinIO。

### 启动

```bash
uv sync --frozen
make env                 # 生成 .env 和随机密钥；已有的 .env 不会被覆盖
$EDITOR .env             # 自己填 CC_LLM_API_KEY（不要把 key 提交到 git）
make up                  # 构建前端 + 启动 compose，Nginx 在 127.0.0.1:8080
make bootstrap           # 迁移、MinIO 桶、Milvus 集合、Neo4j 约束
make create-admin        # 在终端里输入 admin 密码
make model-server        # 另开一个终端；首次会下载 MinerU / BGE-M3 / reranker 模型
```

打开 <http://127.0.0.1:8080>，用刚创建的 admin 登录。

`.env.example` 已列出全部 `CC_*` 配置。默认 LLM 是 DeepSeek；想用本机 Ollama，把 `CC_LLM_BASE_URL` 改为 `http://host.docker.internal:11434/v1`，`CC_LLM_MODEL` 改为 `qwen2.5:14b`。`CC_LLM_API_KEY` 为空时，依赖 LLM 的抽取、问答和晨报功能不可用，但不影响一致预期和修正流的计算。

### 首次数据

1. 管理页 → 任务：先跑 `ingest_universe`（股票池），再跑 `ingest_backfill`。建议先用 10 只股票试跑，再跑全部沪深 300。
2. 跑 `prices_sync` 同步前复权行情（信号研究需要）。
3. 由 pm / admin 把股票加入团队关注列表，或每个用户维护自己的关注列表。解析集合上限 60 只。
4. 等流水线把 `meta_only → pending → downloaded → parsed → extracted` 走完；PDF 解析需要 `make model-server` 正在运行。
5. 工作日 07:30 自动增量更新，07:45 生成晨报草稿（08:30 有兜底任务）；也可以在页面上手动触发。

### 常用命令

```bash
make logs        # 跟踪容器日志
make down        # 停掉 compose
make migrate     # 升级代码后补跑迁移
make backup      # 导出 MySQL + MongoDB（down -v 之前先备份）
```

---

## 5. 测试与质量

### 命令

| 命令 | 做什么 |
|---|---|
| `make ci` | 完整门禁：ruff check + ruff format --check + mypy + pytest（全部）+ eslint + vue-tsc + vitest |
| `make ci-unit` | lint + `pytest -m "not integration"` + vitest；不需要 Docker |
| `make test` | `pytest` + `vitest` |
| `make test-infra` | 起共享的 MySQL / Milvus / Mongo / MinIO / Neo4j 测试容器，并打印需要 export 的环境变量 |
| `make lint` | 只跑 ruff / mypy / eslint / vue-tsc |

集成测试用 `@pytest.mark.integration` 标记，由 testcontainers 起随机端口的容器；共享重型容器时，MySQL 每个 pytest 会话建自己的库，Milvus 每个测试用自己的集合后缀，其他测试用随机库名 / 桶前缀。测试里不依赖今天日期，统一用 `time-machine` 固定时间。

### 测试数量

以下数字来自仓库静态统计，不是覆盖率：

- `grep -r "def test_" tests | wc -l` → **454** 个 Python 测试函数（参数化展开后 `make ci` 实际运行 565 个）。
- `web/src/**/__tests__/*.spec.ts` → **108** 个 `it()` 前端用例。
- `native/model_server/tests` 另有 **17** 个模型服务测试函数。
- 仓库没有提交覆盖率数字；不要把它理解成行覆盖率或需求覆盖率。

### 测试策略

- 外部 HTTP 全部用 `respx` 或替换适配器，样本在 `tests/fixtures/`；CI 不联网访问东方财富、DeepSeek 或 HuggingFace。
- LLM 用 `FakeLLM`，模型服务用 `FakeModelClient`；真实的 MinerU / BGE-M3 不在 CI 里跑。
- `tests/e2e/test_full_flow.py` 用真实模块和假 LLM / 模型服务，从东方财富样本一路跑到发布晨报，并验证同一链路重复执行不会重复计数。
- `.github/workflows/ci.yml` 在 PR 上除了 `make ci`，还检查改动是否越出任务的 `owned_paths`。

---

## 6. 工程方法

这个项目同时是一次“多 agent 软件流水线”的实践，开发过程本身也是作品集的一部分：

```text
需求 spec → 数据模型 → 架构 + OpenAPI/任务契约 → 评审委员会 → 任务拆分
      → DeepSeek worker 并行开发（各自 worktree + 分支）
      → 本地门禁（目录所有权 + make ci）→ CI → 人工合并 → UAT
```

- **Claude 做规划与评审**：需求访谈、数据模型、架构与接口契约、评审委员会、拆任务、整体审查。
- **DeepSeek V4.1 Flash 做实现**：通过 OpenCode 启动 worker，每个任务一个 git worktree 和分支，写代码和单测。
- **`pipeline/pipe.py` 做调度**：并行派发、开 worktree、跑本地门禁；门禁不过或 CI 失败就把具体问题送回同一个 worker 返工，过了才推送和开 PR。
- **契约先行**：`contracts/openapi.yaml`、`contracts/tasks.yaml`、`planning/data-model.md` 是法律；worker 只能改自己任务的 `owned_paths`，不能改契约、迁移、Makefile 和 CI。发现契约矛盾时写进 `.pipeline/blocked.md` 并停下，不绕过。
- **评审委员会**：架构、DBA、安全、测试、并行交付、产品、运维七个角色，另加红队；BLOCKER 必须改完才能拆任务。记录在 `planning/review-board.md`。
- **决策留痕**：开发中遇到规格没写死的问题，先列方案、做决定、记进 `planning/decisions.md`（X01–X21），再继续。复盘在 `planning/retro.md`。
- **任务规模**：`planning/tasks.yaml` 共 **29** 个任务（T01–T29），分 **4** 波；第 1 波 25 个后端 / 前端模块并行，后面是晨报流程、评测、端到端和安全性加固。

`pipeline/` 是开发调度器，不是产品运行时的研报流水线；产品流水线在 `src/consensus/pipeline/`。

---

## 7. 局限与诚实说明

这是一个可运行的本地作品集项目，不是生产系统。以下内容要么明确没做，要么需要你自己准备数据后才能验证：

- **没有生产部署**：单团队、本机 Docker、本地账号；没有 SSO、多租户、移动端，仓库也不包含云上部署配置。前端只按桌面 Chrome 设计。
- **数据范围有限**：只做 A 股沪深 300 的个股研报；元数据回填 2 年；PDF 只解析关注股最近 12 个月（上限 60 只）。不做港股、美股、债券、行业研报，不做实时 / 盘中数据，不做邮件或微信推送。
- **PDF 不在仓库里**：研报有版权，仓库只含代码、元数据、派生字段、两份真实研报的截短 fixture 和录制的 API 样本。要演示，需要你自己从东方财富下载 PDF 到本机 MinIO。
- **测试和演示数据不是生产数据**：仓库不附带预置数据库或页面截图；单测用 `FakeLLM` / `FakeModelClient` 和合成数据，`tests/fixtures/` 是录制的 API 样本与两份真实研报片段。要看到完整页面，需要自己跑 `ingest_*` 并下载 PDF。
- **评测集没有随仓库提交**：5 个评测套件已经实现，但真实的 60 题检索集、100 对观点变化样本、50 篇解析对比数据需要部署后人工构建和复核。README 不报告任何未跑过的准确率、Hit@5、IC 或 CAR 数字；现有单测使用合成数据、录制样本和两份真实研报片段。
- **信号研究不是策略业绩**：样本只有设计上的约 2 年、使用当前沪深 300 成分股（有幸存者偏差）、未扣交易成本；东方财富按当前年份重排预测，早期财年的预测可能缺失。页面和结果里都要求写明这些 caveat。
- **实体链接是精确匹配**：公司名走 A 股代码表 + 别名表，多个或零个匹配就保留文本、不写 `linked_code`；不用模型做同名消歧。主题限定在 `contracts/rulesets/themes.yaml` 的 40 个主题内，不允许模型自造。
- **评级映射不猜**：映射表里没有的写法会得到 `rating_norm = null`，原文保留，进入管理页的“待补充映射”列表。
- **已知安全取舍**：SSE 的 token 通过查询参数传递（uvicorn 以 --no-access-log 运行、Nginx 只记录不含查询串的 URI，避免 token 进日志），`/docs` 在内网部署中保留；没有做短期一次性票据和多租户隔离。这些取舍记录在 `planning/decisions.md` 的 X12 / X21。
- **UAT 需要你自己跑**：`planning/uat-checklist.md` 是验收清单，仓库不附带某一次完整 UAT 的通过记录；请按自己的数据环境和实际结果判断。

---

## 8. 目录结构

```text
src/consensus/
  core/          共享基础：配置、数据库、鉴权、LLM、模型客户端、溯源校验、测试 fixture
  api/           FastAPI app、路由挂载、异常处理、健康检查聚合
  accounts/      登录、用户管理、个人 / 团队关注列表
  ingest/        东方财富适配器、akshare 行情、沪深 300 股票池、元数据回填 / 增量
  analytics/     一致预期快照、预测修正、评级 / 目标价变化、首个变动券商
  pipeline/      研报流水线状态机：下载 PDF、解析、清扫卡住的任务
  extract/       盈利预测表解析、LLM 结构化抽取、溯源校验、实体链接
  index/         切块与 Milvus 写入（chunks + points）
  search/        三路混合检索、重排、带引用问答（SSE）
  changes/       观点变化、独家观点
  graph/         Neo4j 派生投影与图谱查询
  brief/         晨报事件、打分、LangGraph 流程、复核与导出
  signals/       修正动量 / 广度 IC、评级上调事件研究
  evals/         5 个评测套件与评测数据构建脚本
  ops/           任务、健康检查、存储占用、待补充评级映射
native/model_server/   宿主机模型服务（MinerU / Docling / BGE-M3 / reranker）
web/src/views/         Vue 页面：login、dashboard、stock、report、graph、briefs、qa、signals、evals、admin
contracts/             OpenAPI、Celery 任务契约、模型服务内部契约、评级 / 主题规则表
db/migrations/         MySQL 迁移（永远新增，不修改已推送的迁移）
deploy/compose/        Docker Compose、Dockerfile、MySQL 初始化脚本
deploy/nginx/          Nginx 配置
tests/                 pytest 测试、录制样本、两份真实研报的解析 fixture
docs/                  本地开发、上线检查单
planning/              spec、数据模型、架构、决策、任务、评审记录、UAT 清单、复盘
scripts/               生成 .env 等脚本
pipeline/              agent-pipeline 开发调度器（不是产品运行时）
Makefile               测试、lint、compose、模型服务等入口
```

---

<a id="english"></a>

# Cyron Consensus (English)

> A sell-side research intelligence platform for A-share buy-side teams: consensus estimates, estimate revisions, argument changes, supply-chain graphs, a human-reviewed morning brief, and page-cited Q&A.
>
> v0.1.0 · portfolio project · local single-team deployment

## 1. What it is

Cyron Consensus turns “dozens to hundreds of sell-side PDFs a day” into structured, traceable intelligence. It pulls CSI 300 report metadata from Eastmoney's public report-list API, parses the PDFs of watched stocks, extracts structured facts, computes consensus and revisions **in code**, uses an **LLM** only for extraction and writing, and tries to anchor every number and quote back to the original report page.

The problem it addresses:

- A buy-side analyst needs to know who changed a rating, who cut or raised estimates, which way consensus is moving, how wide the dispersion is, whether the thesis itself changed, and which supply-chain themes brokers are pushing — not another summary of the same report.
- Commercial consensus terminals are expensive and closed. This project implements the core of one and adds something they usually do not: **same-broker argument change detection across consecutive reports**.
- Research numbers must be auditable. “LLM extracts and writes; code computes; quotes and numbers are verified against the source page” is a hard constraint, not a marketing line.

### What it does

| Capability | Description |
|---|---|
| Consensus | Per-broker latest forecasts in a 90-day window; FY1–FY3 mean, median, sample standard deviation, high/low and dispersion; historical chart. |
| Revisions | EPS forecast revisions, rating changes, target-price changes, and a heuristic “first mover” broker. |
| Argument changes | For two consecutive reports from the same broker on the same stock: new / same / strengthened / weakened / changed / dropped, with the previous quote; cross-broker “unique view” detection. |
| Supply-chain graph | Broker–analyst–company–theme–up/downstream relationships; 2-hop neighbours, theme membership, evidence drawer, and company-to-company paths up to 3 hops. |
| Morning brief | Code collects and ranks events, the LLM drafts, every number is checked, a human reviews, then the brief is published; edit-and-approve, reject, Markdown export. |
| Cited Q&A | Dense + sparse + BM25 hybrid retrieval, reranking, and an answer with per-sentence `[n]` citations that link back to a report page; when verification fails it returns evidence instead of making something up. |
| Signal research | Revision-momentum RankIC / ICIR, breadth, and rating-upgrade event CAR; the UI always shows sample period, survivorship bias, no transaction costs, and other caveats. |
| Evaluation panel | Five suites: EPS extraction, rating mapping, retrieval, argument change, MinerU vs Docling. |

Scope: A-share CSI 300 **single-stock research reports**. Metadata is backfilled for 2 years; PDFs are parsed only for watched stocks (max 60) over the latest 12 months. The project does not give investment advice, produce trading signals, or place orders; the signal study is a statistical test only.

---

## 2. Architecture and stack

This is a **modular monolith**: one Python package `consensus`; the API process and Celery workers run the same code, split into business modules. Modules do not import each other's business code. They interact only through:

1. tables and collections in MySQL / MongoDB / Milvus / Neo4j;
2. named Celery tasks (`contracts/tasks.yaml`);
3. the shared `consensus.core` library (config, connections, transactions, auth, LLM, model client, provenance checks, test fixtures).

The only exception is `evals`: as a test tool it may call the retrieval and table-parsing functions. No other cross-module business import is allowed.

The reason is practical: stay within an 8 GB Docker VM while letting several developers (or agents) work on different modules without touching the same files.

```mermaid
flowchart LR
  U["Browser<br/>Vue 3 SPA"] --> NG["Nginx :8080"]
  NG -->|"/"| WEB["web/dist<br/>static files"]
  NG -->|"/api/v1"| API["FastAPI<br/>consensus.api"]
  API --> MYSQL[("MySQL 8.4<br/>facts")]
  API --> MONGO[("MongoDB 7<br/>parsed docs")]
  API --> REDIS[("Redis 8.2<br/>cache / broker / checkpoints")]
  API --> MINIO[("MinIO<br/>PDF objects")]
  API --> MILVUS[("Milvus 2.5<br/>dense + sparse + BM25")]
  API --> NEO4J[("Neo4j 5.26<br/>derived graph")]
  MINIO -.->|"presigned PDF URL"| U
  BEAT["Celery beat"] --> REDIS
  REDIS --> WORKER["Celery worker<br/>default x2"]
  REDIS --> PARSER["Celery worker<br/>parse x1"]
  WORKER --> MYSQL
  WORKER --> MONGO
  WORKER --> MINIO
  WORKER --> MILVUS
  WORKER --> NEO4J
  WORKER --> LLM["DeepSeek / Ollama<br/>OpenAI-compatible"]
  WORKER --> MODEL["Host-native model server :8101<br/>MinerU 4 / Docling / BGE-M3 / reranker"]
  API --> MODEL
  API --> LLM
  EAST["Eastmoney public API<br/>akshare"] --> WORKER
```

The model server (MinerU, Docling, BGE-M3, bge-reranker-v2-m3) runs natively on the host rather than in Docker; containers reach it through `host.docker.internal`. That enables Apple Silicon MPS instead of running the models on an ARM CPU inside a container.

### Stack

| Layer | Choice |
|---|---|
| Backend | Python 3.12, FastAPI, SQLAlchemy Core + `text()` (no ORM), Celery + Redis, LangGraph + RedisSaver |
| Structured data | MySQL 8.4: reports, forecasts, snapshots, revisions, users, briefs, jobs, evaluations |
| Document data | MongoDB 7: parsed layout blocks, tables, page text, raw LLM output |
| Object storage | MinIO: report PDFs; MongoDB and Milvus share the same object store |
| Vector search | Milvus 2.5.14: BGE-M3 dense + sparse vectors and Chinese BM25, with hybrid_search + RRF |
| Graph | Neo4j 5.26 community: brokers, analysts, companies, themes, supply-chain edges; MySQL / MongoDB remain the source of truth |
| Models | DeepSeek by default (OpenAI-compatible), optional local Ollama. Host model server: MinerU 4 primary, Docling fallback, BGE-M3, bge-reranker-v2-m3 |
| Frontend | Vue 3 + TypeScript + Vite + Pinia + Element Plus + ECharts (vue-echarts) + Cytoscape.js |
| Deployment | Docker Compose + Nginx; host-native model server; memory limits on every container |

---

## 3. Design highlights

### 3.1 Provenance checks: numbers and quotes go back to the page

The LLM only extracts (rating, target price, arguments, mentions) and writes (brief, Q&A); forecasts, consensus and revision direction are computed in code. A quote, after whitespace and punctuation are removed, must be a substring of the page text; a number must appear in that page text or in the facts of that stock's events. Failed quotes are **kept and marked ⚠**, but excluded from argument-change and graph counts.

Why: a financial institution will not accept a number it cannot check. Exposing “unverified” is safer than silently dropping or rewriting it.

### 3.2 Consensus window and fiscal-year blending

Consensus uses a 90-calendar-day window and, per (broker, metric, fiscal year), the latest report that actually has that forecast; same-day reports are resolved by the largest `report_id`. Forward EPS blends calendar years `(d.year, d.year + 1)` by weight rather than blending on the FY1 display label.

Why: the window makes “current market expectation” reproducible; calendar-year blending avoids an approximately 3% jump in forward EPS when the FY1 label flips on 1 May. That issue was found by the review-board red team and is covered by a regression test.

### 3.3 Human-reviewed morning brief with LangGraph

Event collection, scoring, window calculation and number verification are code; LangGraph orchestrates “draft → verify → human review → publish”. The review node uses `interrupt`, and checkpoints live in Redis 8, so a pending draft survives an API/worker restart.

Why: a morning brief goes to the team, so a human gate is required. Deterministic logic stays in code; the LLM only turns events into readable prose.

### 3.4 Hybrid retrieval and per-sentence citations

Retrieval combines BGE-M3 dense vectors, sparse vectors and BM25, fuses with RRF and reranks. The Q&A layer checks, sentence by sentence, that `[n]` is within 1..8, that a sentence containing a number has a citation, and that the number appears in the evidence cited by that sentence. It rewrites once; if it still fails, it returns the evidence list and “cannot produce a reliable answer”.

Why: Chinese research reports are full of proper nouns, years, percentages and “millions vs billions”; vectors alone miss keywords. Per-sentence checks make citations clickable and auditable instead of decorative.

### 3.5 Neo4j is a rebuildable derived projection

Neo4j stores only the derived graph: brokers, analysts, companies, themes, reports and their relationships. The truth lives in MySQL / MongoDB. `graph rebuild` can clear and rebuild from reports; incremental projection re-aggregates edges from MySQL rather than accumulating counters in the graph.

Why: graphs are where stale and duplicate edges accumulate. Treating the graph as a projection makes “drop and rebuild” an acceptable operation, and a graph bug cannot destroy factual data.

### 3.6 Evaluation and signal research: test first, claim later

The evaluation panel implements five suites. The signal study computes revision-momentum RankIC / ICIR, quintile returns and rating-upgrade event CAR, and always shows sample period, current-constituent survivorship bias, missing transaction costs, and “not strategy performance”.

Why: the goal is to be testable, not to claim a new alpha. If a metric has not been run, it is not written; if it is not significant, that is reported too.

---

## 4. Quick start

### Prerequisites

- macOS + Docker Desktop; the model server is designed for Apple Silicon MPS.
- At least 8 GB for Docker (container limits total about 6.3 GB); the host model server needs another 4–6 GB, so a 16 GB Mac is safer.
- About 20 GB of free disk for MinIO / MongoDB / Milvus.
- `uv`, Node.js 22+, and `make`.
- Network access to Eastmoney, the DeepSeek API, and HuggingFace (first model download).
- **No report PDFs are included**: PDFs are downloaded from Eastmoney into local MinIO at runtime.

### Run it

```bash
uv sync --frozen
make env                 # generate .env with random secrets; an existing .env is not overwritten
$EDITOR .env             # set CC_LLM_API_KEY yourself (never commit the key)
make up                  # build the frontend + start compose; Nginx on 127.0.0.1:8080
make bootstrap           # migrations, MinIO buckets, Milvus collections, Neo4j constraints
make create-admin        # type the admin password in the terminal
make model-server        # in another terminal; first run downloads MinerU / BGE-M3 / reranker
```

Open <http://127.0.0.1:8080> and log in with the admin account.

`.env.example` lists every `CC_*` setting. The default LLM is DeepSeek; for local Ollama, set `CC_LLM_BASE_URL=http://host.docker.internal:11434/v1` and `CC_LLM_MODEL=qwen2.5:14b`. If `CC_LLM_API_KEY` is empty, LLM-dependent extraction, Q&A and brief generation are unavailable, but consensus and revisions still work.

### First data

1. Admin → Jobs: run `ingest_universe`, then `ingest_backfill`. Start with 10 stock codes before running all of CSI 300.
2. Run `prices_sync` for adjusted daily prices (needed by the signal study).
3. A pm/admin adds stocks to the team watchlist, or each user keeps a personal watchlist. The parse set is capped at 60 stocks.
4. Wait for the pipeline to move reports through `meta_only → pending → downloaded → parsed → extracted`; PDF parsing needs `make model-server` running.
5. On weekdays, incremental ingest runs at 07:30 and the morning-brief draft at 07:45 (with an 08:30 fallback); both can also be triggered from the UI.

### Useful commands

```bash
make logs        # follow container logs
make down        # stop compose
make migrate     # apply migrations after a code upgrade
make backup      # dump MySQL + MongoDB (run before `down -v`)
```

---

## 5. Tests and quality

### Commands

| Command | What it does |
|---|---|
| `make ci` | Full gate: ruff check + ruff format --check + mypy + pytest (all) + eslint + vue-tsc + vitest |
| `make ci-unit` | lint + `pytest -m "not integration"` + vitest; no Docker required |
| `make test` | `pytest` + `vitest` |
| `make test-infra` | start shared MySQL / Milvus / Mongo / MinIO / Neo4j test containers and print the environment variables to export |
| `make lint` | ruff / mypy / eslint / vue-tsc only |

Integration tests are marked `@pytest.mark.integration` and use testcontainers on random ports. With shared heavy containers, MySQL gets a per-pytest-session database, Milvus a per-test collection suffix, and the other services random database names / bucket prefixes. Tests never depend on today's date; `time-machine` fixes the clock.

### Test counts

These are static repository counts, not coverage:

- `grep -r "def test_" tests | wc -l` → **454** Python test functions.
- `web/src/**/__tests__/*.spec.ts` → **108** frontend `it()` cases.
- `native/model_server/tests` adds **17** model-server test functions.
- No coverage number is committed; do not read these counts as line or requirement coverage.

### Test strategy

- All external HTTP goes through `respx` or a replaced adapter; recorded samples live in `tests/fixtures/`. CI never calls Eastmoney, DeepSeek or HuggingFace.
- LLM calls use `FakeLLM`; the model server uses `FakeModelClient`; real MinerU / BGE-M3 do not run in CI.
- `tests/e2e/test_full_flow.py` uses real modules with a fake LLM / model client, running from an Eastmoney sample all the way to a published brief, and checks that running the same chain twice does not double-count.
- `.github/workflows/ci.yml` runs `make ci` on PRs and also checks that changes stay inside the task's `owned_paths`.

---

## 6. How it was built

The project is also an exercise in a multi-agent software pipeline; the development process is part of the portfolio:

```text
requirements spec → data model → architecture + OpenAPI/task contracts → review board → task split
      → DeepSeek workers in parallel (separate worktrees + branches)
      → local gate (path ownership + make ci) → CI → human merge → UAT
```

- **Claude plans and reviews**: requirements, data model, architecture and API contracts, review board, task split, final review.
- **DeepSeek V4.1 Flash implements**: workers launched through OpenCode, one git worktree and branch per task, writing code and unit tests.
- **`pipeline/pipe.py` schedules**: parallel dispatch, worktree creation, local gate; failures and CI logs go back to the same worker; only a passing task is pushed and opened as a PR.
- **Contracts first**: `contracts/openapi.yaml`, `contracts/tasks.yaml` and `planning/data-model.md` are law. A worker may change only its task's `owned_paths`, never contracts, migrations, the Makefile or CI. When a contract is contradictory, the worker writes `.pipeline/blocked.md` and stops instead of working around it.
- **Review board**: architecture, DBA, security, testing, parallel delivery, product and operations, plus a red team; all blockers had to be fixed before task splitting. See `planning/review-board.md`.
- **Decisions on record**: when the spec did not settle a question, list options, decide, write it in `planning/decisions.md` (X01–X21), then continue. Retrospectives are in `planning/retro.md`.
- **Scale**: `planning/tasks.yaml` has **29** tasks (T01–T29) across **4** waves. Wave 1 was 25 backend/frontend modules in parallel; later waves covered the brief flow, evaluation, end-to-end and security hardening.

`pipeline/` is the development scheduler, not the product's report pipeline; the product pipeline lives in `src/consensus/pipeline/`.

---

## 7. Limitations and honest notes

This is a runnable local portfolio project, not a production system. The following is either explicitly out of scope or needs your own data before it can be verified:

- **No production deployment**: single team, local Docker, local accounts. No SSO, multi-tenancy or mobile app, and no cloud deployment configuration is included. The frontend targets desktop Chrome.
- **Limited data scope**: A-share CSI 300 single-stock reports only; 2-year metadata backfill; PDFs only for watched stocks (max 60) over the latest 12 months. No Hong Kong / US / bond / industry reports, no real-time or intraday data, no email or WeChat delivery.
- **PDFs are not in the repository**: research reports are copyrighted; the repo contains code, metadata, derived fields, two truncated real-report fixtures, and recorded API samples only. To demo, download PDFs from Eastmoney into local MinIO yourself.
- **Test and demo data are not production data**: no preloaded database or screenshots are included; unit tests use `FakeLLM` / `FakeModelClient` and synthetic data, and `tests/fixtures/` contains recorded API samples plus two real-report excerpts. To see the full UI, run `ingest_*` yourself and download PDFs.
- **Evaluation sets are not committed**: the five suites exist, but the real 60-question retrieval set, 100 argument-change pairs and 50-report parser comparison must be built and reviewed after deployment. This README reports no accuracy, Hit@5, IC or CAR numbers that have not been run; the unit tests use synthetic data, recorded samples and two real-report excerpts.
- **Signal research is not strategy performance**: the design has about a 2-year sample, uses current CSI 300 constituents (survivorship bias), ignores transaction costs, and Eastmoney re-ranks forecasts by the current year, so early fiscal years may be missing. The UI and results require these caveats.
- **Entity linking is exact-match**: company names go through the A-share code table and an alias table; zero or multiple matches keep the raw text and leave `linked_code` null. No model-based name disambiguation. Themes are limited to the 40 in `contracts/rulesets/themes.yaml`; the model may not invent new ones.
- **Unmapped ratings are not guessed**: a raw rating absent from the mapping table becomes `rating_norm = null`, keeps its raw text, and appears in the admin “unmapped ratings” list.
- **Known security trade-offs**: SSE passes its token via query parameter (uvicorn runs with --no-access-log and Nginx logs only the query-less URI, so the token stays out of logs), `/docs` remains exposed in the internal deployment, and there is no short-lived ticket or multi-tenant isolation. These are recorded in `planning/decisions.md` X12 / X21.
- **UAT is yours to run**: `planning/uat-checklist.md` is the acceptance checklist; the repo does not include a record of a complete UAT run. Judge it against your own data environment and results.

---

## 8. Repository layout

```text
src/consensus/
  core/          shared foundation: config, DB, auth, LLM, model client, provenance checks, test fixtures
  api/           FastAPI app, router mounting, error handling, health aggregation
  accounts/      login, user management, personal / team watchlists
  ingest/        Eastmoney adapter, akshare market data, CSI 300 universe, metadata backfill / incremental
  analytics/     consensus snapshots, revisions, rating / target-price changes, first movers
  pipeline/      report pipeline state machine: PDF download, parse, sweep
  extract/       forecast-table parsing, LLM structured extraction, provenance checks, entity linking
  index/         chunking and Milvus writes (chunks + points)
  search/        three-way hybrid retrieval, reranking, cited Q&A (SSE)
  changes/       argument changes and unique views
  graph/         Neo4j derived projection and graph queries
  brief/         brief events, ranking, LangGraph flow, review and export
  signals/       revision momentum / breadth IC, rating-upgrade event study
  evals/         five evaluation suites and dataset builders
  ops/           jobs, health, storage usage, unmapped ratings
native/model_server/   host-native model service (MinerU / Docling / BGE-M3 / reranker)
web/src/views/         Vue pages: login, dashboard, stock, report, graph, briefs, qa, signals, evals, admin
contracts/             OpenAPI, Celery task contract, model-server internal contract, rating / theme rules
db/migrations/         MySQL migrations (append-only once pushed)
deploy/compose/        Docker Compose, Dockerfile, MySQL init scripts
deploy/nginx/          Nginx configuration
tests/                 pytest suites, recorded samples, two real-report parsed fixtures
docs/                  local development and release checklist
planning/              spec, data model, architecture, decisions, tasks, review board, UAT, retro
scripts/               .env generation and other scripts
pipeline/              agent-pipeline development scheduler (not product runtime)
Makefile               test, lint, compose and model-server entry points
```

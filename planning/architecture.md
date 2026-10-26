# 架构

> 读者：worker。看完这份文档、`planning/data-model.md`、`contracts/` 和你模块目录下的 `README.md`，就应该能独立完成任务。

## 1. 总览

```
浏览器 ──► Nginx :8080 ──┬─► /            Vue 3 静态文件（web/dist）
                         └─► /api/v1/*    FastAPI（consensus.api.app:app，uvicorn，2 进程）
                                              │
     Celery beat ─► Redis (broker) ─► Celery worker（consensus.core.celery_app）
                                              │
  MySQL 8.4 · MongoDB 7 · Redis 8.2 · MinIO · Milvus 2.5（etcd + 复用 MinIO）· Neo4j 5
                                              │ HTTP + 服务令牌
                         宿主机原生：model_server :8101（MinerU · Docling · BGE-M3 · bge-reranker-v2-m3，MPS）
```

- **模块化单体**（spec D1）：一个 Python 包 `consensus`，按业务模块分目录。API 进程和 worker 进程跑同一份代码。
- **模块之间不互相 import 业务代码**。它们只通过三种方式交互：
  1. **MySQL / MongoDB / Milvus / Neo4j 的表和集合**（结构见 `planning/data-model.md`，是契约）；
  2. **按名字投递的 Celery 任务**（`contracts/tasks.yaml`，参数和触发方是契约）；
  3. **`consensus.core` 提供的共享代码**（规划者维护，见 §4）。
- 例外：`consensus.api.app` 挂载各模块的 `router.py`（规划者已预先挂好，worker 不改 `api/`）。

## 2. 模块与目录（owned_paths 的依据）

| 模块 | 目录 | 负责 | 主要 story |
|---|---|---|---|
| core（规划者） | `src/consensus/core/` | 配置、存储客户端、事务、迁移、鉴权、错误、LLM、模型客户端、溯源校验、任务与进度、Celery app、日志、测试 fixture | 全部 |
| api（规划者） | `src/consensus/api/` | FastAPI app、路由挂载、异常处理、健康检查聚合 | 全部 |
| accounts | `src/consensus/accounts/` | 登录、`/me`、用户管理、关注列表 | US-01, US-02 |
| ingest | `src/consensus/ingest/` | 东财适配器、股票池与别名、元数据回填 / 增量、评级标准化、行情同步 | US-03, US-11（行情） |
| analytics | `src/consensus/analytics/` | 一致预期快照、预测修正、评级 / 目标价变化、首个变动券商；股票页与修正流 API | US-04 |
| pipeline | `src/consensus/pipeline/` | 研报流水线状态机：入队、下载 PDF→MinIO、调用解析→MongoDB、清扫卡住的任务；流水线状态 API | US-05 |
| extract | `src/consensus/extract/` | 盈利预测表解析、LLM 抽取、溯源校验、实体链接、写 forecasts(pdf)/points/mentions/themes/analysts；报告详情 API | US-06 |
| index | `src/consensus/index/` | 切块、写 Milvus `chunks` / `points` | US-10, US-07 |
| search | `src/consensus/search/` | 三路混合检索 + 重排、带引用问答（SSE） | US-10 |
| changes | `src/consensus/changes/` | 观点变化、独家观点 | US-07 |
| graph | `src/consensus/graph/` | Neo4j 投影（增量 + 全量重建）、图谱查询 API | US-08 |
| brief | `src/consensus/brief/` | 晨报：事件收集、打分、LangGraph 流程、复核、导出 | US-09 |
| signals | `src/consensus/signals/` | 修正动量 / 广度 IC、评级上调事件研究 | US-11 |
| evals | `src/consensus/evals/` | 五个评测套件 + 评测数据文件 | US-12 |
| ops | `src/consensus/ops/` | 任务列表 / 重试 / 取消 / 进度 SSE、存储占用、待补充评级映射 | US-13 |
| model_server | `native/model_server/` | 宿主机模型服务（独立包，不进 Docker） | US-05, US-07, US-10 |
| web | `web/` | Vue 前端；按页面目录拆任务 | 全部 |

每个后端模块目录的标准结构（骨架已建好空文件）：

```
src/consensus/<module>/
  README.md      负责什么、对外暴露什么（规划者写）
  __init__.py
  router.py      `router = APIRouter()`，只放本模块的 HTTP 接口（骨架里是空路由，已挂到 app）
  service.py     业务逻辑（纯函数优先）
  repo.py        本模块的 SQL / Mongo / Milvus / Neo4j 读写
  tasks.py       本模块的 Celery 任务（名字照 contracts/tasks.yaml）
tests/<module>/  本模块全部测试
```

需要更多文件可以在自己目录里加；**不要**在别的模块目录里加文件。

## 3. 处理流水线（Celery 任务链）

```
beat 07:30 / 19:30 ─► consensus.ingest.incremental ─► 每只新报告 upsert reports(meta_only)+forecasts(eastmoney)
                                                    └─► consensus.analytics.recompute_stock(stock_code)   （按股票去重）
                                                    └─► consensus.pipeline.enqueue_pending()
consensus.pipeline.enqueue_pending ─► 把解析关注股、12 个月内、meta_only 的报告改为 pending，逐篇投递 download_report
consensus.pipeline.download_report(report_id) ─► MinIO ─► parse_report(report_id)
consensus.pipeline.parse_report(report_id)    ─► model_server /v1/parse ─► Mongo parsed_docs ─► consensus.extract.extract_report
consensus.extract.extract_report(report_id)   ─► MySQL（forecasts pdf / points / mentions / …）
                                                    ├─► consensus.analytics.recompute_stock(stock_code)
                                                    └─► consensus.index.index_report(report_id)
consensus.index.index_report(report_id)       ─► Milvus chunks + points ─► consensus.changes.changes_report(report_id)
consensus.changes.changes_report(report_id)   ─► argument_changes ─► consensus.graph.project_report(report_id)
beat 07:45 ─► consensus.brief.generate_all() ─► 每个有关注列表的用户 generate_for_user(user_id)
beat 19:45 ─► consensus.ingest.prices_sync()
beat */10min ─► consensus.pipeline.sweep()
```

- 投递一律用 `core.tasks.enqueue(task_name, **kwargs)`（任务名字符串，见 `contracts/tasks.yaml`），**不要 import 别的模块的任务函数**。测试里 `enqueue` 被 `fake_queue` fixture 记录，不真正执行（`fake_queue.run_all()` 可以同步跑完整条链）。
- 下游阶段 index → changes → graph 的进度记在 `reports.index_status / changes_status / graph_status`（pending / done / failed），每个任务开始时检查前置条件、结束时写自己的状态；`pipeline.sweep` 重投 pending / failed（stage_attempts < 3）。投递时写 `reports.queued_at`，sweep 只重投 queued_at 早于 24 小时的，避免积压时重复投递把 Redis 撑满。
- 处理顺序：同一股票按 report_date **升序**（老报告先抽取、先索引，新报告做观点比较时上一篇已就绪）。
- Celery broker 用 Redis 的 1 号库（缓存、进度、LangGraph 检查点用 0 号库），`visibility_timeout` 12 小时；解析单独一个 worker（`-Q parse -c 1`），其余任务一个 worker（`-Q default -c 2`）。
- **唯一允许的跨模块 import**：`evals` 可以 import `consensus.search.service.search` 和 `consensus.extract.tables.parse_forecast_tables`（评测是测试工具，wave 2 在两者合并之后开发）。其他任何模块之间都不 import。
- 每个任务幂等；失败时按 data-model 的状态机写失败状态并 `raise`（Celery 不自动重试，重试由 admin 或 sweep 触发）。
- 长任务（回填、重建、评测、信号）先在 `jobs` 表建记录（`core.jobs.create`），任务里 `core.jobs.start / progress / succeed / fail`；进度同时经 `core.progress.report` 推到 Redis 频道 `progress:{job_id}`，ops 的 SSE 接口转发给前端。

## 4. `consensus.core` 接口（worker 只能用这些，不要自己建连接；`tests/core/test_contracts.py` 检查这张表里的名字都存在）

| 模块 | 接口 | 说明 |
|---|---|---|
| `core.config` | `get_settings() -> Settings`（`lru_cache`；测试里 `get_settings.cache_clear()`）；`Settings.broker_url()` | 所有配置来自环境变量 `CC_*`，见 `.env.example` |
| `core.db` | `session_scope()`（提交 / 回滚）、`get_engine()`、`db_session`（FastAPI 依赖）、`upsert_id(session, sql, params) -> int`、`reset_engines()` | SQLAlchemy Core + `text()`，会话时区 UTC。get-or-create 用 `INSERT ... ON DUPLICATE KEY UPDATE ..., id = LAST_INSERT_ID(id)` + `upsert_id` |
| `core.db.migrate` | `apply_all(url)`、`rollback_all(url)` | 迁移 runner |
| `core.mongo` | `get_db()`；常量 `PARSED_DOCS`、`EXTRACTION_RAW` | |
| `core.storage` | `put_pdf(key, data) -> sha256`、`get_object(key)`、`exists(key)`、`presigned_url(key, minutes=15)`、`report_key(stock_code, report_id)`、`reports_bucket()`、`ensure_buckets()` | MinIO；预签名用 `CC_MINIO_PUBLIC_ENDPOINT`（浏览器能访问的地址） |
| `core.vector` | `get_client() -> MilvusClient`、`chunks_name()`、`points_name()`、`ensure_collections()`、`drop_collections()`、`DENSE_DIM = 1024` | 集合 schema 由 core 建（强一致），worker 只读写 |
| `core.graphdb` | `get_driver()`、`ensure_constraints()` | |
| `core.cache` | `get_redis()`、`cached(key, ttl, fn)`、`invalidate(prefix)`、`lock(name, ttl) -> ContextManager[bool]` | Redis 键自动加前缀 `cache:` / `lock:` |
| `core.ratelimit` | `hit(key, limit, window_s) -> bool` | 固定窗口 |
| `core.progress` | `report(job_id, pct, message, status="running")`、`subscribe(job_id, timeout_s=1.0)`（空闲时 yield None） | Redis pub/sub `progress:{job_id}` |
| `core.jobs` | `create(kind, params, created_by=None, idempotency_key=None) -> int`、`start(id, celery_task_id) -> bool`、`set_progress(id, pct, msg)`、`succeed(id, result)`、`fail(id, error)`、`is_cancelled(id)`、`check_cancelled(id)`、`run_job(job_id, celery_task_id, body)`、`get(id)`、`JOB_KINDS` | 有 job 的任务一律用 `run_job` 包住主体 |
| `core.tasks` | `enqueue(name, **kwargs) -> str` | 按名字投递（parse_report 自动进 `parse` 队列） |
| `core.celery_app` | `celery_app`（任务装饰器 `@celery_app.task(name="consensus.x.y")`） | |
| `core.errors` | `AppError(code, message, status, details=None)`、`ErrorCode` | 枚举 = 契约 |
| `core.auth` | `hash_password`、`verify_password`、`create_token(user_id, role) -> (token, expires_in)`、`current_user`（只认 Bearer 头）、`current_user_sse`（**只用于 GET SSE 接口**，另外认 `?access_token=`）、`require_role(*roles)`、`CurrentUser(id, username, role)`、`ROLES` | JWT HS256 |
| `core.llm` | `complete_json(schema_name, system, user, *, temperature=0) -> dict`、`complete_text(system, user, *, temperature=0.2) -> str`、`stream_text(system, user, ...) -> Iterator[str]`、`FakeLLM`、`set_llm(fake)`、`load_schema(name)` | schema 在 `contracts/types/llm/`；不合法重试 1 次后 `AppError(LLM_SCHEMA_INVALID)`；调用失败 `AppError(LLM_UNAVAILABLE)` |
| `core.models` | `ModelClient` Protocol：`embed(texts)`、`rerank(query, docs)`、`parse(pdf, prefer="mineru")`、`health()`；`get_model_client()`、`FakeModelClient`（`parsed`、`parse_error`、`parse_by_prefer`、`rerank_fn`）、`set_model_client` | 模型服务不可达 / 401 / 5xx（除 502）→ `MODEL_SERVER_UNAVAILABLE`（稍后再试，不计失败）；413 / 422 / 502 → `UPSTREAM_ERROR`（这份输入本身有问题，计失败） |
| `core.types` | `Embedding`、`Block`、`Page`、`ParsedDocument`、`Analyst`、`Point`、`Mention`、`ReportExtraction` | 与 `contracts/internal.yaml` 一致 |
| `core.api_models` | 由 openapi 生成的 pydantic 模型（`make contracts`） | 路由 `response_model=` |
| `core.verify` | `normalize`、`quote_in_page(quote, page_text)`、`strip_refs(text)`、`numbers_in(text)`、`number_in_text(value, text, factors)`、`unverified_numbers(draft, allowed)`、`allowed_from(*texts)` | 规则见文件头：去掉标识符后**带符号**比较、百分数自动乘 100 |
| `core.ratings` | `normalize_rating(raw) -> int \| None`、`RATING_CODES` | 读 `contracts/rulesets/rating_map.yaml` |
| `core.fiscal` | `fy1(d)`、`fwd_years(d)`、`fwd_weight(d)`、`fwd_value(d, this_year_value, next_year_value)` | spec §4.4（日历年混合） |
| `core.tradedays` | `trading_days(start, end) -> list[date]`、`next_trading_day(d, days)` | 交易日历（prices 为空时用工作日） |
| `core.watch` | `parse_set()`、`team_set()`、`user_set(user_id)` | 关注集合 |
| `core.timeutil` | `utcnow()`、`today_cn()`、`to_cn(dt)`、`as_utc(dt)`、`CN` | |
| `core.serialize` | `dec(v, places=None)`、`iso(dt)`、`jsonable(v)` | Decimal → 字符串、时间 → ISO Z |
| `core.log` | `logger`、`configure()` | loguru |
| `core.pagination` | `Page[T]`、`PageParams`、`page_params` | |
| `core.testing.fixtures` / `core.testing.factories` | 见 §8 | |

## 5. HTTP 约定

- 前缀 `/api/v1`；JSON 字段蛇形；Decimal → 字符串；日期 `YYYY-MM-DD`；时间 ISO 8601 带 `Z`。
- 错误体：`{"error": {"code": "…", "message": "…", "details": {…}}}`，由 `api/app.py` 的异常处理器统一生成；pydantic 校验错误 → 422 `VALIDATION_ERROR`。
- 列表：`?page=&size=` → `{"items": [...], "total": n, "page": p, "size": s}`。
- 鉴权：`Authorization: Bearer <jwt>`；SSE 接口（浏览器 EventSource 不能带头）用 `?access_token=` 查询参数，`core.auth.current_user` 两种都认。
- 权限矩阵见 `contracts/openapi.yaml` 每个操作的 `x-roles`。

## 6. 配置与密钥

- 全部环境变量前缀 `CC_`，`.env.example` 列出全部变量；`make env` 用 `scripts/gen_env.py` 生成随机密钥。
- 生产模式（`CC_ENV=prod`）下密钥仍是示例值或长度不足 → 启动失败（`core.config` 校验）。
- 容器用 `env_file: ../../.env`；模型服务从同一个 `.env` 读 `CC_MODEL_SERVER_TOKEN`。

## 7. 前端（web/）

- Vue 3 + TypeScript + Vite + Pinia + vue-router + Element Plus + ECharts（vue-echarts）+ Cytoscape.js；API 类型从 `contracts/openapi.yaml` 生成到 `web/src/api/schema.d.ts`（`make contracts`），请求用 `web/src/api/client.ts`（规划者写好：带 token、统一错误处理、SSE 帮助函数）。
- 目录：`web/src/views/<page>/`（每页一个目录，一个任务一个或几个页面）、`web/src/components/shared/`（规划者）、`web/src/router.ts`（规划者预先注册全部页面路由，懒加载 `views/<page>/index.vue`）。
- 测试：vitest + @vue/test-utils，测试放 `web/src/views/<page>/__tests__/`；mock `client.ts`。

## 8. 测试约定

- `make ci` = ruff + ruff format --check + mypy + pytest（全部）+ eslint + vue-tsc + vitest。
- 单元测试不需要 Docker。集成测试标 `@pytest.mark.integration`，用根 `conftest.py` 的 session 级 fixture（testcontainers，随机端口，懒启动——只有用到的测试才起容器）：
  - `mysql_url`（MySQL 8.4，已跑全部迁移）+ 每个测试前 `clean_mysql`（清空除 `themes`、团队关注列表、`schema_migrations` 外的所有表）
  - `mongo_db`（每个测试一个随机库名）、`minio_conf`（随机桶前缀）、`redis_url`（每个测试 `flushdb`）、`milvus_conf`（每个测试随机集合后缀，`core.vector` 读 `CC_MILVUS_COLLECTION_SUFFIX`）、`neo4j_conf`（每个测试前清空）
  - `fake_llm`、`fake_models`、`fake_queue`（自动生效，记录 `enqueue` 调用）、`api_client`（FastAPI TestClient）、`make_user(role)`、`auth_headers(user)`
- 外部 HTTP（东财接口、akshare、PDF 下载、DeepSeek）一律用 respx 或替换适配器函数；录制样本放 `tests/fixtures/`（东财列表接口与 akshare 样本、两份真实研报的 MinerU 输出与规范化结果）。
- 测试不依赖当前日期：用 `time-machine` 固定时间。**凡是业务逻辑会读的时间列（created_at、updated_at、queued_at），应用代码写入时显式传 `utcnow()`**，不要依赖数据库 DEFAULT（time-machine 管不到数据库时钟）。
- 造数据用 `consensus.core.testing.factories`（stock、alias、broker、analyst、report、forecast、point、mention、snapshot、price、user、watch、revision），不要手写 INSERT。
- 测试环境里限速间隔和退避基数都是 0（`CC_*_MIN_INTERVAL_S=0`、`CC_RETRY_BASE_S=0`），代码里的等待一律用这些设置，不要写死 `time.sleep(2)`。
- 共享重型容器：设置 `CC_TEST_MYSQL_URL` / `CC_TEST_MILVUS_URI` 时（调度器派发时会设置），MySQL 每个 pytest 会话建自己的库、Milvus 每个测试用自己的集合后缀；没设置就各自起容器。
- Celery 任务的测试直接调用 `task.run(**kwargs)`；链路测试用 `fake_queue.run_all()`。

## 9. 部署

- `deploy/compose/docker-compose.yml`：服务和内存上限（合计约 6.3 GB）：nginx 64M、api 640M、worker 768M、worker-parse 384M、beat 128M、mysql 768M、mongo 512M、redis 384M、minio 256M、etcd 256M、milvus 1.5G、neo4j 1G（heap 512M + pagecache 256M）。Redis 和 MongoDB 开启密码；日志 json-file 轮转（10 MB × 3）。
- `make up` 起全部；`make bootstrap` 跑迁移、建 MinIO 桶、Milvus 集合、Neo4j 约束、创建首个 admin（密码由用户在终端输入）；`make model-server` 在宿主机起模型服务。
- Nginx：`/api/` 反代到 api（SSE 关闭缓冲 `proxy_buffering off`），其余走静态文件，`try_files` 回退到 `index.html`。

## 10. 架构决策

| # | 决策 | 理由 |
|---|---|---|
| A1 | SQL 用 SQLAlchemy Core + `text()`，不用 ORM | 多个 worker 写 ORM 模型会冲突；SQL 直接对照 data-model.md |
| A2 | 模块间只经表、命名任务、core 交互 | 并行开发不冲突；单体也能保持边界 |
| A3 | Celery 不自动重试；状态机 + sweep 负责恢复 | 避免重复调用 LLM 和重复解析 |
| A4 | Milvus 集合 schema 由 core 统一创建 | 索引参数、BM25 函数只定义一次 |
| A5 | 模型服务原生运行，HTTP + 服务令牌，只监听 127.0.0.1 | MPS 加速；Docker 通过 `host.docker.internal` 访问（需 `CC_MODEL_SERVER_BIND=0.0.0.0` 时只在开发机上用，并有令牌） |
| A6 | 前端类型由 openapi 生成 | 前后端字段一致 |

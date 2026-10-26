# 评审委员会记录（第 1 轮，2026-10-26）

评审员（互相独立）：首席架构师 + 安全（Claude Opus 子 agent）；DBA + 测试架构师 + 并行交付（Claude Sonnet 子 agent）；运维 + 产品（Claude Haiku 子 agent）；红队（DeepSeek Flash，OpenCode）。主席：Claude（规划者）。

## 结论
可以进入任务拆分。8 个 BLOCKER 全部接受并修改；MAJOR 除 2 条（见驳回）外全部接受；`make ci` 绿（37 个 py 测试，含容器集成测试）。

## 意见汇总（合并重复后）
| # | 严重度 | 提出者 | 标题 | 裁决 | 处理 |
|---|---|---|---|---|---|
| 1 | BLOCKER | 架构/安全 | 预签名 PDF 链接指向容器内主机名，浏览器打不开 | 接受 | `CC_MINIO_PUBLIC_ENDPOINT` + 专用预签名客户端（region 固定，不联网） |
| 2 | BLOCKER | 架构/安全 | sse-starlette 默认 `\r\n` 分隔，前端只按 `\n\n` 切 | 接受 | 契约 + README 规定 `sep="\n"`；client.ts 兼容 `\r\n` |
| 3 | BLOCKER | 架构、DBA、红队 | 观点变化在回填时基准缺失且永不修正；下游阶段无状态、无重试 | 接受 | reports 增加 index/changes/graph_status、stage_attempts；升序处理；后继重算；sweep 重投下游阶段 |
| 4 | BLOCKER | DBA、红队、架构 | 无新报告的股票没有每日快照 | 接受 | 新任务 `analytics.snapshot_daily`（beat 19:40）；重算先删后插 |
| 5 | BLOCKER | DBA、红队、架构 | `unverified_numbers` 误杀股票代码 / 沪深300 / 引用 / 日期 / 百分数，又放过反号与 0–20 | 接受 | 重写 core.verify：strip_refs、带符号比较、百分数换算；新增测试 |
| 6 | BLOCKER | 运维 | sweep 每 10 分钟重复投递积压，撑满 noeviction 的 Redis（同时是 broker） | 接受 | `queued_at` 去重（24 小时）；broker 用 Redis 1 号库；maxmemory 320 MB |
| 7 | BLOCKER | 红队 | FY1 在 5/1 切换导致远期 EPS 跳变约 3% | 接受 | 远期混合改用日历年（core.fiscal），连续性测试 |
| 8 | BLOCKER | 红队 | 登录锁定 SQL 差一（第 4 次就锁） | 接受 | data-model 改为 `IF(failed_logins >= 5, ...)` 并说明 MySQL SET 求值顺序 |
| 9 | BLOCKER | 红队 | spec 说同 sha256 不重复解析，pipeline README 说照样解析 | 接受 | 统一为复制已有 parsed_docs |
| 10 | MAJOR | 架构 | 模型服务 502/413 被当作「不可用」无限重试 | 接受 | core.models：413/422/502 → UPSTREAM_ERROR（计失败） |
| 11 | MAJOR | 架构、运维 | pm 能复核却看不到别人的待复核晨报；待复核永久占位 | 接受 | scope=review、pm 可见全部状态；20 小时 expired；drafting 30 分钟 failed |
| 12 | MAJOR | 架构 | 非 admin 启动的 job 查不到进度；US-05 AC3 无推送通道 | 接受 | getJob/jobEvents 允许 created_by；US-05 AC3 改为轮询 /pipeline/status（含 stages） |
| 13 | MAJOR | 架构、运维、DBA | 重算锁拿不到就丢更新，TTL 60 秒太短，两处键名不一致 | 接受 | 锁 900 秒 + dirty 标记重算；统一键名 |
| 14 | MAJOR | 架构、DBA | Neo4j Analyst 用 sac_no 作键会产生重复节点 | 接受 | 约束改为 em_author_id |
| 15 | MAJOR | 架构、红队 | architecture §4 的接口名与代码不一致 | 接受 | 按代码重写 §4，并加测试检查表中名字都存在 |
| 16 | MAJOR | 架构、红队 | JWT 可在任意接口经查询参数传入且被访问日志记录 | 接受 | current_user 只认 Bearer；current_user_sse 只用于 GET SSE；nginx 日志不含查询串。60 秒一次性票据：驳回（本机单团队部署，代价不值；记录在 X12） |
| 17 | MAJOR | 架构 | JobCreate params 无类型，直接 **kwargs | 接受 | tasks.yaml 每种 job 定义允许的参数；ops 校验 |
| 18 | MAJOR | 运维、DBA | Celery visibility_timeout 1 小时会重复投递长任务；解析与其他任务共用 3 个槽 | 接受 | visibility_timeout 12 小时；worker-parse（-c 1）独立 |
| 19 | MAJOR | 运维 | 内存表头数字错误、未计宿主机模型服务 | 接受 | 改表头和 spec §6 |
| 20 | MAJOR | 运维 | MPS fallback 环境变量没注入 | 接受 | .env.example + make model-server |
| 21 | MAJOR | 运维、DBA | 晨报窗口按生成时间，凌晨才解析完的事件会漏 | 接受 | 窗口按事件行 created_at（应用写 utcnow） |
| 22 | MAJOR | 运维 | 首次运行空白无指引；降级提示无页面方案 | 接受 | dev-setup 首次运行顺序；看板「数据未就绪」横幅；errorMessage() 统一提示 |
| 23 | MAJOR | 运维 | 没有备份 | 接受 | `make backup`（mysqldump + mongodump） |
| 24 | MAJOR | 运维 | 吞吐目标与串行解析矛盾 | 接受 | 目标改为 ≥ 60 篇/小时（实测），回填分批 |
| 25 | MAJOR | DBA | 前复权行情增量追加会混用复权基准 | 接受 | prices_sync 每次全区间覆盖 |
| 26 | MAJOR | DBA | rating_change 混用 PDF 与东财两种口径 | 接受 | 只用 em_rating_norm |
| 27 | MAJOR | DBA | 派生表只 upsert 会残留陈旧行（修正事件、RELATES） | 接受 | 重算先删后插；图谱按新旧公司对并集重新聚合 |
| 28 | MAJOR | DBA | 跨模块共用逻辑缺 core 帮助函数 | 部分接受 | 新增 core.tradedays、core.watch、core.db.upsert_id、core.ratelimit、core.jobs.run_job；检索与表格解析**不**移入 core，改为 evals 唯一允许的跨模块 import（X11） |
| 29 | MAJOR | DBA | 重新抽取级联删掉观点变化的上次原文 | 接受 | argument_changes 存上一论点快照列；重新抽取触发后继重算 |
| 30 | MAJOR | DBA | 测试基础设施：内存、退避真实 sleep、时间、造数据、可编程 rerank、链路执行、RedisSaver、jsdom | 接受 | 共享 MySQL/Milvus（make test-infra）、间隔与退避设置为 0、factories、FakeModelClient.rerank_fn/parse_by_prefer、fake_queue.run_all()、RedisSaver 冒烟测试、web test-setup |
| 31 | MAJOR | DBA | 60 只上限在 REPEATABLE READ 下仍可能竞态 | 接受 | 锁必须是事务第一条语句 + COUNT FOR SHARE |
| 32 | MAJOR | 红队 | 负数 EPS 的修正方向错误 | 接受 | direction = sign(new − old)，pct 除以 |old| |
| 33 | MAJOR | 红队 | rev_mom 除以股价使高价股信号被压小 | 接受 | 改为 fwd(t)/fwd(t−63) − 1，同一对日历年 |
| 34 | MAJOR | 红队 | 一致预期窗口与回退规则有歧义 | 接受 | spec §4.5 写死按 (券商, 指标, 财年) 取有该预测的最新报告、窗口含当天 90 天 |
| 35 | MAJOR | DBA | 需要 0003 迁移 | 驳回（改用直接改 0001） | 0001 尚未推送，按规则可直接修改；推送后才必须新增迁移 |
| 36 | MINOR | 多位 | infoCode / PDF 主机校验、登录先验密码、Redis/Mongo 密码、Milvus 文本长度、文档版本号不一致、QA 净化、晨报在增量之后运行、日志轮转、make migrate、create-user 重名 | 接受（create-user 重名：留给 UAT） | 见本轮修改的文件 |
| 37 | MINOR | DBA | 停牌日与指数日历对齐 | 接受 | 超额收益记 0（spec §4.7） |
| 38 | MINOR | 运维 | host.docker.internal 在 Linux 不可用 | 驳回 | 部署目标是本机 Docker Desktop（spec §3.2） |

## 本轮修改的文件
`src/consensus/core/{verify,fiscal,models,storage,auth,config,errors,vector,jobs,celery_app,db/__init__,testing/fixtures}.py`、
新增 `core/{tradedays,watch,ratelimit}.py`、`core/testing/factories.py`；`db/migrations/0001_init.up.sql`、`db/neo4j/0001_constraints.cypher`；
`contracts/openapi.yaml`、`contracts/tasks.yaml`；`planning/{spec,data-model,architecture,constitution}.md`；各模块 README（「评审修订」一节）；
`deploy/compose/docker-compose.yml`、`deploy/nginx/nginx.conf`、`.env.example`、`scripts/gen_env.py`、`Makefile`、`docs/dev-setup.md`；
`web/src/{api/client.ts,components/shared/format.ts,test-setup.ts}`、`web/vite.config.ts`；`tests/core/*`。

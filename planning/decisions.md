# 决策目录

开发过程中遇到用户没有指定的问题时，Claude 先列方案、自己决定，再记录在这里，然后继续推进，不停下来询问。用户随时可以要求推翻某条决策。
设计阶段的决策见 `planning/spec.md` §9（D1–D11）；架构决策见 `planning/architecture.md`；评审意见的裁决见 `planning/review-board.md`。

格式：编号 · 日期 · 问题 · 方案 · 决定 · 理由 · 何时需要重新考虑

---

### X01 · 2026-10-26 · 项目名与 GitHub 账号
- 方案：A cyron-consensus；B cyron-street / cyron-sellside
- 决定：A，仓库私有，建在当前 gh 登录账号 zechen981013 下（git 提交作者仍是 Cyrus72295）
- 理由：与 cyron-veritas、cyron-nexus 同一系列；gh 只登录了这一个账号
- 重新考虑：用户想换名字或换账号时

### X02 · 2026-10-26 · 共享基础库 `consensus.core` 谁来写
- 方案：A 作为 wave 1 任务派给 worker，其余模块对着 Protocol 写；B 规划者在骨架阶段直接实现并测试
- 决定：B
- 理由：core 是所有模块的地基（连接、事务、鉴权、LLM、模型客户端、校验、测试 fixture），跨模块的约定都在这里；cyron-nexus 的经验是共享文件出问题时多个 worker 会各自绕过。它不是业务逻辑，规划者写更稳
- 重新考虑：core 需要大改时，作为单独任务派发

### X03 · 2026-10-26 · briefs.user_id 外键 ON DELETE CASCADE 被 MySQL 拒绝
- 方案：A 去掉生成列 active_user，改用应用层检查；B 外键改 RESTRICT
- 决定：B（推送前修改 0001，未推送所以允许）
- 理由：MySQL 禁止生成列的基列外键使用 CASCADE/SET NULL；用户只停用不删除，RESTRICT 符合语义；唯一约束保留在数据库层更可靠
- 重新考虑：需要硬删除用户时

### X04 · 2026-10-26 · MinIO 镜像
- 问题：Docker Hub 的 `minio/minio` 已不再提供镜像（拉取被拒）
- 方案：A 用旧版本 tag；B 用社区构建 `pgsty/minio`（cyron-nexus 也在用）
- 决定：B（测试和 compose 都用 `pgsty/minio:latest`）
- 重新考虑：MinIO 官方恢复发布或社区镜像停更时

### X05 · 2026-10-26 · Milvus 一致性级别
- 问题：默认 Bounded 一致性下，刚插入的数据马上检索可能查不到（测试里复现）
- 决定：集合用 `consistency_level="Strong"`
- 理由：数据量小（几十万块），强一致的延迟代价可以忽略；避免「刚索引的报告问答查不到」
- 重新考虑：数据量上百万、检索延迟成为瓶颈时

### X06 · 2026-10-26 · MinerU 4 的调用方式
- 问题：MinerU 4 的 CLI 改成了「文档库」模式，只输出 Markdown；`mineru[core]` extra 不存在
- 方案：A 降级到 MinerU 2.x；B 用 4.x 的 Python API `mineru.parser.parse(tier="standard")` + `render_content_list`
- 决定：B，依赖写 `mineru>=4.0,<5`
- 实测（本机 M1 Pro，两篇真实研报）：6 页 19.7 秒、5 页 40.9 秒（首次加载模型约 80 秒）；盈利预测表 HTML 完整；内部用 multiprocessing spawn，必须在 `__main__` 保护下或服务进程里调用
- 重新考虑：解析速度 < 100 篇/小时或表格质量不够时，对比 basic tier 或 Docling

### X07 · 2026-10-26 · 研报元数据来源
- 问题：akshare `stock_research_report_em` 丢掉了券商原始评级、目标价、分析师编号、页数、上一年预测；而且东财按当前年份重排预测，老报告早期财年的预测不存在
- 方案：A 继续用 akshare；B 直接调用 akshare 内部调用的同一个公开 JSON 接口 `reportapi.eastmoney.com/report/list`
- 决定：B（仍是公开 API，不爬网页，限速）；字段映射写进 spec §4.3a；forecasts 只 upsert 永不删除；信号研究的目标财年规则写进 spec §4.7
- 重新考虑：接口变更或被限制时

### X08 · 2026-10-26 · 分析师主键
- 方案：A 只用 PDF 里的 SAC 编号（只有解析过的报告才有）；B 用东财元数据 `author` 里的编号（所有报告都有），SAC 编号 PDF 抽到后回填
- 决定：B（推送前修改 0001：analysts.em_author_id 唯一非空，sac_no 可空唯一；reports 增加 broker_rating_raw、target_price_source、page_count）
- 理由：图谱和分析师统计覆盖全部报告，而不只是 60 只解析股票

### X09 · 2026-10-26 · 远期 EPS 的混合年份
- 问题：按 FY1 标签混合会在每年 5 月 1 日跳变约 3%（红队发现）
- 决定：按日历年 (d.year, d.year+1) 混合；FY1 只用于显示和分组
- 重新考虑：改用 TTM 口径时

### X10 · 2026-10-26 · 测试容器共享
- 问题：每个 worktree 的 pytest 各起 MySQL + Milvus（约 2.5 GB），并行门禁会撑爆 8 GB 的 Docker
- 决定：`make test-infra` 起一套共享 MySQL（每会话独立库）和 Milvus（每测试独立集合后缀）；Redis / Mongo / MinIO / Neo4j 仍每会话私有（轻量，或无法按测试隔离）
- 重新考虑：Docker 内存调大到 16 GB 以上时

### X11 · 2026-10-26 · evals 的跨模块依赖
- 方案：A 把检索和表格解析移入 core；B 允许 evals 唯一例外 import search.service.search 与 extract.tables.parse_forecast_tables，并放在 wave 2
- 决定：B
- 理由：两者是各自模块的核心业务逻辑，移入 core 会让规划者承担业务实现；evals 是测试工具，wave 2 时两者已合并
- 重新考虑：出现第二个需要跨模块调用的地方时

### X12 · 2026-10-26 · SSE 鉴权
- 方案：A 60 秒一次性票据接口；B 只在 GET SSE 接口接受查询参数 token + nginx 日志去掉查询串
- 决定：B
- 理由：单团队本机部署；票据要多一个接口、一张表或 Redis 键和前端流程，收益小
- 重新考虑：多团队或公网部署时

### X13 · 2026-10-26 · wave 1 并行度
- 机器：M1 Pro 16 GB，Docker 8 GB；共享 MySQL + Milvus 约 2 GB 常驻
- 决定：`--parallel 12 --gate-parallel 3`（worker 自己跑测试时也会起 Redis / Mongo / MinIO 小容器，20 个并行有 OOM 风险）
- 重新考虑：wave 1 期间 `docker stats` 显示余量充足时，wave 2/3 提高到 20

### X14 · 2026-10-26 · wave 1 首次派发：worker 全部在主仓库里改文件
- 现象：派发 5 分钟后主仓库出现 19 个修改、26 个新文件；worktree 里没有任何改动；worker 第一次读文件就用主仓库的绝对路径
- 根因（已复现）：opencode 2.1.4 按环境变量 `$PWD` 确定项目目录，pipe.py 只设置了 `cwd=worktree`，`PWD` 继承自调度器（主仓库）。
  对照实验：同一命令 PWD 继承 → 文件写到主仓库；PWD=worktree → 写到 worktree。另外 stdin 未关闭时 `opencode run` 会挂起
- 处理：立即停止派发、杀掉全部 worker；主仓库改动打包到 /tmp/cc_stray_wave1.tgz 后还原（没有任何提交落到 main，reflog 干净）；
  pipe.py 的 worker 启动和 run() 都显式设置 `PWD=<cwd>`、worker stdin 用 DEVNULL；同样修补模板 ~/PycharmProjects/agent-pipeline
- 预防：每次派发后 3 分钟检查主仓库 `git status` 是否干净
- 重新考虑：opencode 再次改变目录解析方式时

### X15 · 2026-10-26 · wave 1 门禁大面积失败（测试基础设施）
- 现象：25 个任务中 11 个 blocked、9 个门禁失败；worker 自己的测试全绿，失败都在 tests/core 的集成测试
- 根因（worker 的 blocked.md 诊断正确）：① 3 个门禁 + 十几个 worker 同时起 Mongo / Neo4j / MinIO 容器，Docker VM 8 GB OOM（exit 137）；
  ② MongoDbContainer 带 root 用户时，初始化阶段的临时 mongod 让就绪判定竞态（Connection reset by peer）；③ RedisSaver 测试第二个实例漏了 setup()
- 处理：Mongo、MinIO 也改为共享测试容器（make test-infra），私有回退改为 ping 就绪；测试补 setup()，brief README 写明每个 saver 都要 setup()；
  派发并行降为 --parallel 10 --gate-parallel 2
- 另：T07 发现执业证书编号是 S + 13 位（契约写成 12 位）→ 新增迁移 0003（0001 已推送，不能改）和 schema 修正

### X16 · 2026-10-26 · 问答流式输出与「先校验再展示」的冲突
- 问题：/qa 按 spec 流式发 token，但 token 在校验之前已经显示（constitution 8）
- 方案：A 不流式，校验后一次性返回；B 继续流式，但前端把流式文本标为「草稿·校验中」（灰色），done 到达后用 done.answer 整体替换；fallback 时显示 fallback 文本
- 决定：B（用户体验 + 规则 8 的实质：未校验内容不作为答案呈现）
- 重新考虑：用户反馈草稿闪烁干扰阅读时改为 A

### X17 · 2026-10-26 · Neo4j 测试容器也共享
- 问题：5 个 `pipe fix` 与派发门禁同时运行，约 7 个门禁各起一个 Neo4j（约 1 GB），启动超时 → web 任务门禁失败
- 决定：Neo4j 共享（make test-infra），`neo4j` fixture 用跨进程文件锁让各 worktree 的 Neo4j 测试轮流执行（它们会清空整个库）；
  以后 `pipe fix` 串行或最多 2 个并发

### X18 · 2026-10-26 · 评审分级与成本取舍（wave 1 收尾）
- 取舍：T01、T07 用 Sonnet 逐行评审（高风险），其余用 DeepSeek 评审；T07 第二轮修复（分隔符循环剥离、引文最短 8 字、预测数字须与指标关键词同行）由我读 diff 确认而不再请 Sonnet 复审
- 取舍：T15 的「IC/CAR 入库转 Decimal」评审意见驳回——契约类型为 number，契约优先
- 已解决：T01 登录限流只看到代理 IP → main 上已信任 nginx X-Forwarded-For
- 延后（SHOULD-FIX）：T14 checks.py 未知股票代码的 `##` 小节按全部事件校验数字（T26 评审时重点看）；T14 新报告事件仅来自 initiate、跨日变化比较；T01 enqueue 在提交后；T07 Mongo extraction_raw 写失败无测试
- 重新考虑：若 T26 评审发现 edit_approve 路径数字校验有漏洞，回头修 T14

### X19 · 2026-10-26 · wave 2 并行度
- P=2、G=2（Docker 内存 8 GB，见 X17）；`pipe fix` 并发≤2（并发写 .pipeline/state.json 曾导致一次 FileNotFoundError，重跑即可）

### X20 · 2026-10-26 · 提高 worker 并发（用户指示）
- 用户：尽量多 worker 同时干活。决定：`--parallel` 按任务数拉满（不再限 2）；瓶颈是门禁（Docker 8 GB），所以 `--gate-parallel` 保持 2；`pipe fix` 并发最多 3（并发写 state.json 竞态用重跑兜底）
- 剩余可并行的工作很少（只剩 T28 和修复）；可把延后的 SHOULD-FIX 整理成追加任务，让 DeepSeek 不闲着

### X21 · 2026-10-27 · 最终安全审查（Sonnet）处置
- 采纳并派发 T29：SSE token 访问日志（改 --no-access-log，不做短期 ticket，成本取舍；12h JWT 泄露风险记录在案）、QA 证据净化、fullmatch 校验、env 默认 prod、CSP 与 DOMPurify 禁 img
- 不改：pm/admin 可看他人草稿晨报、owner 可自批——spec 设计如此（团队复核流程）；/docs 暴露——内部部署，延后

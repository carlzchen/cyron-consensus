# 每波复盘

每波合并后写 3–5 行：出了什么问题、根因、改了什么（流程 / 契约 / AGENTS.md / pipe.py）。反复出现的问题提升为 AGENTS.md 或 constitution 的规则。

## 第 1 波 · 首次派发中止（2026-10-26）
- 12 个 worker 全部把改动写进主仓库：opencode 2.1.4 用 `$PWD` 而不是进程 cwd 决定项目目录（X14）。
- 修复 pipe.py（PWD + stdin=DEVNULL），模板同步修复；没有提交落到 main。
- 规则：派发后 3 分钟内检查主仓库是否干净；环境问题优先于代码问题（第一个项目已有的教训再次应验）。

## 第 1 波 · 第二次派发（2026-10-26）
- 6 个 PR、11 blocked、9 门禁失败。根因几乎都是规划者的测试基础设施（Docker 内存、Mongo 就绪竞态、RedisSaver 测试漏 setup），不是 worker 代码。
- worker 的 blocked.md 质量很高：定位到 testcontainers 源码行号、给出可执行修法。按规则停下而不是乱改受保护文件——流程起作用了。
- 规则：共享一切能共享的测试容器；门禁并行按 Docker 内存算（8 GB → 2）。

## 第 1 波 · 合并（2026-10-26）
- 25 个 PR 全部评审、修复、集成检查后按序合并，main 上 make ci 绿（479 python + 108 web）。累计 DeepSeek 花费约 29 元。
- 集成检查只抓到 1 个接缝问题：T09 测试硬编码 broker_id==1，共享库自增 id 不为 1（测试隔离假设）。
- 评审：DeepSeek 评审对 9 个 PR 找到 1 个真 MUST-FIX（T15 混合财年路径漏了 <3 家券商规则）；Sonnet 对 T07 找到 3 个真问题（分隔符单次替换可绕过、1 字引文通过、回退数字未绑定指标）。规则：LLM 输出校验类代码一律让强一点的模型逐行看。
- 并发 `pipe fix` 写 state.json 竞态（tmp 文件共用）→ 失败重跑；待 pipe.py 加锁（低优先级）。

## 第 2–4 波与最终审查（2026-10-27）
- T26 评审（Sonnet）发现 4 个真问题：审批竞态（mark_* 返回值被忽略）、校验只在 service 层、人工编辑的无编码 `##` 小节可绕过数字校验、空白 final_md。已修。教训：人工编辑路径要和 LLM 路径走同一套校验，且校验要放在不可绕过的位置。
- T28 端到端首版断言过弱（只断言非空）。教训：e2e 必须断言具体值（一致预期的 Decimal、逐点 verified、晨报引文能解析）。
- 最终安全审查：T29 修 SSE token 入访问日志、QA 证据净化、fullmatch 校验、env 默认 prod、CSP。其中「env 默认 prod」若不核对 compose / gen_env 会让从零 `make up` 起不来（评审抓到：minio access key 过短）——安全加固类变更必须核对部署路径。
- converge 检查发现 T12 rebuild 测试没预置陈旧数据（T30 补）。
- 未做：在这台机器上实跑整套 compose（Docker 8 GB 且被另一项目的 nexus 容器占用）；只验证了 compose config 与 prod 配置加载，留给 UAT。

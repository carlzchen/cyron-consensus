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

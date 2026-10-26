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

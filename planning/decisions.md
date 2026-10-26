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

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

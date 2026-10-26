# brief：晨报（US-09）

spec §4.13。LangGraph StateGraph + `langgraph.checkpoint.redis.RedisSaver`（`RedisSaver.from_conn_string(settings.redis_url)`，启动时 `setup()`），thread_id = `brief-{id}`。

## 流程
`collect(代码) → rank(代码) → draft(LLM brief_draft) → verify(代码) → [不通过且 attempts < 2 → draft] → [仍不通过 → template] → review(interrupt) → publish|reject`
- collect：用户的关注集合 = 个人列表 ∪ 团队列表。窗口：上一份 published 晨报的 window_end（没有 → now − 24h）到 now。
  事件来源与阈值见 spec §4.13（revision_events、consensus_snapshots 前后两个交易日比较、argument_changes（new/dropped/unique）、
  mentions 新关系：该公司对在窗口前没有任何 verified mention）。facts 里放所有可能用到的数字（Decimal 字符串）。
  event_id = e1, e2…（按打分降序后编号）。
- rank：spec 的分值；同一股票合并，按总分排序取前 15 只股票；没有事件 → 直接生成「过去一天关注股票无重要变化」的模板文本。
- draft：`complete_json("brief_draft", …)`，prompt `brief/prompts/draft.v1.md`（你写）。渲染 markdown：`# 晨报 YYYY-MM-DD` + summary +
  每只股票一节 `## 名称（代码）` + text，引用 `[e3]` 渲染为 `[e3]` 原样（前端把它变成链接）。
- verify：`core.verify.unverified_numbers(md, 所有事件 facts 里的数字)` 为空，且所有 `[eN]` 在事件里、event_ids 属于该股票。
- template：每个事件一行，固定格式，`used_fallback = 1`。
- review：`interrupt({...})` 前把 briefs.status 改成 pending_review、写 draft_md、events_json、verification_json、audit(generate)。
  `POST /briefs/{id}/review` 用 `Command(resume={...})` 恢复；edit_approve 的 final_md 先过 verify（不通过 422 BRIEF_NUMBER_MISMATCH，不恢复线程）。
- publish：status = published、final_md、reviewer、reviewed_at、audit(approve 或 edit+approve)；reject：status = rejected、audit(reject)。
- 任何节点异常 → status = failed、error、audit(fail)。

## 任务
- `consensus.brief.generate_all()`：对所有关注集合非空的活跃用户：已有进行中晨报的跳过；否则插入 briefs(drafting) 并投 generate_for_user。
- `consensus.brief.generate_for_user(brief_id)`：运行图到 interrupt。
## HTTP
契约 `/briefs*`。POST /briefs：插入 drafting（唯一冲突 → 409 BRIEF_IN_PROGRESS）→ 投任务 → 202。

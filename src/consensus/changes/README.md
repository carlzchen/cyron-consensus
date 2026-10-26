# changes：观点变化与独家观点（US-07）

算法：spec §4.10（**照写**）。表：data-model.md#argument_changes、#points。向量：Milvus `points` 集合（index 模块写入）。

## 任务 `consensus.changes.changes_report(report_id)`
1. r′ = 同一 broker、同一 stock、report_date < r.report_date 且 ≥ r.report_date − 365 天、status = extracted 的最近一篇（同日取 report_id 大者）。
2. 对 r 的每个 verified point：Milvus points 集合 dense 检索 `report_id == r′ and kind == p.kind and verified == true` top 3 →
   rerank(p.text, [候选 text]) → 最高分 ≥ 0.5 → `complete_json("argument_judge", …)`（prompt `changes/prompts/judge.v1.md`）
   得 label；否则 new。一个旧论点可以被多个新论点匹配。
3. r′ 中没有被匹配的 verified 论点 → dropped（change_key `dropped:{prev_point_id}`）。
4. 独家观点：p 与「其他券商、同一股票、r.report_date 前 90 天内」的 verified points（Milvus 过滤 `broker_id != b`）top 5 rerank 最高分 < 0.3 → is_unique_view。
5. 删除本报告旧行再插入（一个事务）；然后 `enqueue("consensus.graph.project_report", report_id=…)`。
6. 未 verified 的 point 不参与、不写行。r′ 不存在 → 全部 new，baseline = none。
## HTTP
`GET /stocks/{code}/unique-views?days=90`：is_unique_view = 1 的论点，report_date 倒序。


## 评审修订（2026-10-26，优先于本文前面的内容）
- r′ 的条件改为 `status = extracted AND index_status = done`；没有 → baseline none。
- 写行时把上一篇论点的 kind / text / quote / page 写进 prev_kind / prev_text / prev_quote / prev_page。
- 完成后 changes_status = done；然后做「后继重算」（spec §4.10）；失败 → changes_status = failed、stage_attempts + 1。
- 新报告的 changes 依赖自己 index done：index_status ≠ done 时直接返回（sweep 之后会再投）。

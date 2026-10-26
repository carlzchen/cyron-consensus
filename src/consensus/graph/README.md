# graph：Neo4j 产业链与主题图谱（US-08）

模型：spec §4.11。Neo4j 是 MySQL 的派生投影。只统计 verified 且 linked_code 不空的 mentions。

## 任务
- `consensus.graph.project_report(report_id)`：MERGE Report、Broker、Analyst（有 sac_no 的用 sac_no，没有用 `em:{em_author_id}` 作 sac_no 属性值）、
  Company（covered + linked）、Theme；MERGE BY / COVERS / MENTIONS / WORKS_AT 边；然后对受影响的公司对**按 MySQL 重新聚合**
  RELATES（evidence_count = 不同 mention 数、broker_count = 不同券商数、first_seen / last_seen = 报告日期）与 IN_THEME
  （evidence_count = 该公司被标该主题的报告数）。必须幂等（重复执行结果相同）。
- `consensus.graph.rebuild(job_id)`：`MATCH (n) DETACH DELETE n` → `core.graphdb.ensure_constraints()` → 按 report_date 顺序对全部 extracted 报告投影（UNWIND 批量，每批 200）。
## HTTP
契约 `/graph/*`。节点 id：`company:{code}`、`theme:{code}`。150 节点上限按 evidence_count 降序截断。
`/graph/path`：`shortestPath((a)-[:RELATES*..3]-(b))`；`/graph/evidence` 直接查 MySQL mentions（verified=1）join reports/brokers。
公司不在图里 → 404 GRAPH_NODE_NOT_FOUND（但 stocks 里存在的公司在 `/related` 返回空列表）。


## 评审修订（2026-10-26，优先于本文前面的内容）
- Analyst 节点以 `em_author_id` 为键（约束已改），sac_no 只是属性。
- project_report：先删除该 Report 节点的 MENTIONS 边，记下删除前后涉及的所有公司对，按 MySQL 重新聚合这些公司对的 RELATES
  （evidence_count = 0 时删除该边）和受影响公司的 IN_THEME。完成后 graph_status = done（失败 → failed、stage_attempts + 1）。
- 前置：changes_status = done，否则直接返回。

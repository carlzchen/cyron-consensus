# index：切块与 Milvus 写入（US-10、US-07）

没有 HTTP 接口（`router.py` 不存在，不要创建）。

## 切块（`index/chunking.py`，纯函数）— spec §4.12
- 输入 Mongo parsed_docs 的 blocks。跳过 header / footer / 空文本块；跳过最后几页里标题含「免责声明」「分析师声明」「评级说明」
  「投资评级标准」之后的所有块（法律声明不进索引）。
- 表格块单独成块：`text = (最近的 title 块文本) + "\n" + block.text`，block_type = table，超过 4000 字截断。
- 其他块在同一个 title 之下按顺序合并，累计到 ≥ 500 字就切；遇到新 title 必须切；块不跨 title。page_start/page_end 取首尾块页码。
- chunk_id = `{report_id}:{n}`，n 从 0 开始。
## 写入
- `core.models.get_model_client().embed(texts)` → dense + sparse；Milvus `core.vector.chunks_name()` 先
  `delete(filter=f'report_id == "{id}"')` 再 insert（字段见 data-model.md#milvus-25；report_date 为 yyyymmdd 整数）。
- points：本报告 verified = 1 的 points（MySQL），embed `text`，写 `core.vector.points_name()`（同样先删后插）。
## 任务
`consensus.index.index_report(report_id)`：报告必须是 extracted（否则直接返回）；完成后 `enqueue("consensus.changes.changes_report", report_id=…)`。


## 评审修订（2026-10-26，优先于本文前面的内容）
- 开始前校验 report_id 格式（`^[A-Z]{2}\d{8,30}$`）再拼进 Milvus 过滤表达式。
- 成功：`index_status = done`（同时写 updated_at）后投递 changes_report；失败：index_status = failed、stage_attempts + 1，然后 raise。
- 表格块截断到 3000 字（Milvus text 字段 16384 字节）。

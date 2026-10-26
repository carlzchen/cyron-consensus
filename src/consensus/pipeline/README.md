# pipeline：研报流水线状态机（US-05）

状态机和领取方式见 data-model.md#reports。解析关注股集合 = `SELECT DISTINCT stock_code FROM watchlist_items`。

## 任务
- `consensus.pipeline.enqueue_pending()`：把「股票在解析集合、report_date ≥ today_cn − parse_window_days、status = meta_only、
  pdf_url 不空」的报告改成 pending，并对每篇 `enqueue("consensus.pipeline.download_report", report_id=…)`（按 report_date 倒序）。
- `download_report(report_id)`：领取 pending → downloading；httpx GET pdf_url（超时 60 秒，限速 ≥ pdf_min_interval_s，用 Redis
  记录上次下载时间 `pipeline:last_pdf`）；校验：HTTP 200、内容以 `%PDF` 开头、≤ 50 MB，否则 download_failed（attempts+1，
  last_error）。成功：`core.storage.put_pdf(report_key(code, id), bytes)` → 写 pdf_sha256、pdf_size、pdf_object_key、
  status = downloaded，`enqueue("consensus.pipeline.parse_report", ...)`。
  **同一 sha256 已有别的报告 extracted**：仍然解析（不同 report_id 的内容可能相同但元数据不同），不做特殊处理。
- `parse_report(report_id)`：领取 downloaded → parsing；`core.models.get_model_client().parse(pdf)`（MinerU 优先，服务端兜底
  Docling）；成功 → Mongo `parsed_docs` 替换写入（文档形状 data-model.md#parseddocs，`_id = report_id`，加 created_at），
  `reports.parser`、`page_count` 更新，status = parsed，`enqueue("consensus.extract.extract_report", ...)`；
  AppError(MODEL_SERVER_UNAVAILABLE) → 回到 downloaded（不计失败，等 sweep 重试）；其他异常 → parse_failed。
- `sweep(job_id?)`：卡在 downloading/parsing/extracting 超过 30 分钟 → 回退（downloading→pending、parsing→downloaded、
  extracting→parsed）；`*_failed` 且 attempts < 3 → 回到对应稳定状态并重投；再对 pending / downloaded / parsed 的报告重投对应任务
  （每类最多 200 篇）。结果统计写 job（有 job_id 时）。

## HTTP
`GET /pipeline/status`：各状态计数（全部状态都要有键）、解析集合、parse_limit、window_days。

## 测试要点
并发领取（两个线程同时 download 同一篇，只有一个真的下载）；非 PDF 内容；超大文件；模型服务不可用不计失败；sweep 的三种回退。


## 评审修订（2026-10-26，优先于本文前面的内容）
- enqueue_pending 按 (stock_code, report_date) **升序**投递；每次投递任务时写 `reports.queued_at = utcnow()`。
- 去重：同一 pdf_sha256 已有报告 parsed / extracted → 把它的 parsed_docs 复制一份（_id 换成本 report_id）、parser 同步，直接 parsed，
  不调用模型服务。
- 下载只允许 host = `pdf.dfcfw.com` 的 https 链接，`follow_redirects=False`（3xx 视为失败）；report_id 先校验格式。
- parse_report 错误：AppError(MODEL_SERVER_UNAVAILABLE) → 回到 downloaded、不计失败；AppError(UPSTREAM_ERROR)（413 / 422 / 502）→
  parse_failed、attempts+1。
- sweep：① 卡住的 downloading / parsing / extracting 超过 30 分钟回退；② pending / downloaded / parsed 且 queued_at 为空或早于 24 小时
  才重投（每类最多 200 篇）；③ *_failed 且 attempts < 3 重投；④ 下游阶段：extracted 且 index_status ∈ (pending, failed) 且 stage_attempts < 3
  且 updated_at 早于 30 分钟 → index_report；index done 且 changes ∈ (pending, failed) → changes_report；changes done 且 graph ∈ (pending,
  failed) → project_report。
- GET /pipeline/status 增加 `stages`（9 个键 index_pending … graph_failed，只统计 extracted 报告）。

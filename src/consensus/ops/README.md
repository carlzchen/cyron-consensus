# ops：任务、健康检查、存储、待补充映射（US-13）

## HTTP
- `/healthz`：逐项检查（每项 2 秒超时，异常 → ok=false + detail 为异常类名）：mysql `SELECT 1`、redis `PING`、mongo `ping`、minio
  `bucket_exists`、milvus `list_collections`、neo4j `RETURN 1`、model_server `ModelClient.health()`、llm（只看 api key 是否配置）。
  ok = mysql 与 redis 都 ok；否则 503。
- `/jobs*`：列表倒序；createJob 按 contracts/tasks.yaml 的 `job_kinds`：admin_startable=false → 422；`core.jobs.create(kind, params, created_by)`
  → `enqueue(task, job_id=id, **params)` → 写 celery_task_id → 202。retry：failed → queued（清 error、progress=0、started/finished 置空）再投；
  cancel：queued|running → cancelled，`celery_app.control.revoke(celery_task_id, terminate=False)`。
- `/jobs/{id}/events`：SSE（sse-starlette），见契约描述；用 `core.progress.subscribe`。
- `/admin/storage`：MinIO 桶对象总大小与数量、Mongo `dbStats.dataSize`、MySQL `information_schema.tables` 当前库 data+index、Milvus 两个集合 row_count、`shutil.disk_usage("/")`.free。
- `/admin/unmapped-ratings`：em_rating_raw 非空且 em_rating_norm 为空（source=eastmoney）∪ pdf 同理，按 raw 分组计数降序。
## 任务
`ops/tasks.py` 不定义任务（保持空）。


## 评审修订（2026-10-26，优先于本文前面的内容）
- getJob / jobEvents：admin 看全部；其他用户只能看自己 created_by 的 job，否则 404 JOB_NOT_FOUND。jobEvents 用 `core.auth.current_user_sse`。
- createJob：按 contracts/tasks.yaml job_kinds.<kind>.params 校验 params（未知键、job_id 键、类型不对 → 422 VALIDATION_ERROR）。
- cancel：置 cancelled 并 revoke；长任务在每个单元之间调用 core.jobs.check_cancelled 自己停下。
- /admin/storage 的 disk_free_bytes 是容器所在磁盘（Docker VM），字段说明里注明。

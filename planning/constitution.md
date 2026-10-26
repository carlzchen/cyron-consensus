# Constitution（不可违反的规则，所有 worker 必读）

1. Python 3.12；前端 Node 22 + Vue 3 + TypeScript。只用 `uv.lock` / `web/package-lock.json` 已锁定的依赖，不改依赖清单；缺依赖写 `.pipeline/blocked.md`。
2. 只改自己任务的 `owned_paths`；只在自己的 worktree 里用相对路径工作；不在 main 上提交；不 push、不开 PR。
3. 契约是法律：HTTP 路径、字段、类型、错误码完全照 `contracts/openapi.yaml`；模块间调用只用 `contracts/python` 里的类型和 `consensus.core` 里已定义的接口（Protocol）。
4. 错误一律抛 `consensus.core.errors.AppError(code, message, status)`，`code` 只能用 `ErrorCode` 枚举里的值（枚举 = 契约，有回归测试）。
5. 存储只经 `consensus.core` 的客户端：MySQL 用 `core.db.session_scope()`；MongoDB 用 `core.mongo.get_db()`；MinIO 用 `core.storage`；Milvus 用 `core.vector`；Neo4j 用 `core.graphdb`；Redis 用 `core.cache`。不要自己建连接。
6. LLM 只经 `core.llm.complete_json(schema, prompt, ...)` / `core.llm.complete_text(...)`；嵌入、稀疏向量、重排、解析只经 `core.models.ModelClient`。测试只用 `FakeLLM` / `FakeModelClient`。
7. 数字：金额、预测值、比例在 Python 里用 `Decimal`，MySQL 用 `DECIMAL`，JSON 里是字符串；统计计算（IC、CAR）可在 numpy 里用 float，结果入库前转 `Decimal`。时间一律带时区（UTC 存储，Asia/Shanghai 展示）；交易日用 `date`。
8. **数字由代码计算，LLM 只抽取和写作**。LLM 输出的引用和数字必须经过 `consensus.core.verify` 校验后才能入库或展示（spec §4.9）。
9. CI 不联网：外部 HTTP（东财、akshare、PDF、DeepSeek）用 respx 或 `tests/fixtures/` 里录制的样本；需要容器的测试标 `@pytest.mark.integration`，只用根 `conftest.py` 提供的共享 fixture（随机端口、按测试生成库名 / 集合名 / 桶前缀）。
10. 先写失败的测试；任务里每条 acceptance 和 edge_case 都有测试；不准删测试、跳过测试或放宽断言让检查变绿。
11. 日志用 `loguru`（`core.log.logger`），不用 `print`；不记录 PDF 正文、密码、令牌。
12. 鉴权：除 `/api/v1/auth/login` 和 `/api/v1/healthz` 外，所有 HTTP 接口用 `core.auth.current_user` 依赖；角色检查用 `core.auth.require_role(...)`；用户只能读写自己的个人关注列表（别人的返回 404 `WATCHLIST_NOT_FOUND`）。
13. 后台任务只能注册在自己模块的 `tasks.py` 里，任务名 `consensus.<module>.<name>`；任务必须幂等（重复执行结果相同），进度用 `core.progress.report(job_id, pct, message)`。
14. 研报 PDF、解析全文、个人数据不进 git；测试样本只用 `tests/fixtures/` 里已经提交的脱敏片段。

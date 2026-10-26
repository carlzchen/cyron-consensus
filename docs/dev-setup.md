# 本地开发

## 准备
```bash
uv sync --frozen                 # Python 依赖（不含模型）
cd web && npm ci && cd ..        # 前端依赖
make env                         # 生成 .env（随机密钥）；CC_LLM_API_KEY 由你自己填
```

## 测试（worker 开发时只跑自己的）
```bash
uv run --frozen pytest tests/<module>/ -q                 # 你的模块
uv run --frozen pytest tests/<module>/ -q -m "not integration"   # 不需要 Docker 的部分
uv run --frozen ruff check src/consensus/<module> tests/<module>
uv run --frozen mypy src/consensus/<module>
cd web && npx vitest run src/views/<page> && npx eslint src/views/<page>
```
完整 `make ci` 由调度器门禁统一跑。

### 并行约定（多个 worktree 同时跑测试）
- 容器全部由 testcontainers 起，**随机端口**，session 级共享、懒启动（只有请求了 fixture 的测试才起）。
- 隔离：MySQL 每个测试清表；Mongo 随机库名；MinIO 随机桶前缀；Milvus 随机集合后缀；Redis flushdb；Neo4j 清空。
  所以测试里**不要**写死库名、集合名、桶名——一律通过 `core` 的函数取（`core.vector.chunks_name()`、`core.storage.reports_bucket()` …）。
- 时间：用 `time_machine.travel(...)` 固定，不要依赖今天的日期。
- 外部 HTTP：respx（httpx）或 monkeypatch 适配器函数；样本在 `tests/fixtures/`。
- LLM / 模型：fixture `fake_llm`、`fake_models` 自动生效；在测试里设置 `fake_llm.json_responses["<schema>"] = {...}`、`fake_models.parsed = ParsedDocument(...)`。
- Celery：`fake_queue` 自动生效，`enqueue()` 只记录不执行；断言 `fake_queue.of("consensus.x.y")`。测试任务函数时直接调用函数本体（`task.run(...)` 或 `.__wrapped__`），不要起 worker。

## 本机运行全套
```bash
make up                # 构建前端 + 起 compose（nginx :8080）
make bootstrap         # 迁移、MinIO 桶、Milvus 集合、Neo4j 约束
make create-admin      # 终端里输入 admin 密码
make model-server      # 另开终端：宿主机模型服务 :8101（首次下载 MinerU / BGE-M3 / reranker 模型，几个 GB）
```
前端开发：`cd web && npm run dev`（:5173，/api 代理到 127.0.0.1:8000；本机起 api：`uv run uvicorn consensus.api.app:app --reload`）。

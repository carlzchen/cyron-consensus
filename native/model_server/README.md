# model_server（宿主机原生，不进 Docker）

契约：`contracts/internal.yaml`。包 `consensus_model_server`，入口 `consensus_model_server.app:app`（`make model-server`）。
依赖在 `[project.optional-dependencies] models`（MinerU 4、Docling 2、FlagEmbedding、torch）；**CI 不装这些依赖**，所以：
- 模型调用全部放在 `backend.py` 的 `RealBackend` 里（函数内 import mineru / docling / FlagEmbedding），`app.py` 只依赖 `Backend` Protocol；
  测试用 `FakeBackend`，不 import 任何模型库。
- 令牌：`X-Model-Token` 必须等于环境变量 `CC_MODEL_SERVER_TOKEN`（`hmac.compare_digest`）；令牌为默认值 `change-me` 时拒绝启动。

## MinerU 4（已在本机实测，见 planning/decisions.md X06）
```python
from mineru.parser import (
    parse,
)  # 注意：内部用 multiprocessing spawn，必须在 uvicorn 进程里调用（不要在 import 时执行）
from mineru.render.content_list import render_content_list

result = parse(pdf_path, tier="standard", page_range="all")  # 6 页约 20 秒（首次加载模型约 80 秒）
items = render_content_list(
    result.middle_json
)  # 列表：{type, text, bbox, page_idx, text_level?, table_body?, table_caption?, table_footnote?}
```
- 需要环境变量 `PYTORCH_ENABLE_MPS_FALLBACK=1`。解析串行（`asyncio.Lock`），一次一篇。
- 规范化成 ParsedDocument（`tests/fixtures/mineru/*.content_list.json` → `tests/fixtures/parsed/*.json` 是期望输出，单测必须用它们对照）：
  page = page_idx + 1；text 且有 text_level → title(level)；text → text；table → table（html = table_body；text = caption/footnote 一行 +
  每行单元格空格连接、行间换行）；header / aside_text → header；footer / page_number → footer；chart / image → image_caption（text = 自身 text 或 caption）；list → list；其他 → text。
  idx 按出现顺序从 0 编号；pages[].text = 该页全部块 text 按顺序用 `\n` 连接；page_count = 最大页码。
## Docling（兜底）
`DocumentConverter().convert(path).document`；按 `iterate_items()` 取 TextItem / TableItem（`export_to_html()`）/ SectionHeaderItem，页码来自 `prov[0].page_no`，同样规范化。
## 嵌入与重排
`BGEM3FlagModel("BAAI/bge-m3", use_fp16=True)`，`encode(texts, return_dense=True, return_sparse=True)`：dense L2 归一化；sparse 为
`lexical_weights`（token id → 权重）。`FlagReranker("BAAI/bge-reranker-v2-m3", use_fp16=True).compute_score(pairs, normalize=True)`。
模型目录：环境变量 `CC_EMBED_MODEL` / `CC_RERANK_MODEL`（默认 HuggingFace 名称）。


## 评审修订（2026-10-26，优先于本文前面的内容）
- 每个解析器预算 120 秒，总预算 240 秒；`PYTORCH_ENABLE_MPS_FALLBACK=1` 已写进 .env.example 和 make model-server。
- 错误码：两个解析器都失败 → 502；文件过大 → 413；参数错 → 422；令牌错 → 401（客户端据此区分「稍后再试」和「这份输入有问题」）。

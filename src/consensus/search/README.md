# search：混合检索与带引用问答（US-10）

## 检索 `POST /search`
- filter 表达式（Milvus）：stock_codes → `stock_code in [...]`、broker_ids → `broker_id in [...]`、date_from/to → `report_date >= yyyymmdd`。
- mode：dense / sparse / bm25 单路；hybrid = 三路 `hybrid_search` + `RRFRanker(60)`；hybrid_rerank = hybrid 取 top 30 →
  `core.models.rerank(query, texts)` → 按 rerank 分数取 top_k。三路各 limit = 30。BM25 路的查询数据是原始 query 文本。
- 返回 SearchHit（broker_name 从 MySQL brokers 补）。Milvus 不可用 → 503 DEPENDENCY_UNAVAILABLE；模型服务不可用 → 503 MODEL_SERVER_UNAVAILABLE。
## 问答 `POST /qa`（SSE，sse-starlette `EventSourceResponse`）
1. hybrid_rerank top 8 → citations n=1..8（snippet = 块文本前 400 字，page = page_start）→ 发 `evidence`。
2. prompt `search/prompts/qa.v1.md`（你写）：只能用证据回答，每句末尾 `[n]`；数字必须来自证据。`core.llm.stream_text` 流式发 `token`。
3. 校验：答案里的 `[n]` 都在 1..8；`core.verify.unverified_numbers(answer, 证据文本里的全部数字)` 为空。不通过 → 用
   `complete_text` 带错误重写 1 次（不再流式，作为完整 token 发出前先发 `token` 事件 `{"text": "\n\n（已修正）\n"}`）；仍不通过 →
   `done` 的 fallback = true，answer = 「无法生成可靠回答，请查看下列证据。」+ 证据列表。
4. 证据为空 → 直接 done fallback（不调用 LLM）。
## 测试
FakeLLM + FakeModelClient + Milvus 容器；SSE 用 TestClient 读取流并解析事件；引用越界、数字不在证据中、无证据三种分支。


## 评审修订（2026-10-26，优先于本文前面的内容）
- SSE 一律 `EventSourceResponse(gen(), sep="\n")`。
- 校验逐句：按 。！？；和换行切句；含数字的句子必须带 [n]，且（`core.verify.strip_refs` 之后的）数字必须出现在该句引用的证据文本里
  （`unverified_numbers(sentence, allowed_from(*cited_texts))`）；prompt 要求变化幅度带符号。
- 过滤参数（stock_codes、broker_ids、日期）先校验格式再拼表达式。

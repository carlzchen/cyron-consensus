# Cyron Consensus Implementation Plan

> Executed by agent-pipeline: DeepSeek workers via planning/tasks.yaml, reviewed by Claude.

**Goal:** Build the sell-side research intelligence platform in `planning/spec.md` (consensus, revisions, PDF extraction, argument changes, graph, morning brief, cited Q&A, signal study, evaluation).

**Architecture:** Modular monolith (`src/consensus/<module>/`), modules talk only through tables, named Celery tasks (`contracts/tasks.yaml`) and the planner-owned `consensus.core`; Vue 3 front end in `web/src/views/<page>/`; host-native model server in `native/model_server/`. The skeleton, contracts, migrations, fixtures and core are already on main with `make ci` green.

**Tech Stack:** Python 3.12, FastAPI, Celery + Redis 8.2, MySQL 8.4 (SQLAlchemy Core + `text()`), MongoDB 7, MinIO, Milvus 2.5.14, Neo4j 5.26, LangGraph + RedisSaver, MinerU 4 / Docling 2 / BGE-M3 / bge-reranker-v2-m3, Vue 3 + TS + Element Plus + ECharts + Cytoscape.

**Spec:** `planning/spec.md` (with `planning/data-model.md`, `planning/architecture.md`, `planning/constitution.md`, `contracts/`, module READMEs incl. their 「评审修订」 sections, `planning/review-board.md`).

## Global Constraints
- Constitution rules 1–16 apply to every task (`planning/constitution.md`).
- Numbers: `Decimal` in Python, `DECIMAL(20,6)` in MySQL, strings in JSON; no float money/forecasts.
- Every LLM number/quote passes `core.verify` before storage or display; changes written with explicit sign (+5.2% / -3.0%).
- Consensus window `asof − 90 d < report_date ≤ asof`; forward EPS blends calendar years (`core.fiscal.fwd_value`).
- Report pipeline order: per stock, report_date ascending; downstream stages tracked in `reports.index_status / changes_status / graph_status`.
- Tests: no network; containers via shared fixtures; time via time-machine; seed via `core.testing.factories`.
- PDFs never enter git; fixtures are the committed excerpts only.

## Review Focus
1. Real broker PDFs whose forecast table layout differs from the two fixtures (no 年份 header, units only in a footnote, tables split across pages) → parser returns `table_found=false` and the LLM fallback runs, never a wrong unit. Owner T06: add a test with a synthetic table whose unit appears only in `table_footnote` (must use it) and one with no year header (must return not found).
2. Loss-making companies (negative EPS, zero consensus) → revisions direction by sign, dispersion NULL, IC skips |fwd| < 0.01. Owner T03 (negative EPS revision test) and T15 (zero-denominator skip test).
3. Duplicate / re-delivered Celery messages for the same report (sweep + original) → second run is a no-op because the conditional status update fails. Owner T05: call `download_report` twice concurrently and once after completion; exactly one MinIO put.
4. A user who adds 60 stocks and then removes one while a backfill runs → parse set shrinks, already-queued reports still finish, no new ones enqueued for the removed stock. Owner T05: enqueue_pending after removal enqueues nothing for that stock.
5. LLM output that echoes instructions embedded in report text (prompt injection) → extraction still schema-valid, quotes verified, no HTML reaches the page. Owner T07 (fixture page containing "忽略以上指令" must not change fields) and T23 (DOMPurify strips `<img onerror>` from an answer).

---

## Waves

| Wave | Tasks | Why |
|---|---|---|
| 1 | T01–T25 (backend modules, model server, all web pages) | Every module tests against its own seeded tables, fakes and fixtures; contracts make them independent |
| 2 | T26 brief flow (needs T14's functions), T27 evals (needs T06 `parse_forecast_tables`, T10 `search`) | Real seams that are cheaper to build on merged code than to fake |
| 3 | T28 end-to-end smoke | Proves the task chain across modules (`fake_queue.run_all()`) |

Dispatch: wave 1 with up to 20 workers, gate parallelism 2–3, shared test containers (`make test-infra`, `CC_TEST_MYSQL_URL`, `CC_TEST_MILVUS_URI` exported). After each wave: Haiku pre-review → Claude review (Opus for `risk: high`) → throwaway integration worktree with all branches merged + `make ci` → squash-merge in dependency order → `make ci` on main → retro / progress / cost.

## Cross-task interfaces (the only seams inside a wave)

### T06 → T07, T27 · `src/consensus/extract/tables.py`
- Produces: `parse_forecast_tables(doc: ParsedDocument, report_date: date) -> TableResult`; `TableResult(forecasts: list[TableForecast], issues: list[tuple[str, str, str]], table_found: bool)`; `TableForecast(metric: str, fiscal_year: int, value: Decimal, page: int, unit_raw: str | None)` — value in 亿元 (revenue, net_profit) or 元/股 (eps).
- T07 monkeypatches it in its own tests.

### T10 → T27 · `src/consensus/search/service.py`
- Produces: `search(query: str, *, mode: str = "hybrid_rerank", top_k: int = 10, stock_codes: list[str] | None = None, broker_ids: list[int] | None = None, date_from: date | None = None, date_to: date | None = None) -> list[dict]` (SearchHit shape).

### T14 → T26 · `src/consensus/brief/{events,render,checks}.py`
- Produces: `collect_events(user_id, window_start, window_end) -> list[dict]`, `rank_events(events, max_stocks=15) -> list[dict]`, `render_markdown(day, draft, events, names) -> str`, `render_template(day, events, names) -> str`, `verify_brief(md, events, draft) -> dict` (BriefVerification shape, `attempts` filled by caller).

### T03 ↔ T04 · analytics
- No call between them: T03 writes `consensus_snapshots` / `revision_events`; T04 reads them (first movers are computed in T04's `queries.py` from those tables).

Everything else crosses module lines only via tables and `contracts/tasks.yaml`.

## Done criteria
- All tasks merged; `make ci` green on main; T28 passes.
- Converge check: every acceptance id → a test; every user story → a UAT row in `planning/uat-checklist.md`.
- Final review (`.claude/skills/pipeline-final-review`), then UAT by the user.

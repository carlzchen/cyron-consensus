# consensus.core（规划者维护，worker 只用不改）

接口清单见 `planning/architecture.md` §4。要点：
- SQL：`with session_scope() as s: s.execute(text("..."), {...})`，结果用 `.mappings()`；不用 ORM。
- 列表接口：`page_params` 依赖 + 返回 `{"items", "total", "page", "size"}`。
- 响应模型：`consensus.core.api_models`（由 `contracts/openapi.yaml` 生成，`make contracts`）。路由写 `response_model=api_models.X`，返回 dict；Decimal 用 `core.serialize.dec()` 转字符串，时间用 `core.serialize.iso()`。
- 错误：`raise AppError(ErrorCode.X, "message", status)`。
- 测试 fixture：`consensus/core/testing/fixtures.py` 文件头注释。

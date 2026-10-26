# analytics：一致预期、修正、评级与目标价变化（US-04）

## 计算（纯函数在 service.py，必须有手算样例单测）
- spec §4.4（FY1、远期）、§4.5（一致预期快照）、§4.6（修正、评级变化、目标价变化、首个变动券商）。用 `core.fiscal`。
- 有效评级 = `COALESCE(pdf_rating_norm, em_rating_norm)`；有效预测：同一报告同一 (metric, fy) 优先 source=pdf。
- 快照只在 n ≥ 1 时写；median 偶数取中间两数平均；std 用样本标准差（n−1）；dispersion = std/|mean|（|mean| < 0.01 → NULL）。
  所有结果 Decimal，四舍五入到 6 位。

## 任务
- `consensus.analytics.recompute_stock(stock_code, start?)`：Redis 锁 `analytics:{code}`（拿不到锁直接返回，另一个在算）。
  1) 重算该股票全部 revision_events（按报告日期顺序，同一券商上一篇 / 上一条，唯一键 upsert）；
  2) 对 [start 或 history_start, today_cn] 每个**交易日**（交易日历见 data-model.md#prices；prices 为空时用所有自然日中的工作日）
     重算 FY1..FY1+2 × 3 个指标的快照（唯一键 upsert）；3) `core.cache.invalidate(f"consensus:{code}")`。
- `consensus.analytics.recompute_all(job_id, start?)`：对全部沪深300 依次调用同一逻辑（直接调函数，不投任务），报进度。

## HTTP
`GET /stocks/{code}/consensus`（Redis 缓存 key `consensus:{code}:{metric}:{asof}`，600 秒）、`/consensus/history`、`/first-movers`、`GET /revisions`。
- consensus 的 brokers：90 天窗口内每家券商最新一篇报告（不论有无该指标预测），forecasts 只列 FY1..FY1+2。
- revisions：scope 规则见契约；`title` 来自 reports。

## 测试要点
窗口边界（第 90 天之外不算）；同一天同一券商两篇取 report_id 大者；pdf 优先 eastmoney；|old| < 0.01；flat 阈值 0.5%；
首次覆盖 initiate；FY1 在 4/30 → 5/1 切换；缓存失效；首个变动券商的 10 交易日 / 3% 判定。


## 评审修订（2026-10-26，优先于本文前面的内容）
以 spec §4.4–§4.6 的新版为准，要点：
- 窗口：`asof − 90 天 < report_date ≤ asof`；按 (券商, 指标, 财年) 取**有该预测**的最新报告；同报告 pdf 优先。
- 修正：direction = sign(new − old)；change_pct = (new − old)/|old|（|old| ≥ 0.01）；flat 阈值见 spec。rating_change / initiate 只用 em_rating_norm。
- 远期混合用日历年（core.fiscal.fwd_value）。首个变动券商固定财年比较。
- recompute_stock(code, start)：锁 `core.cache.lock(f"analytics:{code}", 900)`；拿不到锁 → `SET dirty:analytics:{code} 1 EX 900` 后返回；
  持锁者结束前检查 dirty，有则删 dirty 再算一遍。重算 = 一个事务内删除该股票全部 revision_events 与 asof ≥ start 的快照再插入。
- 新任务 `consensus.analytics.snapshot_daily()`（beat 19:40）：对全部 in_csi300 股票写 asof = today_cn 的快照（不重算修正事件）。
  recompute_all 可以复用同一个函数。
- 交易日历用 `core.tradedays.trading_days`；关注集合用 `core.watch.user_set / team_set`。

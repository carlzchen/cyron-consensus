# ingest：股票池、研报元数据、行情（US-03、US-11 行情；GET /stocks*）

## 外部数据（全部经 `ingest/eastmoney.py` 与 `ingest/akshare_src.py` 两个适配器，测试里替换它们）
| 用途 | 来源 | 录制样本 |
|---|---|---|
| 研报列表 | `GET https://reportapi.eastmoney.com/report/list`，参数照 akshare `stock_research_report_em`（code、beginTime、endTime、pageSize=100、pageNo…）；响应 `TotalPage`、`currentYear`、`data[]` | `tests/fixtures/eastmoney/report_list_raw_000333.json` |
| 沪深300 成分与权重 | `akshare.index_stock_cons_weight_csindex(symbol="000300")` | `csi300_cons_weight.json` |
| 全部 A 股代码名称 | `akshare.stock_info_a_code_name()` | `a_code_name.json` |
| 个股前复权日线 | `akshare.stock_zh_a_hist(symbol, "daily", start, end, adjust="qfq")` | `hist_qfq_000333.json` |
| 沪深300 指数日线 | `akshare.index_zh_a_hist(symbol="000300", period="daily", ...)` | `index_hist_000300.json` |

- 限速：东财列表 ≥ `eastmoney_min_interval_s` 秒一次；失败按 2/4/8/16/32 秒退避（tenacity），5 次后该股票记失败，继续下一只。
- 字段映射：spec §4.3a（**照表实现**），财年换算：`currentYear` + 偏移。只 upsert，从不删除 forecasts。
- report_id：spec §4.1。PDF 链接由 infoCode 拼出。

## 任务（contracts/tasks.yaml）
- `consensus.ingest.universe_sync`：upsert 全部 A 股到 `stocks`（exchange 按首位：6/9→SH，0/3→SZ，4/8→BJ）；沪深300 成分
  `in_csi300=1` + 权重，其余置 0；别名 `stock_aliases`：short_name = 简称，stripped = 去掉「股份」「集团」「控股」「有限公司」
  「股份有限公司」后缀的简称（与原名相同则不插入），去重。
- `consensus.ingest.backfill(job_id, start?, stock_codes?)`：先 universe_sync（如果 stocks 为空），对每只沪深300（或给定）股票
  拉 `start`（默认 settings.history_start）至今的全部报告并入库；每只结束 `jobs.set_progress`；每只入库后
  `enqueue("consensus.analytics.recompute_stock", stock_code=…, start=start)`；最后 `enqueue("consensus.pipeline.enqueue_pending")`。
  结果 `{"stocks": n, "reports": n, "forecasts": n, "failed": [codes]}`。
- `consensus.ingest.incremental(job_id?, days=7)`：同上但窗口 = 最近 days 天，只对有新报告或评级/预测变化的股票投 recompute。
  幂等 key：`ingest_incremental:{YYYY-MM-DDTHH:MM}`（beat 触发时自己建 job）。
- `consensus.ingest.prices_sync(job_id?, start?)`：沪深300 成分 + 指数 000300 的前复权收盘价 upsert 到 `prices`（start 默认
  history_start；已有数据时只拉最后一个交易日之后）。

## HTTP
`GET /stocks`（q：代码前缀或名称包含；排序 in_csi300 desc, code）、`GET /stocks/{code}`。

## 测试要点
用录制样本：空串预测跳过；`indvAimPriceT` 空 / "0" → 无目标价；`author` 解析；同一报告二次入库不重复；分页（TotalPage=2）；
接口 500 → 退避后记失败；评级映射表没有的写法 → em_rating_norm NULL。


## 评审修订（2026-10-26，优先于本文前面的内容）
- infoCode 必须匹配 `^[A-Z]{2}\d{8,30}$`，否则跳过并记日志；PDF 链接只拼 `https://pdf.dfcfw.com/pdf/H3_{infoCode}_1.pdf`。
- 限速：上次请求时间存 Redis `ingest:last_em`（多个 worker 进程共用），间隔 `settings.eastmoney_min_interval_s`；退避基数
  `settings.retry_base_s`（测试里是 0）。
- prices_sync **每次都对全区间重新拉取并覆盖**（前复权历史会整体变化，不能只追加）。
- backfill / incremental 的 result：`{"stocks": n, "reports": n, "forecasts": n, "per_stock": [{"code", "reports", "error"}], "failed": [...]}`。
- backfill 用 `core.jobs.run_job`，每只股票之间 `core.jobs.check_cancelled(job_id)`。
- incremental 在北京时间 12 点前运行（早上那次）时，结束后 `enqueue("consensus.brief.generate_all")`。
- recompute_stock 的 start = 本次新入库 / 变化报告里最早的 report_date。

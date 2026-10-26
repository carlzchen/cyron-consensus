# evals：评测套件（US-12）

数据文件放 `src/consensus/evals/data/`（你建）。任务 `consensus.evals.run(job_id, suite, limit?)` 写 eval_runs，job 结果 `{"eval_run_id": id}`。

| suite | 方法 | metrics 形状 |
|---|---|---|
| extraction_eps | 对同时有 eastmoney 与 pdf eps 的 (report, fy)：完全一致（四舍五入到东财小数位后相等）率、相对误差 < 1% 率、按券商分组 | `{"n", "exact_rate", "within_1pct_rate", "by_broker": [{"broker", "n", "exact_rate"}], "worst": [{"report_id","fy","em","pdf"}] (≤20)}` |
| rating_norm | 有 em 与 pdf 评级的报告：等级一致率、混淆矩阵 | `{"n", "agree_rate", "confusion": {"5": {"5": n, ...}}}` |
| retrieval | `data/retrieval_questions.json`（{id, question, stock_code, gold: [{report_id, page}]}），5 种 mode 的 Hit@1/3/5、MRR（命中 = 返回块的 report_id 相同且 page 在 [page_start, page_end]） | `{"n", "modes": {"dense": {"hit1","hit3","hit5","mrr"}, ...}}` |
| argument_change | `data/argument_pairs.json`（{new_point_id, prev_point_id, gold_label}）与 argument_changes 对比：准确率、混淆矩阵 | `{"n", "accuracy", "confusion"}` |
| parser_compare | 抽 limit（默认 50）篇已下载报告，用 MinerU 和 Docling 各解析一次（`ModelClient.parse(prefer=...)`），对比盈利预测表识别率和与东财 eps 一致率 | `{"n", "mineru": {"table_found_rate","eps_exact_rate","avg_seconds"}, "docling": {...}}` |

评测数据文件的生成脚本也在本目录（`build_retrieval_set.py`：从已解析报告中抽表格 / 段落生成问题草稿，gold 由原文锚点定位；需要人工复核，文件里标 `reviewed: false`）。
## HTTP
契约 `/evals/runs*`（POST 只有 admin）。


## 评审修订（2026-10-26，优先于本文前面的内容）
- 单测只用合成数据（自己造报告、预测、检索题、论点对）；真实评测集（60 题、100 对、50 篇）在部署后由人工构建复核，文件里 reviewed 字段标明。
- 数据文件缺失 → job failed，error 写出期望的文件路径。

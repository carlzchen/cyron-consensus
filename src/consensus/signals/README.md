# signals：修正动量与评级上调事件研究（US-11）

spec §4.7（含目标财年规则）。只做统计检验。数据：consensus_snapshots（eps）、revision_events、prices。

## 任务 `consensus.signals.run(job_id, kind, date_from?, date_to?)`
- rev_mom_ic / breadth_ic：每个月末交易日 t，截面 = 当时 in_csi300 的股票中有信号且有下月收益的；下月收益 = close(下月末)/close(t) − 1；
  RankIC = scipy.stats.spearmanr；ic_mean、ic_std、icir = mean/std、t = mean/std·√n；五分组：每月按信号分 5 组的平均下月收益再对月份求平均。
  n < 20 的月份跳过。
- upgrade_event：rating_change 且 direction = up 的事件；事件日 = event_date 当天或之后第一个交易日；CAR[0..20] = Σ(个股日收益 − 沪深300 日收益)；
  car[] 给每一天的截面均值和 t 值；同一股票 5 个交易日内的重复事件只保留第一个。
- result 的 caveats 固定包含：样本期（月数）、当前成分股幸存者偏差、未扣交易成本、不是策略业绩、东财预测按当前年份重排导致早期 FY1 缺失（使用的目标财年见 months[].fy）。
- 写 signal_runs，job 成功结果 = `{"signal_run_id": id}`。
## HTTP
契约 `/signals/runs*`。POST 建 job（kind=signal_run）→ `enqueue("consensus.signals.run", job_id=…, kind=…, …)` → 202 返回 Job。


## 评审修订（2026-10-26，优先于本文前面的内容）
以 spec §4.7 新版为准：rev_mom = fwd(t)/fwd(t−63) − 1（同一对日历年）、不除以价格；breadth 财年 = t.year、修正 < 3 条无信号；截面 = **当前**
in_csi300 股票（不存历史成分，caveats 写明）；停牌日（无价格）超额收益记 0；CAR 的 t = 均值 / (标准差 / √n)；months[] 每项增加 `fy`
（该月实际使用的财年）。任务用 core.jobs.run_job。

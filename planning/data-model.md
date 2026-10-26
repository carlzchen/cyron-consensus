# 数据模型

> 真相源：MySQL（结构化、可关联的事实）+ MongoDB（解析文档、LLM 原始输出）。Milvus、Neo4j 是**派生索引 / 投影**，可从真相源全量重建。MinIO 存 PDF 原件。

## 约定

- **MySQL 8.4**，InnoDB，`utf8mb4` / `utf8mb4_0900_ai_ci`。迁移是纯 SQL（`db/migrations/NNNN_name.up.sql` / `.down.sql`），由 `consensus.core.db.migrate` 按编号执行并记在 `schema_migrations`。**已推送的迁移永不修改，只新增。**
- 表名复数蛇形，字段蛇形。
- 主键：实体表用 `id BIGINT UNSIGNED AUTO_INCREMENT`；有天然业务键的用业务键（`stocks.code`、`reports.report_id`、`points.point_id`、`themes.code`）。
- 外键字段 `<表单数>_id`，类型与被引用主键一致。股票统一叫 `stock_code CHAR(6)`。
- 时间：`DATETIME(6)`，**一律存 UTC**（应用层 `core.timeutil.utcnow()`；不用 TIMESTAMP，避免 2038 和会话时区换算）。交易日 / 报告日用 `DATE`（北京时间日期）。
- 数值：预测值、价格、比例用 `DECIMAL(20,6)`；禁止 FLOAT / DOUBLE。
- 状态 / 枚举字段：`VARCHAR` + `CHECK` 约束列出全部取值（MySQL 8.0.16+ 强制执行 CHECK）。
- 布尔：`TINYINT(1) NOT NULL DEFAULT 0`。
- `created_at` / `updated_at`：`DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)`，`updated_at` 加 `ON UPDATE CURRENT_TIMESTAMP(6)`。注意 MySQL 会话时区必须是 UTC：`core.db` 建连接时执行 `SET time_zone = '+00:00'`。
- 无软删除（关注列表条目、用户都硬删除或停用）。
- 幂等写入统一用 `INSERT ... ON DUPLICATE KEY UPDATE`，冲突目标就是表上写明的 UNIQUE 键。
- 应用账号 `consensus_app`（只有 DML 权限）；迁移用 `consensus_owner`（DDL）。都不是 root。

## ER 图

```mermaid
erDiagram
  users ||--o| watchlists : owns
  watchlists ||--o{ watchlist_items : contains
  stocks ||--o{ watchlist_items : in
  stocks ||--o{ stock_aliases : has
  brokers ||--o{ analysts : employs
  brokers ||--o{ reports : publishes
  stocks ||--o{ reports : covers
  reports ||--o{ report_analysts : by
  analysts ||--o{ report_analysts : writes
  reports ||--o{ forecasts : has
  reports ||--o{ points : has
  reports ||--o{ mentions : has
  reports ||--o{ report_themes : tagged
  themes ||--o{ report_themes : tags
  reports ||--o{ revision_events : triggers
  reports ||--o{ argument_changes : compared
  reports ||--o{ extraction_issues : logs
  stocks ||--o{ consensus_snapshots : has
  users ||--o{ briefs : receives
  briefs ||--o{ brief_audit : logs
  users ||--o{ jobs : starts
```

## 表

### schema_migrations
- 类型：配置表。由迁移 runner 维护。

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| version | INT | 否 | | PK | 迁移编号 |
| name | VARCHAR(200) | 否 | | | 文件名 |
| applied_at | DATETIME(6) | 否 | CURRENT_TIMESTAMP(6) | | |

### users
- 类型：实体表　软删除：否（`is_active = 0` 停用）　相关 story：US-01

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | BIGINT UNSIGNED AI | 否 | | PK | |
| username | VARCHAR(64) | 否 | | UNIQUE | 登录名，存小写，`^[a-z0-9_.-]{3,64}$` |
| display_name | VARCHAR(100) | 否 | | | |
| password_hash | VARCHAR(255) | 否 | | | bcrypt |
| role | VARCHAR(16) | 否 | | CHECK in (analyst, pm, admin) | |
| is_active | TINYINT(1) | 否 | 1 | | |
| failed_logins | INT | 否 | 0 | CHECK ≥ 0 | 连续失败次数，登录成功清零 |
| locked_until | DATETIME(6) | 是 | | | 空 = 未锁定 |
| created_at / updated_at | DATETIME(6) | 否 | | | |

- 并发：登录失败计数用原子更新 `UPDATE users SET failed_logins = failed_logins + 1, locked_until = IF(failed_logins >= 5, :now + INTERVAL 15 MINUTE, locked_until) WHERE id = :id`（MySQL 单表 UPDATE 的 SET 从左到右求值，第二个赋值看到的已经是加 1 之后的值，所以是 `>= 5`：第 5 次失败时锁定）。

### stocks
- 类型：实体表（全部 A 股，用于实体链接；沪深300 用 `in_csi300` 标记）　相关 story：US-02, US-03, US-06

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| code | CHAR(6) | 否 | | PK | `^\d{6}$` |
| name | VARCHAR(50) | 否 | | | 当前简称 |
| exchange | VARCHAR(2) | 否 | | CHECK in (SH, SZ, BJ) | 6/9 开头 SH，0/3 开头 SZ，4/8 开头 BJ |
| industry | VARCHAR(50) | 是 | | | 东财行业；空 = 未知 |
| in_csi300 | TINYINT(1) | 否 | 0 | | |
| csi300_weight | DECIMAL(20,6) | 是 | | | 百分比；非成分股为空 |
| updated_at | DATETIME(6) | 否 | | | |

- 索引：`ix_stocks_csi300 (in_csi300)`（股票池列表）。

### stock_aliases
- 类型：关联 / 字典表　相关 story：US-06（实体链接）

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | BIGINT UNSIGNED AI | 否 | | PK | |
| stock_code | CHAR(6) | 否 | | FK stocks.code ON DELETE CASCADE | |
| alias | VARCHAR(100) | 否 | | | 已规范化（去空格、全角转半角） |
| source | VARCHAR(16) | 否 | | CHECK in (short_name, full_name, stripped, manual) | |

- 唯一：`uq_alias (alias, stock_code)`；索引：`ix_alias (alias)`（实体链接按别名查）。

### brokers
- 类型：实体表　相关 story：US-03, US-04

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | BIGINT UNSIGNED AI | 否 | | PK | |
| name | VARCHAR(50) | 否 | | UNIQUE | 东财「机构」字段原文（去首尾空格） |
| created_at | DATETIME(6) | 否 | | | |

### analysts
- 类型：实体表　相关 story：US-06, US-08

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | BIGINT UNSIGNED AI | 否 | | PK | |
| em_author_id | VARCHAR(20) | 否 | | UNIQUE | 东财 `author` 字段里点号前的编号（例如 `11000254035.陈伟奇` → `11000254035`），所有报告元数据都有 |
| sac_no | CHAR(14) | 是 | | UNIQUE | 执业证书编号 `^S\d{13}$`（例如 S0980520110004；0003 迁移把列从 CHAR(13) 改为 CHAR(14)）；PDF 抽取后按「同一报告内姓名相同」回填，空 = 未知 |
| name | VARCHAR(50) | 否 | | | |
| broker_id | BIGINT UNSIGNED | 否 | | FK brokers.id ON DELETE RESTRICT | 最近一次出现时所在券商（换券商时更新） |
| created_at / updated_at | DATETIME(6) | 否 | | | |

### reports  <!-- planning/data-model.md#reports -->
- 类型：实体表　相关 story：US-03, US-05, US-06

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| report_id | VARCHAR(32) | 否 | | PK | spec §4.1 |
| stock_code | CHAR(6) | 否 | | FK stocks.code ON DELETE RESTRICT | |
| broker_id | BIGINT UNSIGNED | 否 | | FK brokers.id ON DELETE RESTRICT | |
| title | VARCHAR(300) | 否 | | | |
| report_date | DATE | 否 | | | |
| em_rating_raw | VARCHAR(20) | 是 | | | 东财评级原文；空串存 NULL |
| em_rating_norm | TINYINT | 是 | | CHECK 1–5 | 映射后；映射表没有 → NULL |
| broker_rating_raw | VARCHAR(30) | 是 | | | 东财 `sRatingName`：券商自己的评级原文（例如「优于大市」「买进(Buy)」），只展示，不参与计算 |
| pdf_rating_raw | VARCHAR(20) | 是 | | | PDF 抽取 |
| pdf_rating_norm | TINYINT | 是 | | CHECK 1–5 | |
| target_price | DECIMAL(20,6) | 是 | | CHECK > 0 | 元。来源优先级：PDF 抽取并通过数字校验 > 东财 `indvAimPriceT` |
| target_price_source | VARCHAR(10) | 是 | | CHECK：与 target_price 同时为空，或 in (eastmoney, pdf) | |
| page_count | SMALLINT | 是 | | | 东财 `attachPages`；解析后以解析结果为准 |
| industry | VARCHAR(50) | 是 | | | |
| pdf_url | VARCHAR(300) | 是 | | | |
| pdf_sha256 | CHAR(64) | 是 | | | |
| pdf_size | BIGINT UNSIGNED | 是 | | | 字节 |
| pdf_object_key | VARCHAR(200) | 是 | | | `reports/{stock_code}/{report_id}.pdf` |
| status | VARCHAR(20) | 否 | 'meta_only' | CHECK（见下） | |
| parser | VARCHAR(10) | 是 | | CHECK in (mineru, docling) | 实际使用的解析器 |
| attempts | INT | 否 | 0 | | 当前阶段失败次数 |
| last_error | VARCHAR(1000) | 是 | | | |
| queued_at | DATETIME(6) | 是 | | | 最近一次为当前状态投递任务的时间（sweep 去重：只重投 queued_at 早于 24 小时前的） |
| index_status / changes_status / graph_status | VARCHAR(8) | 否 | 'pending' | CHECK in (pending, done, failed) | 下游三个阶段（只对 extracted 有意义）；重新抽取时三者都回到 pending |
| stage_attempts | INT | 否 | 0 | | 下游阶段失败次数（≥ 3 不再自动重试） |
| created_at / updated_at | DATETIME(6) | 否 | | | |

- 有效评级：`COALESCE(pdf_rating_norm, em_rating_norm)`（代码里统一用 `core` 提供的函数）。
- 索引：`ix_reports_queued (status, queued_at)`（sweep）；`ix_reports_date (report_date, report_id)`（GET /reports 不带股票时）；`ix_reports_stages (status, index_status, changes_status, graph_status)`（sweep 下游阶段）；`ix_reports_stock_date (stock_code, report_date)`（股票页、窗口查询）；`ix_reports_broker_stock_date (broker_id, stock_code, report_date)`（同一券商上一篇）；`ix_reports_status (status, updated_at)`（流水线领取）；`ix_reports_sha (pdf_sha256)`（同 sha 不重复解析）。
- 状态：`meta_only, pending, downloading, downloaded, parsing, parsed, extracting, extracted, download_failed, parse_failed, extract_failed`

```
meta_only ──(进入解析关注股且 report_date ≥ today−365)──► pending
pending ─► downloading ─► downloaded ─► parsing ─► parsed ─► extracting ─► extracted
downloading ─(失败)► download_failed ─(重试)► pending
parsing ─(失败)► parse_failed ─(重试)► downloaded
extracting ─(失败)► extract_failed ─(重试)► parsed
```
下游阶段（status = extracted 之后）：`index_status` pending → done | failed（index_report）；`changes_status`（changes_report，要求 index done）；`graph_status`（project_report，要求 changes done）。sweep 重投 pending / failed（stage_attempts < 3）且 updated_at 早于 30 分钟的。

- 并发：每一步用条件更新领取，`UPDATE reports SET status = :next, updated_at = :now WHERE report_id = :id AND status = :expected`，`rowcount == 1` 才继续，否则跳过（别的 worker 已领走）。卡在 `downloading/parsing/extracting` 超过 30 分钟的由清扫任务回退到上一稳定状态。

### report_analysts
- 类型：关联表　相关 story：US-06, US-08

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| report_id | VARCHAR(32) | 否 | | PK(1), FK reports ON DELETE CASCADE | |
| analyst_id | BIGINT UNSIGNED | 否 | | PK(2), FK analysts ON DELETE RESTRICT | |
| position | TINYINT | 否 | 0 | | 署名顺序 |

### forecasts  <!-- planning/data-model.md#forecasts -->
- 类型：实体表（每条预测不可变；重新抽取时按唯一键覆盖）　相关 story：US-04, US-06, US-12

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | BIGINT UNSIGNED AI | 否 | | PK | |
| report_id | VARCHAR(32) | 否 | | FK reports ON DELETE CASCADE | |
| stock_code | CHAR(6) | 否 | | | 冗余，便于一致预期查询 |
| broker_id | BIGINT UNSIGNED | 否 | | | 冗余 |
| report_date | DATE | 否 | | | 冗余 |
| metric | VARCHAR(12) | 否 | | CHECK in (eps, net_profit, revenue) | |
| fiscal_year | SMALLINT | 否 | | CHECK 2000–2100 | |
| value | DECIMAL(20,6) | 否 | | | eps 元/股；其余亿元 |
| source | VARCHAR(10) | 否 | | CHECK in (eastmoney, pdf) | |
| method | VARCHAR(10) | 否 | | CHECK in (eastmoney, table, llm) | |
| page | SMALLINT | 是 | | | pdf 来源的页码 |
| created_at | DATETIME(6) | 否 | | | |

- 唯一：`uq_forecast (report_id, metric, fiscal_year, source)`。
- 索引：`ix_fc_consensus (stock_code, metric, fiscal_year, report_date)`（一致预期窗口）；`ix_fc_broker (broker_id, stock_code, metric, fiscal_year, report_date)`（同一券商上一条）。

### consensus_snapshots  <!-- planning/data-model.md#consensus_snapshots -->
- 类型：流水表（按日快照；重算时按唯一键覆盖）　相关 story：US-04, US-09, US-11

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | BIGINT UNSIGNED AI | 否 | | PK | |
| stock_code | CHAR(6) | 否 | | FK stocks ON DELETE CASCADE | |
| metric | VARCHAR(12) | 否 | | CHECK 同 forecasts | |
| fiscal_year | SMALLINT | 否 | | | |
| asof_date | DATE | 否 | | | |
| n_brokers | INT | 否 | | CHECK ≥ 1 | 0 家时不写行 |
| mean / median / high / low | DECIMAL(20,6) | 否 | | | |
| std | DECIMAL(20,6) | 是 | | | n < 2 为空 |
| dispersion | DECIMAL(20,6) | 是 | | | spec §4.5 |
| created_at | DATETIME(6) | 否 | | | |

- 唯一：`uq_snapshot (stock_code, metric, fiscal_year, asof_date)`；该唯一键同时服务「某股票时间序列」查询。

### revision_events  <!-- planning/data-model.md#revision_events -->
- 类型：流水表　相关 story：US-04, US-09, US-11

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | BIGINT UNSIGNED AI | 否 | | PK | |
| report_id | VARCHAR(32) | 否 | | FK reports ON DELETE CASCADE | 触发事件的新报告 |
| prev_report_id | VARCHAR(32) | 是 | | FK reports ON DELETE SET NULL | 空 = 首次覆盖 |
| stock_code | CHAR(6) | 否 | | | |
| broker_id | BIGINT UNSIGNED | 否 | | | |
| event_date | DATE | 否 | | | = 新报告 report_date |
| kind | VARCHAR(16) | 否 | | CHECK in (eps_revision, rating_change, tp_change, initiate) | |
| metric | VARCHAR(12) | 否 | '' | | 非 eps_revision 为 '' |
| fiscal_year | SMALLINT | 否 | 0 | | 非 eps_revision 为 0 |
| old_value / new_value | DECIMAL(20,6) | 是 | | | 评级时存等级 1–5 |
| change_pct | DECIMAL(20,6) | 是 | | | spec §4.6 |
| direction | VARCHAR(8) | 否 | | CHECK in (up, down, flat) | initiate 记 flat |
| created_at | DATETIME(6) | 否 | | | |

- 唯一：`uq_revision (report_id, kind, metric, fiscal_year)`（metric / fiscal_year 用 '' / 0 而不是 NULL，保证唯一键生效）。
- 索引：`ix_rev_stock_date (stock_code, event_date)`（修正流）；`ix_rev_date (event_date, kind)`（晨报窗口、信号研究）。

### themes
- 类型：字典表（种子来自 `contracts/rulesets/themes.yaml`，0002 迁移写入）　相关 story：US-06, US-08

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| code | VARCHAR(32) | 否 | | PK | 例如 `ai_compute` |
| name | VARCHAR(50) | 否 | | UNIQUE | 例如 AI 算力 |

### report_themes
- 类型：关联表

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| report_id | VARCHAR(32) | 否 | | PK(1), FK reports ON DELETE CASCADE | |
| theme_code | VARCHAR(32) | 否 | | PK(2), FK themes ON DELETE RESTRICT | |

- 索引：`ix_rt_theme (theme_code)`。

### points  <!-- planning/data-model.md#points -->
- 类型：实体表（重新抽取时先删该报告全部 points 再插入，同一事务）　相关 story：US-06, US-07

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| point_id | VARCHAR(40) | 否 | | PK | `{report_id}:{idx}`，idx 从 0 开始 |
| report_id | VARCHAR(32) | 否 | | FK reports ON DELETE CASCADE | |
| stock_code / broker_id / report_date | | 否 | | | 冗余 |
| idx | TINYINT | 否 | | CHECK 0–11 | |
| kind | VARCHAR(10) | 否 | | CHECK in (bull, bear, catalyst, risk) | |
| text | VARCHAR(500) | 否 | | | ≤ 120 字 |
| quote | VARCHAR(1000) | 否 | | | ≤ 200 字 |
| page | SMALLINT | 否 | | CHECK ≥ 1 | |
| verified | TINYINT(1) | 否 | 0 | | spec §4.9 |
| created_at | DATETIME(6) | 否 | | | |

- 索引：`ix_points_stock_date (stock_code, report_date)`（独家观点、股票页）；`ix_points_report (report_id)`。

### mentions
- 类型：实体表（同 points 的重写规则）　相关 story：US-06, US-08

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | BIGINT UNSIGNED AI | 否 | | PK | |
| report_id | VARCHAR(32) | 否 | | FK reports ON DELETE CASCADE | |
| stock_code | CHAR(6) | 否 | | | 报告覆盖的公司（冗余） |
| name | VARCHAR(100) | 否 | | | 原文名称 |
| linked_code | CHAR(6) | 是 | | FK stocks ON DELETE SET NULL | 空 = 未链接 |
| relation | VARCHAR(12) | 否 | | CHECK in (customer, supplier, competitor, peer, partner) | |
| quote | VARCHAR(1000) | 否 | | | |
| page | SMALLINT | 否 | | | |
| verified | TINYINT(1) | 否 | 0 | | |
| created_at | DATETIME(6) | 否 | | | |

- 索引：`ix_mentions_report (report_id)`；`ix_mentions_linked (linked_code, stock_code)`（反向：谁提到了我）；`ix_mentions_pair (stock_code, linked_code, relation)`（图谱聚合、边证据）。

### argument_changes  <!-- planning/data-model.md#argument_changes -->
- 类型：实体表（重算时先删该报告全部行再插入）　相关 story：US-07

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | BIGINT UNSIGNED AI | 否 | | PK | |
| report_id | VARCHAR(32) | 否 | | FK reports ON DELETE CASCADE | 新报告 |
| prev_report_id | VARCHAR(32) | 是 | | FK reports ON DELETE SET NULL | |
| change_key | VARCHAR(60) | 否 | | | `point_id`，或 dropped 时 `dropped:{prev_point_id}` |
| point_id | VARCHAR(40) | 是 | | FK points ON DELETE CASCADE | dropped 时为空 |
| prev_point_id | VARCHAR(40) | 是 | | FK points ON DELETE SET NULL | new 时为空 |
| prev_kind / prev_text / prev_quote / prev_page | | 是 | | | 上一篇论点的快照（上一篇重新抽取、point 被删后仍能显示「上次原文」）；new 时为空 |
| label | VARCHAR(14) | 否 | | CHECK in (new, same, strengthened, weakened, changed, dropped) | |
| rerank_score | DECIMAL(20,6) | 是 | | | |
| is_unique_view | TINYINT(1) | 否 | 0 | | spec §4.10 |
| baseline | VARCHAR(4) | 否 | | CHECK in (prev, none) | |
| created_at | DATETIME(6) | 否 | | | |

- 唯一：`uq_change (report_id, change_key)`。索引：`ix_changes_report (report_id)`。

### extraction_issues
- 类型：流水表　相关 story：US-06, US-12

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | BIGINT UNSIGNED AI | 否 | | PK | |
| report_id | VARCHAR(32) | 否 | | FK reports ON DELETE CASCADE | |
| field | VARCHAR(40) | 否 | | | 例如 target_price、forecast.eps.2026 |
| issue | VARCHAR(20) | 否 | | CHECK in (number_not_found, quote_not_found, unit_unknown, table_not_found, schema_invalid, em_mismatch) | |
| detail | VARCHAR(1000) | 是 | | | |
| occurred_at | DATETIME(6) | 否 | | | |

- 索引：`ix_issues_report (report_id)`；`ix_issues_issue (issue)`。

### watchlists  <!-- planning/data-model.md#watchlists -->
- 类型：实体表　相关 story：US-02

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | BIGINT UNSIGNED AI | 否 | | PK | |
| owner_id | BIGINT UNSIGNED | 是 | | UNIQUE, FK users ON DELETE CASCADE | 空 = 团队列表 |
| is_team | TINYINT(1) | 否 | 0 | CHECK (is_team = 1 AND owner_id IS NULL) OR (is_team = 0 AND owner_id IS NOT NULL) | |
| team_singleton | TINYINT | 是 | | 生成列 `IF(is_team = 1, 1, NULL)` STORED UNIQUE | 保证只有一个团队列表 |
| name | VARCHAR(50) | 否 | | | |
| created_at / updated_at | DATETIME(6) | 否 | | | |

- 每个用户最多一个个人列表（owner_id UNIQUE），首次访问 `GET /watchlists/me` 时自动创建（`INSERT ... ON DUPLICATE KEY UPDATE id = id`）。团队列表由 0002 种子迁移创建。

### watchlist_items
- 类型：关联表

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| watchlist_id | BIGINT UNSIGNED | 否 | | PK(1), FK watchlists ON DELETE CASCADE | |
| stock_code | CHAR(6) | 否 | | PK(2), FK stocks ON DELETE RESTRICT | |
| added_at | DATETIME(6) | 否 | | | |

- 索引：`ix_wi_stock (stock_code)`（解析关注股集合 = `SELECT DISTINCT stock_code FROM watchlist_items`）。
- 并发（60 只上限）：添加在一个事务里，**第一条语句**就是 `SELECT id FROM watchlists WHERE is_team = 1 FOR UPDATE`（全局互斥；默认 REPEATABLE READ 下如果先跑了普通 SELECT，快照会过期），然后 `SELECT COUNT(DISTINCT stock_code) FROM watchlist_items FOR SHARE`、所有权检查、超限 409，否则插入。

### briefs  <!-- planning/data-model.md#briefs -->
- 类型：实体表　相关 story：US-09

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | BIGINT UNSIGNED AI | 否 | | PK | |
| user_id | BIGINT UNSIGNED | 否 | | FK users ON DELETE RESTRICT | 晨报对应的关注列表所有者（MySQL 不允许生成列的基列外键用 CASCADE；用户只停用不删除） |
| status | VARCHAR(16) | 否 | 'drafting' | CHECK in (drafting, pending_review, published, rejected, failed, expired) | |
| active_user | BIGINT UNSIGNED | 是 | | 生成列 `IF(status IN ('drafting','pending_review'), user_id, NULL)` STORED UNIQUE | 每个用户最多一份进行中的晨报 |
| thread_id | VARCHAR(64) | 否 | | UNIQUE | LangGraph thread，`brief-{uuid4 hex}`（插入时生成） |
| window_start / window_end | DATETIME(6) | 否 | | CHECK window_end > window_start | |
| events_json | JSON | 是 | | | 收集到的事件（代码生成） |
| draft_md | MEDIUMTEXT | 是 | | | |
| final_md | MEDIUMTEXT | 是 | | | 发布版本 |
| verification_json | JSON | 是 | | | 校验结果 |
| used_fallback | TINYINT(1) | 否 | 0 | | 用了模板文字 |
| reviewer_id | BIGINT UNSIGNED | 是 | | FK users ON DELETE SET NULL | |
| reviewed_at | DATETIME(6) | 是 | | | |
| error | VARCHAR(1000) | 是 | | | |
| created_at / updated_at | DATETIME(6) | 否 | | | |

- 状态：`drafting → pending_review → published | rejected | expired`（20 小时未复核）；进行中出错或 drafting 超过 30 分钟 → `failed`。
- 索引：`ix_briefs_user (user_id, created_at)`；`ix_briefs_status (status, created_at)`（团队已发布列表）。
- 并发：复核用条件更新 `UPDATE briefs SET status = 'published' ... WHERE id = :id AND status = 'pending_review'`；rowcount 0 → 409 `BRIEF_NOT_PENDING`。

### brief_audit
- 类型：流水表

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | BIGINT UNSIGNED AI | 否 | | PK | |
| brief_id | BIGINT UNSIGNED | 否 | | FK briefs ON DELETE CASCADE | |
| actor_id | BIGINT UNSIGNED | 是 | | FK users ON DELETE SET NULL | 空 = 系统 |
| action | VARCHAR(10) | 否 | | CHECK in (generate, edit, approve, reject, fail) | |
| before_md / after_md | MEDIUMTEXT | 是 | | | |
| comment | VARCHAR(1000) | 是 | | | |
| occurred_at | DATETIME(6) | 否 | | | |

### jobs  <!-- planning/data-model.md#jobs -->
- 类型：实体表　相关 story：US-03, US-05, US-13

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | BIGINT UNSIGNED AI | 否 | | PK | |
| kind | VARCHAR(40) | 否 | | CHECK in（见契约 `JobKind`） | |
| params | JSON | 否 | | | |
| idempotency_key | VARCHAR(100) | 是 | | UNIQUE | 例如 `ingest_incremental:2026-10-26T07:30`；空 = 不去重 |
| status | VARCHAR(10) | 否 | 'queued' | CHECK in (queued, running, succeeded, failed, cancelled) | |
| progress | TINYINT | 否 | 0 | CHECK 0–100 | |
| message | VARCHAR(500) | 是 | | | |
| result | JSON | 是 | | | 统计（条数、失败数等） |
| error | VARCHAR(2000) | 是 | | | |
| celery_task_id | VARCHAR(64) | 是 | | | |
| created_by | BIGINT UNSIGNED | 是 | | FK users ON DELETE SET NULL | 空 = 定时任务 |
| created_at / started_at / finished_at | DATETIME(6) | 是（created_at 否） | | | |

- JobKind：`ingest_universe, ingest_backfill, ingest_incremental, analytics_recompute, pipeline_sweep, parse_report, extract_report, index_report, changes_report, graph_rebuild, prices_sync, brief_generate, eval_run, signal_run`。
- 索引：`ix_jobs_status (status, created_at)`；`ix_jobs_kind (kind, created_at)`。
- 状态：`queued → running → succeeded | failed`；`queued | running → cancelled`（admin）；`failed → queued`（重试，新 celery_task_id）。领取用条件更新。

### prices  <!-- planning/data-model.md#prices -->
- 类型：流水表（日线）　相关 story：US-11

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| code | CHAR(6) | 否 | | PK(1) | 股票代码，或指数 `000300`（与股票代码冲突时以 `kind` 区分） |
| kind | VARCHAR(5) | 否 | | PK(2), CHECK in (stock, index) | |
| trade_date | DATE | 否 | | PK(3) | |
| close_qfq | DECIMAL(20,6) | 否 | | CHECK > 0 | 前复权收盘价（指数为点位） |

- 交易日历 = `SELECT DISTINCT trade_date FROM prices WHERE kind = 'index' AND code = '000300'`。

### eval_runs
- 类型：流水表　相关 story：US-12

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | BIGINT UNSIGNED AI | 否 | | PK | |
| suite | VARCHAR(20) | 否 | | CHECK in (extraction_eps, rating_norm, retrieval, argument_change, parser_compare) | |
| params | JSON | 否 | | | |
| metrics | JSON | 否 | | | 形状见契约 `EvalRun` |
| created_by | BIGINT UNSIGNED | 是 | | FK users ON DELETE SET NULL | |
| created_at | DATETIME(6) | 否 | | | |

- 索引：`ix_eval_suite (suite, created_at)`。

### signal_runs
- 类型：流水表　相关 story：US-11

| 字段 | 类型 | 空 | 默认 | 约束 | 说明 |
|---|---|---|---|---|---|
| id | BIGINT UNSIGNED AI | 否 | | PK | |
| kind | VARCHAR(16) | 否 | | CHECK in (rev_mom_ic, breadth_ic, upgrade_event) | |
| params | JSON | 否 | | | |
| result | JSON | 否 | | | 形状见契约 `SignalRun` |
| created_at | DATETIME(6) | 否 | | | |

- 索引：`ix_signal_kind (kind, created_at)`。

## MongoDB（库名 `consensus`）

### parsed_docs
```json
{ "_id": "AP202609101829204192", "parser": "mineru", "parser_version": "4.0.12",
  "page_count": 12,
  "pages":  [{"page": 1, "text": "……"}],
  "blocks": [{"idx": 0, "page": 1, "type": "title|text|table|image_caption|list|header|footer",
              "text": "……", "html": "<table>…</table> 或 null", "bbox": [x0, y0, x1, y1], "level": 1}],
  "created_at": ISODate }
```
- `_id` = report_id；重解析时整文档替换（`replace_one(..., upsert=True)`）。页码从 1 开始；`page.text` 是该页所有块文本按阅读顺序拼接，供溯源校验使用。

### extraction_raw
```json
{ "_id": "AP…", "model": "deepseek-chat", "prompt_version": "extract.v1",
  "output": { …符合 contracts/types/llm/report_extraction.schema.json… },
  "table_forecasts": [ … 代码解析结果 … ], "created_at": ISODate }
```

## Milvus 2.5（数据库 `consensus`）

| 集合 | 主键 | 字段 | 索引 |
|---|---|---|---|
| chunks | `chunk_id` VARCHAR(64) = `{report_id}:{n}` | text（analyzer chinese）、dense FLOAT_VECTOR(1024)、sparse SPARSE_FLOAT_VECTOR、bm25（BM25 函数输出）、report_id、stock_code、broker_id INT64、report_date INT64（yyyymmdd）、page_start、page_end、block_type | dense HNSW COSINE；sparse SPARSE_INVERTED_INDEX IP；bm25 SPARSE_INVERTED_INDEX BM25 |
| points | `point_id` VARCHAR(40) | dense(1024)、report_id、stock_code、broker_id、report_date INT64、kind、verified BOOL | dense HNSW COSINE |

- 重建索引：按 report_id 删除再插入（`delete(filter='report_id == "…"')`）。

## Neo4j

见 spec §4.11。约束：`Company.code`、`Broker.name`、`Analyst.sac_no`、`Theme.code`、`Report.report_id` 唯一（`db/neo4j/0001_constraints.cypher`）。写入一律 `MERGE`；全量重建 = 删除全部节点后按 MySQL 重放。

## MinIO

| 桶 | 内容 |
|---|---|
| `consensus-reports` | `reports/{stock_code}/{report_id}.pdf` |
| `milvus` | Milvus 自己的数据（由 Milvus 管理） |

## 并发与一致性（汇总）

| 场景 | 方案 |
|---|---|
| 研报流水线各阶段领取 | `reports.status` 条件更新，rowcount 判定；清扫任务回退卡住的状态；`queued_at` 去重，避免 sweep 每 10 分钟重复投递同一批积压 |
| 元数据重复抓取 | `reports` 主键 upsert；`forecasts` 唯一键 upsert |
| 一致预期重算 | 先删后插（一个事务）；Redis 锁 `core.cache.lock(f"analytics:{code}", 900)`；拿不到锁时设 `dirty:analytics:{code}`（SET 900 秒），持锁的任务结束前检查 dirty，有就再算一遍（不丢更新） |
| 修正事件重算 | 唯一键 upsert |
| 关注列表 60 只上限 | 团队列表行 `FOR UPDATE` 作全局互斥 |
| 每用户一份进行中的晨报 | 生成列唯一键 `active_user`；冲突 → 409 `BRIEF_IN_PROGRESS` |
| 晨报复核 | 条件更新 `status = 'pending_review'` |
| 定时任务重复触发 | `jobs.idempotency_key` 唯一 |
| 登录失败计数 | 原子自增条件更新 |

## story 覆盖表

| story | 读 | 写 |
|---|---|---|
| US-01 | users | users |
| US-02 | watchlists, watchlist_items, stocks | watchlists, watchlist_items |
| US-03 | stocks | stocks, stock_aliases, brokers, reports, forecasts, jobs |
| US-04 | forecasts, consensus_snapshots, revision_events, reports, brokers | consensus_snapshots, revision_events |
| US-05 | reports, watchlist_items | reports, jobs；Mongo parsed_docs；MinIO |
| US-06 | reports；Mongo parsed_docs | forecasts, points, mentions, report_themes, analysts, report_analysts, extraction_issues, reports；Mongo extraction_raw |
| US-07 | points, reports | argument_changes；Milvus points |
| US-08 | mentions, report_themes, reports, analysts | Neo4j |
| US-09 | revision_events, consensus_snapshots, argument_changes, mentions, watchlist_items | briefs, brief_audit |
| US-10 | Milvus chunks；Mongo parsed_docs；reports | Milvus chunks（索引任务） |
| US-11 | consensus_snapshots, revision_events, prices | prices, signal_runs |
| US-12 | forecasts, reports, eval 数据文件 | eval_runs |
| US-13 | jobs | jobs |

## 有意不做的

- 不存历史成分股（信号研究的幸存者偏差在报告里写明）。
- 不存研报全文到 MySQL（全文在 MongoDB）。
- 不做用户可编辑的评级映射表（映射表是代码库里的 YAML，改映射 = 提交代码）。

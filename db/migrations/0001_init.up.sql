-- 0001_init: core schema (planning/data-model.md). Never edit after push; add new migrations.
CREATE TABLE users (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  username VARCHAR(64) NOT NULL,
  display_name VARCHAR(100) NOT NULL,
  password_hash VARCHAR(255) NOT NULL,
  role VARCHAR(16) NOT NULL,
  is_active TINYINT(1) NOT NULL DEFAULT 1,
  failed_logins INT NOT NULL DEFAULT 0,
  locked_until DATETIME(6) NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  CONSTRAINT uq_users_username UNIQUE (username),
  CONSTRAINT ck_users_role CHECK (role IN ('analyst','pm','admin')),
  CONSTRAINT ck_users_failed CHECK (failed_logins >= 0)
);

CREATE TABLE stocks (
  code CHAR(6) NOT NULL PRIMARY KEY,
  name VARCHAR(50) NOT NULL,
  exchange VARCHAR(2) NOT NULL,
  industry VARCHAR(50) NULL,
  in_csi300 TINYINT(1) NOT NULL DEFAULT 0,
  csi300_weight DECIMAL(20,6) NULL,
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  CONSTRAINT ck_stocks_exchange CHECK (exchange IN ('SH','SZ','BJ')),
  INDEX ix_stocks_csi300 (in_csi300)
);

CREATE TABLE stock_aliases (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  stock_code CHAR(6) NOT NULL,
  alias VARCHAR(100) NOT NULL,
  source VARCHAR(16) NOT NULL,
  CONSTRAINT fk_alias_stock FOREIGN KEY (stock_code) REFERENCES stocks(code) ON DELETE CASCADE,
  CONSTRAINT uq_alias UNIQUE (alias, stock_code),
  CONSTRAINT ck_alias_source CHECK (source IN ('short_name','full_name','stripped','manual')),
  INDEX ix_alias (alias)
);

CREATE TABLE brokers (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(50) NOT NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  CONSTRAINT uq_brokers_name UNIQUE (name)
);

CREATE TABLE analysts (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  em_author_id VARCHAR(20) NOT NULL,
  sac_no CHAR(13) NULL,
  name VARCHAR(50) NOT NULL,
  broker_id BIGINT UNSIGNED NOT NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  CONSTRAINT uq_analysts_em UNIQUE (em_author_id),
  CONSTRAINT uq_analysts_sac UNIQUE (sac_no),
  CONSTRAINT fk_analysts_broker FOREIGN KEY (broker_id) REFERENCES brokers(id) ON DELETE RESTRICT
);

CREATE TABLE reports (
  report_id VARCHAR(32) NOT NULL PRIMARY KEY,
  stock_code CHAR(6) NOT NULL,
  broker_id BIGINT UNSIGNED NOT NULL,
  title VARCHAR(300) NOT NULL,
  report_date DATE NOT NULL,
  em_rating_raw VARCHAR(20) NULL,
  em_rating_norm TINYINT NULL,
  broker_rating_raw VARCHAR(30) NULL,
  pdf_rating_raw VARCHAR(20) NULL,
  pdf_rating_norm TINYINT NULL,
  target_price DECIMAL(20,6) NULL,
  target_price_source VARCHAR(10) NULL,
  page_count SMALLINT NULL,
  industry VARCHAR(50) NULL,
  pdf_url VARCHAR(300) NULL,
  pdf_sha256 CHAR(64) NULL,
  pdf_size BIGINT UNSIGNED NULL,
  pdf_object_key VARCHAR(200) NULL,
  status VARCHAR(20) NOT NULL DEFAULT 'meta_only',
  parser VARCHAR(10) NULL,
  attempts INT NOT NULL DEFAULT 0,
  last_error VARCHAR(1000) NULL,
  queued_at DATETIME(6) NULL,
  index_status VARCHAR(8) NOT NULL DEFAULT 'pending',
  changes_status VARCHAR(8) NOT NULL DEFAULT 'pending',
  graph_status VARCHAR(8) NOT NULL DEFAULT 'pending',
  stage_attempts INT NOT NULL DEFAULT 0,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  CONSTRAINT fk_reports_stock FOREIGN KEY (stock_code) REFERENCES stocks(code) ON DELETE RESTRICT,
  CONSTRAINT fk_reports_broker FOREIGN KEY (broker_id) REFERENCES brokers(id) ON DELETE RESTRICT,
  CONSTRAINT ck_reports_em_rating CHECK (em_rating_norm IS NULL OR em_rating_norm BETWEEN 1 AND 5),
  CONSTRAINT ck_reports_pdf_rating CHECK (pdf_rating_norm IS NULL OR pdf_rating_norm BETWEEN 1 AND 5),
  CONSTRAINT ck_reports_tp CHECK (target_price IS NULL OR target_price > 0),
  CONSTRAINT ck_reports_tp_src CHECK ((target_price IS NULL AND target_price_source IS NULL) OR
    (target_price IS NOT NULL AND target_price_source IN ('eastmoney','pdf'))),
  CONSTRAINT ck_reports_parser CHECK (parser IS NULL OR parser IN ('mineru','docling')),
  CONSTRAINT ck_reports_status CHECK (status IN ('meta_only','pending','downloading','downloaded','parsing','parsed',
    'extracting','extracted','download_failed','parse_failed','extract_failed')),
  INDEX ix_reports_stock_date (stock_code, report_date),
  INDEX ix_reports_broker_stock_date (broker_id, stock_code, report_date),
  CONSTRAINT ck_reports_stages CHECK (index_status IN ('pending','done','failed') AND
    changes_status IN ('pending','done','failed') AND graph_status IN ('pending','done','failed')),
  INDEX ix_reports_status (status, updated_at),
  INDEX ix_reports_queued (status, queued_at),
  INDEX ix_reports_date (report_date, report_id),
  INDEX ix_reports_stages (status, index_status, changes_status, graph_status),
  INDEX ix_reports_sha (pdf_sha256)
);

CREATE TABLE report_analysts (
  report_id VARCHAR(32) NOT NULL,
  analyst_id BIGINT UNSIGNED NOT NULL,
  position TINYINT NOT NULL DEFAULT 0,
  PRIMARY KEY (report_id, analyst_id),
  CONSTRAINT fk_ra_report FOREIGN KEY (report_id) REFERENCES reports(report_id) ON DELETE CASCADE,
  CONSTRAINT fk_ra_analyst FOREIGN KEY (analyst_id) REFERENCES analysts(id) ON DELETE RESTRICT
);

CREATE TABLE forecasts (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  report_id VARCHAR(32) NOT NULL,
  stock_code CHAR(6) NOT NULL,
  broker_id BIGINT UNSIGNED NOT NULL,
  report_date DATE NOT NULL,
  metric VARCHAR(12) NOT NULL,
  fiscal_year SMALLINT NOT NULL,
  value DECIMAL(20,6) NOT NULL,
  source VARCHAR(10) NOT NULL,
  method VARCHAR(10) NOT NULL,
  page SMALLINT NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  CONSTRAINT fk_fc_report FOREIGN KEY (report_id) REFERENCES reports(report_id) ON DELETE CASCADE,
  CONSTRAINT uq_forecast UNIQUE (report_id, metric, fiscal_year, source),
  CONSTRAINT ck_fc_metric CHECK (metric IN ('eps','net_profit','revenue')),
  CONSTRAINT ck_fc_year CHECK (fiscal_year BETWEEN 2000 AND 2100),
  CONSTRAINT ck_fc_source CHECK (source IN ('eastmoney','pdf')),
  CONSTRAINT ck_fc_method CHECK (method IN ('eastmoney','table','llm')),
  INDEX ix_fc_consensus (stock_code, metric, fiscal_year, report_date),
  INDEX ix_fc_broker (broker_id, stock_code, metric, fiscal_year, report_date)
);

CREATE TABLE consensus_snapshots (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  stock_code CHAR(6) NOT NULL,
  metric VARCHAR(12) NOT NULL,
  fiscal_year SMALLINT NOT NULL,
  asof_date DATE NOT NULL,
  n_brokers INT NOT NULL,
  mean DECIMAL(20,6) NOT NULL,
  median DECIMAL(20,6) NOT NULL,
  std DECIMAL(20,6) NULL,
  high DECIMAL(20,6) NOT NULL,
  low DECIMAL(20,6) NOT NULL,
  dispersion DECIMAL(20,6) NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  CONSTRAINT fk_cs_stock FOREIGN KEY (stock_code) REFERENCES stocks(code) ON DELETE CASCADE,
  CONSTRAINT uq_snapshot UNIQUE (stock_code, metric, fiscal_year, asof_date),
  CONSTRAINT ck_cs_metric CHECK (metric IN ('eps','net_profit','revenue')),
  CONSTRAINT ck_cs_n CHECK (n_brokers >= 1)
);

CREATE TABLE revision_events (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  report_id VARCHAR(32) NOT NULL,
  prev_report_id VARCHAR(32) NULL,
  stock_code CHAR(6) NOT NULL,
  broker_id BIGINT UNSIGNED NOT NULL,
  event_date DATE NOT NULL,
  kind VARCHAR(16) NOT NULL,
  metric VARCHAR(12) NOT NULL DEFAULT '',
  fiscal_year SMALLINT NOT NULL DEFAULT 0,
  old_value DECIMAL(20,6) NULL,
  new_value DECIMAL(20,6) NULL,
  change_pct DECIMAL(20,6) NULL,
  direction VARCHAR(8) NOT NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  CONSTRAINT fk_rev_report FOREIGN KEY (report_id) REFERENCES reports(report_id) ON DELETE CASCADE,
  CONSTRAINT fk_rev_prev FOREIGN KEY (prev_report_id) REFERENCES reports(report_id) ON DELETE SET NULL,
  CONSTRAINT uq_revision UNIQUE (report_id, kind, metric, fiscal_year),
  CONSTRAINT ck_rev_kind CHECK (kind IN ('eps_revision','rating_change','tp_change','initiate')),
  CONSTRAINT ck_rev_dir CHECK (direction IN ('up','down','flat')),
  INDEX ix_rev_stock_date (stock_code, event_date),
  INDEX ix_rev_date (event_date, kind)
);

CREATE TABLE themes (
  code VARCHAR(32) NOT NULL PRIMARY KEY,
  name VARCHAR(50) NOT NULL,
  CONSTRAINT uq_themes_name UNIQUE (name)
);

CREATE TABLE report_themes (
  report_id VARCHAR(32) NOT NULL,
  theme_code VARCHAR(32) NOT NULL,
  PRIMARY KEY (report_id, theme_code),
  CONSTRAINT fk_rt_report FOREIGN KEY (report_id) REFERENCES reports(report_id) ON DELETE CASCADE,
  CONSTRAINT fk_rt_theme FOREIGN KEY (theme_code) REFERENCES themes(code) ON DELETE RESTRICT,
  INDEX ix_rt_theme (theme_code)
);

CREATE TABLE points (
  point_id VARCHAR(40) NOT NULL PRIMARY KEY,
  report_id VARCHAR(32) NOT NULL,
  stock_code CHAR(6) NOT NULL,
  broker_id BIGINT UNSIGNED NOT NULL,
  report_date DATE NOT NULL,
  idx TINYINT NOT NULL,
  kind VARCHAR(10) NOT NULL,
  text VARCHAR(500) NOT NULL,
  quote VARCHAR(1000) NOT NULL,
  page SMALLINT NOT NULL,
  verified TINYINT(1) NOT NULL DEFAULT 0,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  CONSTRAINT fk_points_report FOREIGN KEY (report_id) REFERENCES reports(report_id) ON DELETE CASCADE,
  CONSTRAINT ck_points_idx CHECK (idx BETWEEN 0 AND 11),
  CONSTRAINT ck_points_kind CHECK (kind IN ('bull','bear','catalyst','risk')),
  CONSTRAINT ck_points_page CHECK (page >= 1),
  INDEX ix_points_stock_date (stock_code, report_date),
  INDEX ix_points_report (report_id)
);

CREATE TABLE mentions (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  report_id VARCHAR(32) NOT NULL,
  stock_code CHAR(6) NOT NULL,
  name VARCHAR(100) NOT NULL,
  linked_code CHAR(6) NULL,
  relation VARCHAR(12) NOT NULL,
  quote VARCHAR(1000) NOT NULL,
  page SMALLINT NOT NULL,
  verified TINYINT(1) NOT NULL DEFAULT 0,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  CONSTRAINT fk_mentions_report FOREIGN KEY (report_id) REFERENCES reports(report_id) ON DELETE CASCADE,
  CONSTRAINT fk_mentions_linked FOREIGN KEY (linked_code) REFERENCES stocks(code) ON DELETE SET NULL,
  CONSTRAINT ck_mentions_rel CHECK (relation IN ('customer','supplier','competitor','peer','partner')),
  INDEX ix_mentions_report (report_id),
  INDEX ix_mentions_linked (linked_code, stock_code),
  INDEX ix_mentions_pair (stock_code, linked_code, relation)
);

CREATE TABLE argument_changes (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  report_id VARCHAR(32) NOT NULL,
  prev_report_id VARCHAR(32) NULL,
  change_key VARCHAR(60) NOT NULL,
  point_id VARCHAR(40) NULL,
  prev_point_id VARCHAR(40) NULL,
  prev_kind VARCHAR(10) NULL,
  prev_text VARCHAR(500) NULL,
  prev_quote VARCHAR(1000) NULL,
  prev_page SMALLINT NULL,
  label VARCHAR(14) NOT NULL,
  rerank_score DECIMAL(20,6) NULL,
  is_unique_view TINYINT(1) NOT NULL DEFAULT 0,
  baseline VARCHAR(4) NOT NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  CONSTRAINT fk_ac_report FOREIGN KEY (report_id) REFERENCES reports(report_id) ON DELETE CASCADE,
  CONSTRAINT fk_ac_prev FOREIGN KEY (prev_report_id) REFERENCES reports(report_id) ON DELETE SET NULL,
  CONSTRAINT fk_ac_point FOREIGN KEY (point_id) REFERENCES points(point_id) ON DELETE CASCADE,
  CONSTRAINT fk_ac_prev_point FOREIGN KEY (prev_point_id) REFERENCES points(point_id) ON DELETE SET NULL,
  CONSTRAINT uq_change UNIQUE (report_id, change_key),
  CONSTRAINT ck_ac_label CHECK (label IN ('new','same','strengthened','weakened','changed','dropped')),
  CONSTRAINT ck_ac_baseline CHECK (baseline IN ('prev','none')),
  INDEX ix_changes_report (report_id)
);

CREATE TABLE extraction_issues (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  report_id VARCHAR(32) NOT NULL,
  field VARCHAR(40) NOT NULL,
  issue VARCHAR(20) NOT NULL,
  detail VARCHAR(1000) NULL,
  occurred_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  CONSTRAINT fk_issues_report FOREIGN KEY (report_id) REFERENCES reports(report_id) ON DELETE CASCADE,
  CONSTRAINT ck_issues_issue CHECK (issue IN ('number_not_found','quote_not_found','unit_unknown','table_not_found',
    'schema_invalid','em_mismatch')),
  INDEX ix_issues_report (report_id),
  INDEX ix_issues_issue (issue)
);

CREATE TABLE watchlists (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  owner_id BIGINT UNSIGNED NULL,
  is_team TINYINT(1) NOT NULL DEFAULT 0,
  team_singleton TINYINT GENERATED ALWAYS AS (IF(is_team = 1, 1, NULL)) STORED,
  name VARCHAR(50) NOT NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  CONSTRAINT fk_wl_owner FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE CASCADE,
  CONSTRAINT uq_wl_owner UNIQUE (owner_id),
  CONSTRAINT uq_wl_team UNIQUE (team_singleton),
  CONSTRAINT ck_wl_team CHECK ((is_team = 1 AND owner_id IS NULL) OR (is_team = 0 AND owner_id IS NOT NULL))
);

CREATE TABLE watchlist_items (
  watchlist_id BIGINT UNSIGNED NOT NULL,
  stock_code CHAR(6) NOT NULL,
  added_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (watchlist_id, stock_code),
  CONSTRAINT fk_wi_wl FOREIGN KEY (watchlist_id) REFERENCES watchlists(id) ON DELETE CASCADE,
  CONSTRAINT fk_wi_stock FOREIGN KEY (stock_code) REFERENCES stocks(code) ON DELETE RESTRICT,
  INDEX ix_wi_stock (stock_code)
);

CREATE TABLE briefs (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  user_id BIGINT UNSIGNED NOT NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'drafting',
  active_user BIGINT UNSIGNED GENERATED ALWAYS AS (IF(status IN ('drafting','pending_review'), user_id, NULL)) STORED,
  thread_id VARCHAR(64) NOT NULL,
  window_start DATETIME(6) NOT NULL,
  window_end DATETIME(6) NOT NULL,
  events_json JSON NULL,
  draft_md MEDIUMTEXT NULL,
  final_md MEDIUMTEXT NULL,
  verification_json JSON NULL,
  used_fallback TINYINT(1) NOT NULL DEFAULT 0,
  reviewer_id BIGINT UNSIGNED NULL,
  reviewed_at DATETIME(6) NULL,
  error VARCHAR(1000) NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  CONSTRAINT fk_briefs_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT,
  CONSTRAINT fk_briefs_reviewer FOREIGN KEY (reviewer_id) REFERENCES users(id) ON DELETE SET NULL,
  CONSTRAINT uq_briefs_active UNIQUE (active_user),
  CONSTRAINT uq_briefs_thread UNIQUE (thread_id),
  CONSTRAINT ck_briefs_status CHECK (status IN ('drafting','pending_review','published','rejected','failed','expired')),
  CONSTRAINT ck_briefs_window CHECK (window_end > window_start),
  INDEX ix_briefs_user (user_id, created_at),
  INDEX ix_briefs_status (status, created_at)
);

CREATE TABLE brief_audit (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  brief_id BIGINT UNSIGNED NOT NULL,
  actor_id BIGINT UNSIGNED NULL,
  action VARCHAR(10) NOT NULL,
  before_md MEDIUMTEXT NULL,
  after_md MEDIUMTEXT NULL,
  comment VARCHAR(1000) NULL,
  occurred_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  CONSTRAINT fk_ba_brief FOREIGN KEY (brief_id) REFERENCES briefs(id) ON DELETE CASCADE,
  CONSTRAINT fk_ba_actor FOREIGN KEY (actor_id) REFERENCES users(id) ON DELETE SET NULL,
  CONSTRAINT ck_ba_action CHECK (action IN ('generate','edit','approve','reject','fail'))
);

CREATE TABLE jobs (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  kind VARCHAR(40) NOT NULL,
  params JSON NOT NULL,
  idempotency_key VARCHAR(100) NULL,
  status VARCHAR(10) NOT NULL DEFAULT 'queued',
  progress TINYINT NOT NULL DEFAULT 0,
  message VARCHAR(500) NULL,
  result JSON NULL,
  error VARCHAR(2000) NULL,
  celery_task_id VARCHAR(64) NULL,
  created_by BIGINT UNSIGNED NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  started_at DATETIME(6) NULL,
  finished_at DATETIME(6) NULL,
  CONSTRAINT fk_jobs_user FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE SET NULL,
  CONSTRAINT uq_jobs_idem UNIQUE (idempotency_key),
  CONSTRAINT ck_jobs_status CHECK (status IN ('queued','running','succeeded','failed','cancelled')),
  CONSTRAINT ck_jobs_progress CHECK (progress BETWEEN 0 AND 100),
  CONSTRAINT ck_jobs_kind CHECK (kind IN ('ingest_universe','ingest_backfill','ingest_incremental','analytics_recompute',
    'pipeline_sweep','parse_report','extract_report','index_report','changes_report','graph_rebuild','prices_sync',
    'brief_generate','eval_run','signal_run')),
  INDEX ix_jobs_status (status, created_at),
  INDEX ix_jobs_kind (kind, created_at)
);

CREATE TABLE prices (
  code CHAR(6) NOT NULL,
  kind VARCHAR(5) NOT NULL,
  trade_date DATE NOT NULL,
  close_qfq DECIMAL(20,6) NOT NULL,
  PRIMARY KEY (code, kind, trade_date),
  CONSTRAINT ck_prices_kind CHECK (kind IN ('stock','index')),
  CONSTRAINT ck_prices_close CHECK (close_qfq > 0)
);

CREATE TABLE eval_runs (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  suite VARCHAR(20) NOT NULL,
  params JSON NOT NULL,
  metrics JSON NOT NULL,
  created_by BIGINT UNSIGNED NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  CONSTRAINT fk_eval_user FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE SET NULL,
  CONSTRAINT ck_eval_suite CHECK (suite IN ('extraction_eps','rating_norm','retrieval','argument_change','parser_compare')),
  INDEX ix_eval_suite (suite, created_at)
);

CREATE TABLE signal_runs (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  kind VARCHAR(16) NOT NULL,
  params JSON NOT NULL,
  result JSON NOT NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  CONSTRAINT ck_signal_kind CHECK (kind IN ('rev_mom_ic','breadth_ic','upgrade_event')),
  INDEX ix_signal_kind (kind, created_at)
);

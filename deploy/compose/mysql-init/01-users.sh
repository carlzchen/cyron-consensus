#!/bin/bash
# Non-root accounts (data-model.md 约定): owner = DDL for migrations, app = DML only.
set -euo pipefail
mysql -uroot -p"${MYSQL_ROOT_PASSWORD}" <<SQL
CREATE USER IF NOT EXISTS 'consensus_owner'@'%' IDENTIFIED BY '${MYSQL_OWNER_PASSWORD}';
CREATE USER IF NOT EXISTS 'consensus_app'@'%' IDENTIFIED BY '${MYSQL_APP_PASSWORD}';
GRANT ALL PRIVILEGES ON consensus.* TO 'consensus_owner'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON consensus.* TO 'consensus_app'@'%';
FLUSH PRIVILEGES;
SQL

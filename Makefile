# Planner-owned. Worker gate = `make ci` (pipeline/pipe.py). Integration tests need Docker (testcontainers).
.PHONY: test lint ci ci-unit test-py test-web lint-py lint-web web-deps contracts env bootstrap migrate up down logs model-server create-admin backup test-infra test-infra-down

UV := uv run --frozen --all-packages
PY_DIRS := src tests native conftest.py

web/node_modules/.package-lock.json: web/package-lock.json
	cd web && npm ci --silent --no-audit --no-fund

web-deps: web/node_modules/.package-lock.json

lint-py:
	$(UV) ruff check $(PY_DIRS)
	$(UV) ruff format --check $(PY_DIRS)
	$(UV) mypy src native

lint-web: web-deps
	cd web && npx eslint src && npx vue-tsc --noEmit -p tsconfig.app.json

lint: lint-py lint-web

test-py:
	$(UV) pytest

test-web: web-deps
	cd web && npx vitest run

test: test-py test-web

ci: lint test

ci-unit: lint
	$(UV) pytest -m "not integration"
	cd web && npx vitest run

# Regenerate contract-derived code (planner only; outputs are committed).
contracts:
	$(UV) datamodel-codegen --input contracts/openapi.yaml --input-file-type openapi \
	  --output src/consensus/core/api_models.py --output-model-type pydantic_v2.BaseModel --target-python-version 3.12 \
	  --use-standard-collections --use-union-operator --field-constraints --use-double-quotes --disable-timestamp \
	  --enum-field-as-literal all --use-schema-description
	cd web && npx --yes openapi-typescript@7 ../contracts/openapi.yaml -o src/api/schema.d.ts

COMPOSE := docker compose --env-file .env -f deploy/compose/docker-compose.yml

env:
	@test -f .env && echo ".env exists, not overwriting" || $(UV) python scripts/gen_env.py > .env

up:
	cd web && npm ci --silent && npx vite build
	$(COMPOSE) up -d --build

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f --tail=100

# Migrations, MinIO bucket, Milvus collections, Neo4j constraints (runs inside the api container).
bootstrap:
	$(COMPOSE) run --rm api consensus bootstrap

migrate:
	$(COMPOSE) run --rm api consensus migrate

# Dumps MySQL and MongoDB into backups/<timestamp>/ (PDFs can be re-downloaded). Run before any `down -v`.
backup:
	@mkdir -p backups/$$(date +%Y%m%d-%H%M%S) && d=backups/$$(ls -t backups | head -1) && \
	set -a && . ./.env && set +a && \
	$(COMPOSE) exec -T mysql sh -c 'exec mysqldump -uroot -p"$$MYSQL_ROOT_PASSWORD" --single-transaction consensus' > $$d/mysql.sql && \
	$(COMPOSE) exec -T mongo sh -c 'exec mongodump -u consensus -p "$$MONGO_INITDB_ROOT_PASSWORD" --authenticationDatabase admin --db consensus --archive' > $$d/mongo.archive && \
	echo "backup written to $$d"

# Shared heavy test containers for parallel worktrees (the dispatcher exports CC_TEST_MYSQL_URL / CC_TEST_MILVUS_URI).
test-infra:
	docker run -d --name cc-test-mysql -e MYSQL_ROOT_PASSWORD=test -p 127.0.0.1:33306:3306 mysql:8.4 \
	  --innodb-buffer-pool-size=256M --max-connections=300 >/dev/null || docker start cc-test-mysql >/dev/null
	docker run -d --name cc-test-milvus -p 127.0.0.1:39530:19530 -e ETCD_USE_EMBED=true -e COMMON_STORAGETYPE=local \
	  milvusdb/milvus:v2.5.14 milvus run standalone >/dev/null || docker start cc-test-milvus >/dev/null
	docker run -d --name cc-test-mongo -p 127.0.0.1:37017:27017 mongo:7 --wiredTigerCacheSizeGB 0.5 >/dev/null || docker start cc-test-mongo >/dev/null
	docker run -d --name cc-test-minio -p 127.0.0.1:39000:9000 -e MINIO_ROOT_USER=testkey -e MINIO_ROOT_PASSWORD=testsecret123 \
	  pgsty/minio:latest server /data >/dev/null || docker start cc-test-minio >/dev/null
	docker run -d --name cc-test-neo4j -p 127.0.0.1:37687:7687 -e NEO4J_AUTH=neo4j/testneo4j123 \
	  -e NEO4J_server_memory_heap_max__size=512m -e NEO4J_server_memory_pagecache_size=128m neo4j:5.26-community \
	  >/dev/null || docker start cc-test-neo4j >/dev/null
	@echo "export CC_TEST_MYSQL_URL=mysql+pymysql://root:test@127.0.0.1:33306/ CC_TEST_MILVUS_URI=http://127.0.0.1:39530 CC_TEST_MONGO_URL=mongodb://127.0.0.1:37017 CC_TEST_MINIO_ENDPOINT=127.0.0.1:39000 CC_TEST_MINIO_ACCESS_KEY=testkey CC_TEST_MINIO_SECRET_KEY=testsecret123 CC_TEST_NEO4J_URI=bolt://127.0.0.1:37687 CC_TEST_NEO4J_PASSWORD=testneo4j123"

test-infra-down:
	-docker rm -f cc-test-mysql cc-test-milvus cc-test-mongo cc-test-minio cc-test-neo4j

# Prompts for the password in your terminal.
create-admin:
	$(COMPOSE) run --rm api consensus create-user $(or $(USER_NAME),admin) --role admin

model-server:
	set -a; . ./.env; set +a; PYTORCH_ENABLE_MPS_FALLBACK=1 uv run --frozen --all-packages --extra models \
	  uvicorn consensus_model_server.app:app \
	  --host $${CC_MODEL_SERVER_BIND:-127.0.0.1} --port 8101

# Planner-owned. Worker gate = `make ci` (pipeline/pipe.py). Integration tests need Docker (testcontainers).
.PHONY: test lint ci ci-unit test-py test-web lint-py lint-web web-deps contracts env bootstrap up down logs model-server create-admin

UV := uv run --frozen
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

# Prompts for the password in your terminal.
create-admin:
	$(COMPOSE) run --rm api consensus create-user $(or $(USER_NAME),admin) --role admin

model-server:
	set -a; . ./.env; set +a; uv run --frozen --all-packages --extra models uvicorn consensus_model_server.app:app \
	  --host $${CC_MODEL_SERVER_BIND:-127.0.0.1} --port 8101

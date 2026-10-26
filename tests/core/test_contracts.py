"""Planner regression tests: enums in core must equal the contracts (a contract change turns CI red)."""

from pathlib import Path

import yaml

from consensus.core.errors import ErrorCode
from consensus.core.jobs import JOB_KINDS

ROOT = Path(__file__).resolve().parents[2]
API = yaml.safe_load((ROOT / "contracts/openapi.yaml").read_text(encoding="utf-8"))
TASKS = yaml.safe_load((ROOT / "contracts/tasks.yaml").read_text(encoding="utf-8"))


def test_error_codes_equal_contract():
    assert {e.value for e in ErrorCode} == set(API["components"]["schemas"]["ErrorCode"]["enum"])


def test_job_kinds_equal_contract_and_tasks():
    assert list(JOB_KINDS) == API["components"]["schemas"]["JobKind"]["enum"]
    assert set(TASKS["job_kinds"]) == set(JOB_KINDS)
    for spec in TASKS["job_kinds"].values():
        assert spec["task"] in TASKS["tasks"]


def test_every_operation_has_module_and_router():
    from consensus.api.app import ROUTER_MODULES

    for path, item in API["paths"].items():
        for method, op in item.items():
            assert op.get("x-module") in ROUTER_MODULES, (path, method)


def test_migration_job_kinds_match():
    sql = (ROOT / "db/migrations/0001_init.up.sql").read_text(encoding="utf-8")
    for k in JOB_KINDS:
        assert f"'{k}'" in sql


def test_seed_themes_match_ruleset():
    themes = yaml.safe_load((ROOT / "contracts/rulesets/themes.yaml").read_text(encoding="utf-8"))["themes"]
    sql = (ROOT / "db/migrations/0002_seed.up.sql").read_text(encoding="utf-8")
    assert len(themes) == 40
    for t in themes:
        assert f"('{t['code']}', '{t['name']}')" in sql

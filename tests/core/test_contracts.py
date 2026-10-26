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


def test_architecture_core_table_names_exist():
    """Every `name(` / CONSTANT / Class listed in architecture.md §4 exists in the named core module."""
    import importlib
    import re

    text = (ROOT / "planning/architecture.md").read_text(encoding="utf-8")
    section = text.split("## 4. `consensus.core` 接口", 1)[1].split("## 5.", 1)[0]
    checked = 0
    for line in section.splitlines():
        m = re.match(r"\| `(core\.[a-z_.]+)`(?: / `core\.[a-z_.]+`)? \| (.*?) \|", line)
        if not m or m.group(1).startswith("core.testing"):
            continue
        mod = importlib.import_module("consensus." + m.group(1))
        for tok in re.findall(r"`([^`]+)`", m.group(2)):
            name = re.match(r"([A-Za-z_][A-Za-z0-9_]*)", tok.replace("Settings.", ""))
            if not name or tok.startswith(("INSERT", "@", "-", "make ")) or "=" in tok.split("(")[0]:
                continue
            n = name.group(1)
            if n in {"ContextManager", "Iterator", "MilvusClient", "dict", "list", "str", "int", "bool"}:
                continue
            classes = [v for v in vars(mod).values() if isinstance(v, type) and v.__module__ == mod.__name__]
            fields = {f for c in classes for f in getattr(c, "__dataclass_fields__", {})}
            fields |= {f for c in classes for f in getattr(c, "model_fields", {})}
            ok = hasattr(mod, n) or any(hasattr(c, n) for c in classes) or n in fields
            assert ok, f"{m.group(1)} has no {n} (architecture.md §4)"
            checked += 1
    assert checked > 60

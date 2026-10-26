import pytest

from consensus.core import llm
from consensus.core.errors import AppError, ErrorCode
from consensus.core.models import get_model_client
from consensus.core.vector import DENSE_DIM


def test_fake_llm_validates_schema(fake_llm):
    fake_llm.json_responses["argument_judge"] = {"label": "same", "reason": "同一逻辑"}
    assert llm.complete_json("argument_judge", "s", "u")["label"] == "same"
    fake_llm.json_responses["argument_judge"] = {"label": "bogus", "reason": "x"}
    with pytest.raises(AppError) as e:
        llm.complete_json("argument_judge", "s", "u")
    assert e.value.code == ErrorCode.LLM_SCHEMA_INVALID


def test_fake_llm_sequence_and_text(fake_llm):
    fake_llm.json_responses["argument_judge"] = [
        {"label": "same", "reason": "a"},
        {"label": "changed", "reason": "b"},
    ]
    assert llm.complete_json("argument_judge", "s", "u")["label"] == "same"
    assert llm.complete_json("argument_judge", "s", "u")["label"] == "changed"
    fake_llm.text_response = "hello world"
    assert "".join(llm.stream_text("s", "u")) == "hello world"
    assert [c[0] for c in fake_llm.calls] == ["json", "json", "text"]


def test_fake_models():
    m = get_model_client()
    e = m.embed(["海外毛利率提升", "海外毛利率改善", "银行净息差"])
    assert len(e[0].dense) == DENSE_DIM
    sim = lambda a, b: sum(x * y for x, y in zip(a.dense, b.dense, strict=True))  # noqa: E731
    assert sim(e[0], e[1]) > sim(e[0], e[2])
    s = m.rerank("海外毛利率", ["海外毛利率提升", "银行净息差"])
    assert s[0] > s[1]


def test_all_llm_schemas_load():
    for name in ("report_extraction", "forecast_fallback", "argument_judge", "brief_draft"):
        assert llm.load_schema(name)["title"] == name

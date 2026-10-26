"""Entity linking tests (spec §4.8 step 4, README §3)."""

from __future__ import annotations

import pytest

from consensus.core.db import session_scope
from consensus.core.testing import factories as f
from consensus.extract.linking import link_mention, link_mentions, normalize_name, resolve
from consensus.extract.llm_extract import VerifiedMention


def _mention(name: str, *, page: int = 1) -> VerifiedMention:
    return VerifiedMention(name=name, relation="peer", quote=name, page=page, verified=True)


def test_normalize_name_nfkc_whitespace_and_suffixes() -> None:
    assert normalize_name(" 海尔智家 股份有限公司 ") == "海尔智家"
    assert normalize_name("海尔智家(股份有限公司)") == "海尔智家(股份有限公司)"
    assert normalize_name("ＡＢＣ 公司") == "ABC"
    assert normalize_name("海尔　智家") == "海尔智家"
    assert normalize_name("") == ""


def test_resolve_requires_unique_code() -> None:
    assert resolve("海尔智家股份有限公司", {"海尔智家": {"600690"}}) == "600690"
    assert resolve("海尔智家股份有限公司", {"海尔智家": {"600690", "000921"}}) is None
    assert resolve("未知公司", {"海尔智家": {"600690"}}) is None


@pytest.mark.integration
def test_ac3_full_name_links_and_own_company_mention_is_dropped(mysql: str) -> None:
    f.stock("600690", "海尔智家")
    f.alias("600690", "海尔智家")
    f.alias("600690", "海尔智家股份有限公司", source="full_name")
    f.stock("000333", "美的集团")
    f.alias("000333", "美的集团")

    with session_scope() as session:
        assert link_mention(session, "海尔智家股份有限公司") == "600690"
        linked = link_mentions(
            session,
            [_mention("海尔智家股份有限公司"), _mention("美的集团"), _mention("不存在的公司")],
            own_code="000333",
        )

    assert [mention.name for mention in linked] == ["海尔智家股份有限公司", "不存在的公司"]
    assert [mention.linked_code for mention in linked] == ["600690", None]


@pytest.mark.integration
def test_alias_matching_ignores_whitespace_and_full_width(mysql: str) -> None:
    f.stock("600690", "海尔智家")
    f.alias("600690", "海尔智家")

    with session_scope() as session:
        assert link_mention(session, "　海尔 智家　") == "600690"


@pytest.mark.integration
def test_ambiguous_alias_is_not_linked(mysql: str) -> None:
    f.stock("600690", "海尔智家")
    f.stock("000921", "海信家电")
    f.alias("600690", "同名标的")
    f.alias("000921", "同名标的")

    with session_scope() as session:
        assert link_mention(session, "同名标的") is None

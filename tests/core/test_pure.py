from datetime import date
from decimal import Decimal

import pytest

from consensus.core import fiscal, ratings, serialize, verify


@pytest.mark.parametrize(
    ("d", "fy"), [(date(2026, 4, 30), 2025), (date(2026, 5, 1), 2026), (date(2026, 12, 31), 2026)]
)
def test_fy1(d, fy):
    assert fiscal.fy1(d) == fy


def test_fwd_blend_is_continuous_across_may_first():
    a, b = Decimal("6.0"), Decimal("6.6")
    v1 = fiscal.fwd_value(date(2026, 4, 30), a, b)
    v2 = fiscal.fwd_value(date(2026, 5, 1), a, b)
    assert abs(v1 - v2) < Decimal("0.01")
    assert fiscal.fwd_years(date(2026, 4, 30)) == (2026, 2027)
    assert fiscal.fwd_weight(date(2026, 12, 31)) == 0
    assert fiscal.fwd_weight(date(2026, 1, 1)) > Decimal("0.99")


@pytest.mark.parametrize(
    ("raw", "level"),
    [
        ("买入", 5),
        (" 增持 ", 4),
        ("增持（维持）", 4),
        ("增持(维持)", 4),
        ("中性", 3),
        ("减持", 2),
        ("卖出", 1),
        ("", None),
        (None, None),
        ("未知评级", None),
    ],
)
def test_normalize_rating(raw, level):
    assert ratings.normalize_rating(raw) == level


def test_quote_in_page_ignores_whitespace_and_punctuation():
    page = "公司海外收入同比增长 23.5%，主要受益于东南亚产能投放。"
    assert verify.quote_in_page("海外收入同比增长23.5%,主要受益于东南亚产能投放", page)
    assert not verify.quote_in_page("海外收入同比下降", page)
    assert not verify.quote_in_page("   ", page)


def test_numbers_and_units():
    assert verify.numbers_in("营收 1,234.5 亿元，EPS 6.18 元，增长-3%") == [
        Decimal("1234.5"),
        Decimal("6.18"),
        Decimal("-3"),
    ]
    assert verify.number_in_text(Decimal("6.18"), "2026E EPS 6.18")
    assert verify.number_in_text(Decimal("123.45"), "归母净利润（百万元） 12,345", factors=[Decimal("0.01")])
    assert not verify.number_in_text(Decimal("7"), "EPS 6.18")


def test_unverified_numbers_signed_and_percent():
    allowed = {Decimal("6.183"), Decimal("-0.03"), Decimal("0.052"), Decimal("85")}
    assert verify.unverified_numbers("一致预期 EPS 6.18 元，2026 年；上调 +5.2%，目标价 85", allowed) == []
    assert verify.unverified_numbers("下调 -3.0%", allowed) == []
    assert verify.unverified_numbers("下调 3.0%", allowed) == ["3.0%"]  # sign must match
    assert verify.unverified_numbers("目标价 99.9 元", allowed) == ["99.9"]
    assert verify.unverified_numbers("上调 15%", allowed) == ["15%"]  # small integers are checked too


def test_strip_refs_ignores_identifiers():
    allowed = {Decimal("6.18")}
    text = """# 晨报 2026-10-26
1. 美的集团（000333）EPS 6.18 [e3]，沪深300 成分；2026E、26E、2026Q3、H1、2026年10月26日 [12]"""
    assert verify.unverified_numbers(text, allowed) == []


def test_serialize():
    assert serialize.dec(Decimal("6.180000")) == "6.18"
    assert serialize.dec(Decimal("100")) == "100"
    assert serialize.dec(None) is None
    assert serialize.dec(Decimal("1.23456"), places=2) == "1.23"

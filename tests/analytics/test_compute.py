"""Pure-function tests for analytics (spec §4.4–§4.6, module README). No database, no Redis."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest

from consensus.analytics import compute
from consensus.analytics.compute import ForecastRow, ReportRow

ASOF = date(2026, 9, 30)
STOCK = "000333"


def fc(
    report_id: str,
    broker_id: int,
    report_date: date,
    value: str,
    *,
    metric: str = "eps",
    fiscal_year: int = 2026,
    source: str = "eastmoney",
    stock_code: str = STOCK,
) -> ForecastRow:
    return ForecastRow(
        report_id=report_id,
        broker_id=broker_id,
        report_date=report_date,
        metric=metric,
        fiscal_year=fiscal_year,
        value=Decimal(value),
        source=source,
        stock_code=stock_code,
    )


def report(
    report_id: str,
    broker_id: int = 1,
    report_date: date = ASOF,
    *,
    rating: int | None = 5,
    target_price: str | None = None,
    forecasts: tuple[ForecastRow, ...] = (),
    stock_code: str = STOCK,
) -> ReportRow:
    return ReportRow(
        report_id=report_id,
        stock_code=stock_code,
        broker_id=broker_id,
        report_date=report_date,
        em_rating_norm=rating,
        target_price=None if target_price is None else Decimal(target_price),
        forecasts=forecasts,
    )


def only_snapshot(forecasts: list[ForecastRow]) -> compute.SnapshotRow:
    rows = compute.consensus_snapshot(forecasts, ASOF)
    assert len(rows) == 1
    return rows[0]


# ------------------------------------------------------------------ consensus snapshot (spec §4.5)
def test_ac1_three_brokers_mean_median_std_dispersion() -> None:
    """Three brokers in the window, one earlier 5.9 superseded by 6.0."""
    forecasts = [
        fc("AP202608010000000001", 1, date(2026, 8, 1), "5.9"),
        fc("AP202609200000000002", 1, date(2026, 9, 20), "6.0"),
        fc("AP202609210000000003", 2, date(2026, 9, 21), "6.2"),
        fc("AP202609220000000004", 3, date(2026, 9, 22), "6.4"),
    ]

    s = only_snapshot(forecasts)

    assert (s.stock_code, s.metric, s.fiscal_year, s.asof_date) == (STOCK, "eps", 2026, ASOF)
    assert s.n_brokers == 3
    assert s.mean == Decimal("6.2")
    assert s.median == Decimal("6.2")
    assert s.std == Decimal("0.2")
    assert s.high == Decimal("6.4")
    assert s.low == Decimal("6.0")
    assert s.dispersion == Decimal("0.032258")


def test_ac2_forecast_on_the_90th_day_back_is_outside_the_window() -> None:
    """`asof - 90 days` is not counted; `asof - 89 days` is."""
    assert compute.consensus_snapshot([fc("AP1", 1, ASOF - timedelta(days=90), "6.0")], ASOF) == []

    inside = compute.consensus_snapshot([fc("AP1", 1, ASOF - timedelta(days=89), "6.0")], ASOF)
    assert [row.n_brokers for row in inside] == [1]


def test_forecast_after_asof_is_not_counted() -> None:
    forecasts = [fc("AP1", 1, ASOF + timedelta(days=1), "6.0")]
    assert compute.consensus_snapshot(forecasts, ASOF) == []


def test_same_broker_same_day_uses_the_larger_report_id() -> None:
    forecasts = [
        fc("AP000000000000000001", 1, ASOF, "6.0"),
        fc("AP000000000000000002", 1, ASOF, "6.3"),
    ]

    s = only_snapshot(forecasts)

    assert s.n_brokers == 1
    assert s.mean == Decimal("6.3")


def test_pdf_forecast_wins_over_eastmoney_in_the_same_report() -> None:
    forecasts = [
        fc("AP000000000000000001", 1, ASOF, "6.0"),
        fc("AP000000000000000001", 1, ASOF, "6.5", source="pdf"),
    ]

    s = only_snapshot(forecasts)

    assert s.n_brokers == 1
    assert s.mean == Decimal("6.5")


def test_single_broker_has_no_std_or_dispersion() -> None:
    s = only_snapshot([fc("AP1", 1, ASOF, "6.2")])

    assert s.n_brokers == 1
    assert s.mean == Decimal("6.2")
    assert s.median == Decimal("6.2")
    assert s.std is None
    assert s.dispersion is None


def test_dispersion_is_null_when_mean_is_near_zero() -> None:
    """n >= 2 and |mean| < 0.01: std exists, dispersion is NULL."""
    forecasts = [fc("AP1", 1, ASOF, "0.004"), fc("AP2", 2, ASOF, "-0.002")]

    s = only_snapshot(forecasts)

    assert s.mean == Decimal("0.001")
    assert s.std is not None
    assert s.dispersion is None


def test_median_of_an_even_count_averages_the_middle_two() -> None:
    forecasts = [
        fc("AP1", 1, ASOF, "6.0"),
        fc("AP2", 2, ASOF, "6.1"),
        fc("AP3", 3, ASOF, "6.3"),
        fc("AP4", 4, ASOF, "6.4"),
    ]

    s = only_snapshot(forecasts)

    assert s.median == Decimal("6.2")
    assert s.high == Decimal("6.4")
    assert s.low == Decimal("6.0")


def test_snapshot_groups_by_metric_and_fiscal_year() -> None:
    forecasts = [
        fc("AP1", 1, ASOF, "6.0", fiscal_year=2026),
        fc("AP1", 1, ASOF, "7.0", fiscal_year=2027),
        fc("AP1", 1, ASOF, "10.0", metric="net_profit", fiscal_year=2026),
    ]

    rows = compute.consensus_snapshot(forecasts, ASOF)

    assert [(r.metric, r.fiscal_year, r.n_brokers) for r in rows] == [
        ("eps", 2026, 1),
        ("eps", 2027, 1),
        ("net_profit", 2026, 1),
    ]


def test_results_are_rounded_to_six_places() -> None:
    forecasts = [fc("AP1", 1, ASOF, "1"), fc("AP2", 2, ASOF, "2"), fc("AP3", 3, ASOF, "2")]

    s = only_snapshot(forecasts)

    assert s.mean == Decimal("1.666667")
    assert s.median == Decimal("2")
    assert s.std == Decimal("0.577350")
    assert s.dispersion == Decimal("0.346410")


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (date(2026, 4, 30), (2025, 2026, 2027)),
        (date(2026, 5, 1), (2026, 2027, 2028)),
        (date(2026, 12, 31), (2026, 2027, 2028)),
    ],
)
def test_fy_window_switches_on_april_30_to_may_1(day: date, expected: tuple[int, int, int]) -> None:
    assert compute.fy_window(day) == expected


# ------------------------------------------------------------------ revisions (spec §4.6)
def eps_revisions(reports: list[ReportRow]) -> list[compute.RevisionRow]:
    return [r for r in compute.revision_events(reports) if r.kind == "eps_revision"]


def revision_pair(
    old: str, new: str, *, gap_days: int = 30, old_source: str = "eastmoney", new_source: str = "eastmoney"
) -> compute.RevisionRow | None:
    first_day = date(2026, 1, 5)
    second_day = first_day + timedelta(days=gap_days)
    first = report(
        "AP000000000000000001",
        1,
        first_day,
        rating=None,
        forecasts=(fc("AP000000000000000001", 1, first_day, old, source=old_source),),
    )
    second = report(
        "AP000000000000000002",
        1,
        second_day,
        rating=None,
        forecasts=(fc("AP000000000000000002", 1, second_day, new, source=new_source),),
    )
    rows = eps_revisions([first, second])
    assert len(rows) <= 1
    return rows[0] if rows else None


def test_ac3_eps_revision_up_with_change_pct() -> None:
    first_day, second_day = date(2026, 6, 1), date(2026, 9, 1)
    first = report(
        "AP202606010000000001",
        1,
        first_day,
        rating=None,
        forecasts=(fc("AP202606010000000001", 1, first_day, "6.0"),),
    )
    second = report(
        "AP202609010000000002",
        1,
        second_day,
        rating=None,
        forecasts=(fc("AP202609010000000002", 1, second_day, "6.3"),),
    )

    revisions = eps_revisions([second, first])  # input order must not matter

    assert len(revisions) == 1
    rev = revisions[0]
    assert (rev.report_id, rev.prev_report_id) == (second.report_id, first.report_id)
    assert (rev.stock_code, rev.broker_id, rev.event_date) == (STOCK, 1, second_day)
    assert (rev.metric, rev.fiscal_year) == ("eps", 2026)
    assert rev.direction == "up"
    assert rev.change_pct == Decimal("0.05")
    assert (rev.old_value, rev.new_value) == (Decimal("6.0"), Decimal("6.3"))


def test_ac4_rating_change_and_first_coverage_initiate() -> None:
    first_day, second_day = date(2026, 6, 1), date(2026, 9, 1)
    first = report("AP202606010000000001", 1, first_day, rating=4)
    second = report("AP202609010000000002", 1, second_day, rating=5)

    rows = compute.revision_events([first, second])
    initiates = [r for r in rows if r.kind == "initiate"]
    changes = [r for r in rows if r.kind == "rating_change"]

    assert len(initiates) == 1
    assert initiates[0].report_id == first.report_id
    assert initiates[0].prev_report_id is None
    assert (initiates[0].direction, initiates[0].new_value) == ("flat", Decimal("4"))
    assert (initiates[0].metric, initiates[0].fiscal_year) == ("", 0)

    assert len(changes) == 1
    assert (changes[0].report_id, changes[0].prev_report_id) == (second.report_id, first.report_id)
    assert (changes[0].direction, changes[0].old_value, changes[0].new_value) == (
        "up",
        Decimal("4"),
        Decimal("5"),
    )


def test_rating_downgrade_is_down() -> None:
    first = report("AP202606010000000001", 1, date(2026, 6, 1), rating=5)
    second = report("AP202609010000000002", 1, date(2026, 9, 1), rating=3)

    changes = [r for r in compute.revision_events([first, second]) if r.kind == "rating_change"]

    assert len(changes) == 1
    assert (changes[0].direction, changes[0].old_value, changes[0].new_value) == (
        "down",
        Decimal("5"),
        Decimal("3"),
    )


def test_rating_change_window_is_365_days() -> None:
    same_days_ago = report("AP000000000000000001", 1, date(2026, 9, 1) - timedelta(days=365), rating=4)
    current = report("AP000000000000000002", 1, date(2026, 9, 1), rating=5)
    assert [
        r.kind for r in compute.revision_events([same_days_ago, current]) if r.kind != "eps_revision"
    ] == [
        "initiate",
        "rating_change",
    ]

    too_old = report("AP000000000000000003", 1, date(2026, 9, 1) - timedelta(days=366), rating=4)
    rows = compute.revision_events([too_old, current])
    assert [r.kind for r in rows if r.kind in ("initiate", "rating_change")] == ["initiate", "initiate"]


def test_ac6_loss_narrowing_is_direction_up() -> None:
    rev = revision_pair("-1.00", "-0.50")

    assert rev is not None
    assert rev.direction == "up"
    assert rev.change_pct == Decimal("0.5")
    assert (rev.old_value, rev.new_value) == (Decimal("-1.00"), Decimal("-0.50"))


def test_small_old_value_has_no_change_pct_and_uses_the_absolute_difference() -> None:
    """|old| < 0.01 -> change_pct NULL; |new - old| < 0.005 -> flat, otherwise up/down."""
    flat = revision_pair("0.004", "0.0045")
    assert flat is not None
    assert (flat.direction, flat.change_pct) == ("flat", None)

    up = revision_pair("0.0", "0.02")
    assert up is not None
    assert (up.direction, up.change_pct) == ("up", None)


def test_flat_threshold_is_half_a_percent() -> None:
    inside = revision_pair("6.0", "6.02")
    assert inside is not None
    assert inside.direction == "flat"
    assert inside.change_pct == Decimal("0.003333")

    outside = revision_pair("6.0", "6.03")  # exactly 0.5% -> not flat
    assert outside is not None
    assert outside.direction == "up"
    assert outside.change_pct == Decimal("0.005")


def test_previous_forecast_older_than_180_days_is_not_compared() -> None:
    assert revision_pair("6.0", "6.3", gap_days=181) is None
    assert revision_pair("6.0", "6.3", gap_days=180) is not None


def test_revision_uses_the_pdf_forecast_of_a_report() -> None:
    first_day, second_day = date(2026, 6, 1), date(2026, 9, 1)
    first = report(
        "AP202606010000000001",
        1,
        first_day,
        rating=None,
        forecasts=(
            fc("AP202606010000000001", 1, first_day, "6.0"),
            fc("AP202606010000000001", 1, first_day, "6.5", source="pdf"),
        ),
    )
    second = report(
        "AP202609010000000002",
        1,
        second_day,
        rating=None,
        forecasts=(fc("AP202609010000000002", 1, second_day, "6.6"),),
    )

    revisions = eps_revisions([first, second])

    assert len(revisions) == 1
    assert revisions[0].old_value == Decimal("6.5")
    assert revisions[0].change_pct == Decimal("0.015385")


def test_revision_per_metric_and_fiscal_year() -> None:
    first_day, second_day = date(2026, 6, 1), date(2026, 9, 1)
    first = report(
        "AP202606010000000001",
        1,
        first_day,
        rating=None,
        forecasts=(
            fc("AP202606010000000001", 1, first_day, "6.0", fiscal_year=2026),
            fc("AP202606010000000001", 1, first_day, "7.0", fiscal_year=2027),
            fc(
                "AP202606010000000001",
                1,
                first_day,
                "10.0",
                metric="net_profit",
                fiscal_year=2026,
            ),
        ),
    )
    second = report(
        "AP202609010000000002",
        1,
        second_day,
        rating=None,
        forecasts=(
            fc("AP202609010000000002", 1, second_day, "6.3", fiscal_year=2026),
            fc("AP202609010000000002", 1, second_day, "7.2", fiscal_year=2027),
            fc(
                "AP202609010000000002",
                1,
                second_day,
                "11.0",
                metric="net_profit",
                fiscal_year=2026,
            ),
        ),
    )

    revisions = eps_revisions([first, second])

    assert {(r.metric, r.fiscal_year) for r in revisions} == {
        ("eps", 2026),
        ("eps", 2027),
        ("net_profit", 2026),
    }
    assert all(r.direction == "up" for r in revisions)


def test_brokers_are_compared_independently() -> None:
    first_day, second_day = date(2026, 6, 1), date(2026, 9, 1)
    first_one = report(
        "AP000000000000000001",
        1,
        first_day,
        rating=None,
        forecasts=(fc("AP000000000000000001", 1, first_day, "6.0"),),
    )
    first_two = report(
        "AP000000000000000002",
        2,
        first_day,
        rating=None,
        forecasts=(fc("AP000000000000000002", 2, first_day, "6.0"),),
    )
    second_one = report(
        "AP000000000000000003",
        1,
        second_day,
        rating=None,
        forecasts=(fc("AP000000000000000003", 1, second_day, "6.3"),),
    )
    second_two = report(
        "AP000000000000000004",
        2,
        second_day,
        rating=None,
        forecasts=(fc("AP000000000000000004", 2, second_day, "5.9"),),
    )

    revisions = eps_revisions([first_one, first_two, second_one, second_two])

    assert {(r.report_id, r.direction) for r in revisions} == {
        (second_one.report_id, "up"),
        (second_two.report_id, "down"),
    }


def test_tp_change_compares_target_prices_of_the_same_broker() -> None:
    first = report("AP202606010000000001", 1, date(2026, 6, 1), rating=None, target_price="80")
    second = report("AP202609010000000002", 1, date(2026, 9, 1), rating=None, target_price="88")

    changes = [r for r in compute.revision_events([first, second]) if r.kind == "tp_change"]

    assert len(changes) == 1
    assert (changes[0].report_id, changes[0].prev_report_id) == (second.report_id, first.report_id)
    assert (changes[0].direction, changes[0].change_pct) == ("up", Decimal("0.1"))
    assert (changes[0].old_value, changes[0].new_value) == (Decimal("80"), Decimal("88"))
    assert (changes[0].metric, changes[0].fiscal_year) == ("", 0)


def test_no_tp_change_without_a_previous_target_price() -> None:
    first = report("AP202606010000000001", 1, date(2026, 6, 1), rating=None)
    second = report("AP202609010000000002", 1, date(2026, 9, 1), rating=None, target_price="88")

    assert [r for r in compute.revision_events([first, second]) if r.kind == "tp_change"] == []


def test_tp_change_window_is_180_days() -> None:
    first = report("AP000000000000000001", 1, date(2026, 1, 1), rating=None, target_price="80")
    second = report(
        "AP000000000000000002", 1, date(2026, 1, 1) + timedelta(days=181), rating=None, target_price="88"
    )

    assert [r for r in compute.revision_events([first, second]) if r.kind == "tp_change"] == []


def test_report_without_rating_or_forecasts_creates_no_event() -> None:
    empty = report("AP202606010000000001", 1, date(2026, 6, 1), rating=None)

    assert compute.revision_events([empty]) == []

"""The build plan (rules rewrite, fix 2): target quantities, five sessions, retried daily."""

from __future__ import annotations

from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st

from qp.decision.plan import (
    FIRST_BUILD,
    PLAN_SESSIONS,
    REBALANCE,
    RESTART,
    BuildPlan,
    limit_sells,
    rung_sells,
    waives_turnover,
)

ETFS = frozenset({"NIFTYBEES", "LIQUIDBEES"})


def test_orders_are_what_is_left_to_reach_the_targets_sells_first() -> None:
    plan = BuildPlan({"A": 10, "B": 0, "C": 5})
    assert plan.orders({"B": 7, "C": 2, "Z": 3}) == [("B", -7), ("A", 10), ("C", 3)]
    assert plan.orders({"A": 10, "C": 5}) == []
    assert plan.unfilled({"A": 4, "C": 5}) == {"A": 6}


def test_a_plan_lasts_five_sessions() -> None:
    plan = BuildPlan({"A": 1})
    for _ in range(PLAN_SESSIONS):
        assert not plan.expired
        plan = plan.worked()
    assert plan.expired and PLAN_SESSIONS == 5


def test_a_name_sold_by_a_stop_leaves_the_plan() -> None:
    plan = BuildPlan({"A": 10, "B": 5}).without("A")
    assert plan.orders({}) == [("B", 5)]


def test_a_split_rescales_the_planned_quantity() -> None:
    plan = BuildPlan({"A": 10, "B": 3}).split("A", Decimal(2))
    assert plan.targets == {"A": 20, "B": 3}
    assert plan.split("Z", Decimal(2)).targets == plan.targets


def test_the_turnover_limit_is_waived_for_a_first_build_a_restart_and_a_thin_book() -> None:
    targets = {f"S{i}": 1 for i in range(25)}
    held = {f"S{i}": 1 for i in range(15)}
    kwargs = {"etfs": ETFS, "min_names": 15}
    assert waives_turnover(FIRST_BUILD, targets, held, **kwargs)
    assert waives_turnover(RESTART, targets, held, **kwargs)
    assert not waives_turnover(REBALANCE, targets, held, **kwargs)
    assert waives_turnover(REBALANCE, targets, dict(list(held.items())[:14]), **kwargs)
    # the one-ETF sleeve never holds 15 names, and that is not a thin book
    assert not waives_turnover(REBALANCE, {"NIFTYBEES": 10}, {"LIQUIDBEES": 2}, **kwargs)


def test_sells_are_cut_to_the_turnover_limit() -> None:
    orders = [("A", -100), ("B", -100), ("C", 50)]
    prices = {"A": 100.0, "B": 100.0, "C": 100.0}
    out = limit_sells(orders, prices, equity=40_000.0, limit=0.25)
    assert out == [("A", -50), ("B", -50), ("C", 50)]
    assert limit_sells(orders, prices, equity=100_000.0, limit=0.25) == orders


@given(
    st.lists(st.integers(1, 10_000), min_size=1, max_size=8),
    st.floats(1_000, 1e7),
    st.floats(0.01, 1.0),
)
def test_cut_sells_never_exceed_the_limit_or_the_order(
    quantities: list[int], equity: float, limit: float
) -> None:
    orders = [(f"S{i}", -q) for i, q in enumerate(quantities)]
    prices = {s: 123.45 for s, _ in orders}
    out = limit_sells(orders, prices, equity=equity, limit=limit)
    assert sum(-q * prices[s] for s, q in out) <= limit * equity * (1 + 1e-9)
    asked = dict(orders)
    assert all(asked[s] <= q < 0 for s, q in out)


def test_the_rung_sells_the_same_share_of_each_name_rounding_up() -> None:
    prices = {"A": 100.0, "B": 100.0, "LIQUIDBEES": 1000.0}
    held = {"A": 301, "B": 99, "LIQUIDBEES": 5}
    sells = rung_sells(held, prices, equity=50_000.0, cap=0.3, safe="LIQUIDBEES")
    assert sells == {"A": 189, "B": 62}  # 62.5% of each, rounded up
    assert rung_sells(held, prices, equity=1e6, cap=0.3, safe="LIQUIDBEES") == {}


@given(
    st.dictionaries(st.sampled_from("ABCDE"), st.integers(1, 10_000), min_size=1),
    st.floats(1_000, 1e7),
    st.floats(0.0, 1.0),
)
def test_after_the_rung_sells_the_book_is_within_the_cap(
    held: dict[str, int], equity: float, cap: float
) -> None:
    prices = {s: 97.35 for s in held}
    sells = rung_sells(held, prices, equity=equity, cap=cap, safe="LIQUIDBEES")
    assert all(0 <= n <= held[s] for s, n in sells.items())
    left = sum((q - sells.get(s, 0)) * prices[s] for s, q in held.items())
    assert left <= cap * equity * (1 + 1e-9) + 1e-6

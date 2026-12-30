"""What a holding with no usable price is worth (rules rewrite, fix 11)."""

from __future__ import annotations

from decimal import Decimal as D  # noqa: N817

import pytest
from hypothesis import given
from hypothesis import strategies as st

from qp.risk.marks import Stuck, mark_price, stressed


@pytest.mark.parametrize(
    ("cause", "sessions", "worth"),
    [
        ("unknown", 1, "65"),
        ("unknown", 21, "65"),
        ("unknown", 22, "0"),
        ("merged", 99, "100"),
        ("unverified", 99, "100"),
    ],
)
def test_the_price_a_stuck_holding_is_marked_at(cause: str, sessions: int, worth: str) -> None:
    assert mark_price(Stuck(10, D(100), cause, sessions)) == D(worth)


def test_one_small_unknown_name_is_not_stress() -> None:
    assert not stressed({"A": Stuck(10, D(100), "unknown", 1)}, equity=D(100_000))


def test_two_unknown_names_or_over_a_fifth_of_the_book_is_stress() -> None:
    one = Stuck(10, D(100), "unknown", 1)
    assert stressed({"A": one, "B": one}, equity=D(100_000))
    assert stressed({"A": one}, equity=D(4_999))  # 1,000 of it
    assert not stressed({"A": one}, equity=D(5_000))


def test_names_with_a_known_cause_are_not_stress() -> None:
    stuck = {s: Stuck(100, D(100), "merged", 3) for s in "AB"}
    assert not stressed(stuck, equity=D(100))


@given(st.integers(1, 10_000), st.integers(1, 100), st.sampled_from(["unknown", "merged"]))
def test_a_mark_is_never_above_the_last_price(last: int, sessions: int, cause: str) -> None:
    assert 0 <= mark_price(Stuck(1, D(last), cause, sessions)) <= last


def test_a_name_already_marked_at_nothing_is_not_stress_any_more() -> None:
    dead = Stuck(10, D(100), "unknown", 22)
    assert not stressed({"A": dead, "B": dead}, equity=D(1_000))

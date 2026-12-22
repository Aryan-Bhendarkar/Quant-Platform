"""Price-data quality checks (P0-05). Every symbol and number below is made up."""

from datetime import date, timedelta

import polars as pl
import pytest

from qp.data import corporate_actions as ca
from qp.data import quality as q

DAY0 = date(2020, 1, 1)


def _px(closes: list[float], symbol: str = "ABC", series: str = "EQ") -> pl.DataFrame:
    n = len(closes)
    return pl.DataFrame(
        {
            "date": [DAY0 + timedelta(days=i) for i in range(n)],
            "symbol": [symbol] * n,
            "series": [series] * n,
            "open": closes,
            "high": closes,
            "low": closes,
            "close": closes,
        }
    )


def _applied(ex: date, factor: float, symbol: str = "ABC") -> pl.DataFrame:
    row = dict.fromkeys(ca.ACTION_SCHEMA)
    row |= {
        "symbol": symbol, "kind": "bonus", "ex_date": ex, "factor": factor, "as_of": ex,
        "status": "applied", "source": "t.csv", "company": "", "series": "EQ", "ratio": "",
        "reason": "", "purpose": "",
    }  # fmt: skip
    return pl.DataFrame([row], schema=ca.ACTION_SCHEMA)


def _none() -> pl.DataFrame:
    return pl.DataFrame(schema=ca.ACTION_SCHEMA)


def test_action_columns_match_the_table() -> None:
    assert list(ca.ACTION_SCHEMA) == q.ACTION_COLUMNS


def test_duplicate_rows_are_found() -> None:
    frame = pl.concat([_px([10.0, 11.0]), _px([10.0])])
    assert q.duplicate_rows(frame).height == 2
    assert q.duplicate_rows(_px([10.0, 11.0])).is_empty()


def test_same_day_in_two_series_is_not_a_duplicate() -> None:
    assert q.duplicate_rows(pl.concat([_px([10.0]), _px([10.0], series="BE")])).is_empty()


@pytest.mark.parametrize("bad", [0.0, -1.0])
def test_zero_and_negative_prices_are_found(bad: float) -> None:
    frame = _px([10.0, bad, 12.0])
    assert q.bad_prices(frame)["date"].to_list() == [DAY0 + timedelta(days=1)]


def test_a_missing_close_is_a_bad_price() -> None:
    frame = _px([10.0, 11.0]).with_columns(pl.Series("close", [10.0, None], dtype=pl.Float64))
    assert q.bad_prices(frame).height == 1


def test_missing_and_extra_sessions() -> None:
    sessions = [DAY0, DAY0 + timedelta(days=1), DAY0 + timedelta(days=2)]
    missing, extra = q.missing_sessions(
        [DAY0, DAY0 + timedelta(days=2), DAY0 + timedelta(days=5)], sessions
    )
    assert missing == [DAY0 + timedelta(days=1)]
    assert extra == [DAY0 + timedelta(days=5)]


def test_moves_over_40_percent_only_and_by_own_previous_close() -> None:
    frame = _px([100.0, 139.0, 50.0, 50.0])  # +39% no, -64% yes
    moves = q.big_moves(frame)
    assert moves["date"].to_list() == [DAY0 + timedelta(days=2)]
    assert moves["ratio"][0] == pytest.approx(50 / 139)


def test_a_halving_with_a_matching_bonus_is_explained() -> None:
    moves = q.explain_moves(
        q.big_moves(_px([100.0, 50.0, 50.0])), _applied(DAY0 + timedelta(days=1), 0.5)
    )
    assert moves["explained"].to_list() == [True]


def test_the_action_may_fall_on_a_day_the_stock_did_not_trade() -> None:
    frame = _px([100.0, 50.0]).with_columns(pl.Series("date", [DAY0, DAY0 + timedelta(days=3)]))
    moves = q.explain_moves(q.big_moves(frame), _applied(DAY0 + timedelta(days=2), 0.5))
    assert moves["explained"].to_list() == [True]


def test_an_action_that_does_not_fit_the_move_does_not_explain_it() -> None:
    moves = q.explain_moves(
        q.big_moves(_px([100.0, 50.0, 50.0])), _applied(DAY0 + timedelta(days=1), 0.1)
    )
    assert moves["explained"].to_list() == [False]


def test_rejected_and_other_symbols_do_not_explain() -> None:
    other = _applied(DAY0 + timedelta(days=1), 0.5, symbol="ZZZ")
    rejected = _applied(DAY0 + timedelta(days=1), 0.5).with_columns(
        pl.lit("rejected").alias("status")
    )
    frame = _px([100.0, 50.0, 50.0])
    assert q.explain_moves(q.big_moves(frame), other)["explained"].to_list() == [False]
    assert q.explain_moves(q.big_moves(frame), rejected)["explained"].to_list() == [False]


def test_a_clean_ratio_without_an_action_is_inferred_not_applied() -> None:
    moves = q.explain_moves(q.big_moves(_px([100.0, 99.0, 20.0, 20.0, 21.0])), _none())
    assert moves["inferred_factor"].to_list() == [pytest.approx(0.2, rel=0.05)]
    rows = q.inferred_actions(moves)
    assert rows["status"].to_list() == ["inferred"]
    assert rows["kind"].to_list() == ["split_or_bonus"]
    assert rows["ex_date"].to_list() == [DAY0 + timedelta(days=2)]


def test_a_spike_that_reverses_is_not_inferred() -> None:
    moves = q.explain_moves(q.big_moves(_px([100.0, 50.0, 100.0, 100.0])), _none())
    assert moves["reversal"][0]
    assert moves["inferred_factor"][0] is None


def test_a_messy_ratio_is_unexplained_and_not_inferred() -> None:
    moves = q.explain_moves(q.big_moves(_px([100.0, 100.0, 44.0, 44.0])), _none())
    assert moves["explained"].to_list() == [False]
    assert moves["inferred_factor"].to_list() == [None]
    assert q.inferred_actions(moves).is_empty()


def test_no_moves_gives_empty_columns() -> None:
    out = q.explain_moves(q.big_moves(_px([100.0, 101.0])), _none())
    assert out.is_empty()
    assert {"explained", "inferred_factor"} <= set(out.columns)


def test_an_action_filed_under_the_new_symbol_explains_a_move_under_the_old_one() -> None:
    history = pl.DataFrame(
        {
            "security_id": ["S1", "S1"],
            "symbol": ["ABC", "NEWABC"],
            "valid_from": [DAY0 - timedelta(days=100), DAY0 + timedelta(days=100)],
            "valid_to": [DAY0 + timedelta(days=99), None],
            "as_of": [DAY0 - timedelta(days=100), DAY0 + timedelta(days=100)],
        }
    )
    frame = _px([100.0, 99.0, 50.0, 50.0])
    action = _applied(DAY0 + timedelta(days=2), 0.5, symbol="NEWABC")
    assert q.explain_moves(q.big_moves(frame), action)["explained"].to_list() == [False]
    with_history = q.explain_moves(q.big_moves(frame), action, history)
    assert with_history["explained"].to_list() == [True]


def test_a_symbol_held_by_two_companies_is_not_merged_when_explaining() -> None:
    history = pl.DataFrame(
        {
            "security_id": ["S1", "S2"],
            "symbol": ["ABC", "ABC"],
            "valid_from": [DAY0 - timedelta(days=100), DAY0 + timedelta(days=100)],
            "valid_to": [DAY0 + timedelta(days=99), None],
            "as_of": [DAY0 - timedelta(days=100), DAY0 + timedelta(days=100)],
        }
    )
    frame = _px([100.0, 99.0, 50.0, 50.0])
    action = _applied(DAY0 + timedelta(days=2), 0.5)
    assert q.explain_moves(q.big_moves(frame), action, history)["explained"].to_list() == [True]

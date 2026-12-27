"""Corporate actions (P0-05): parsing NSE purposes and point-in-time adjusted prices.

Every symbol and number below is made up.
"""

import math
from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from qp.data import corporate_actions as ca
from qp.validation.holdout import holdout_start

DAY0 = date(2020, 1, 1)


def _prices(symbol: str = "ABC", n: int = 20, close: float = 100.0) -> pl.DataFrame:
    days = [DAY0 + timedelta(days=i) for i in range(n)]
    return pl.DataFrame(
        {
            "date": days,
            "symbol": [symbol] * n,
            "series": ["EQ"] * n,
            "open": [close] * n,
            "high": [close] * n,
            "low": [close] * n,
            "close": [close] * n,
            "last": [close] * n,
            "prev_close": [close] * n,
            "volume": [1000] * n,
        }
    )


def _action(
    kind: str,
    ex: date,
    *,
    factor: float | None = None,
    amount: float | None = None,
    symbol: str = "ABC",
    as_of: date | None = None,
    status: str = "applied",
) -> dict[str, object]:
    return {
        "symbol": symbol,
        "company": "Abc Ltd",
        "series": "EQ",
        "kind": kind,
        "ex_date": ex,
        "factor": factor,
        "amount": amount,
        "ratio": "x",
        "as_of": as_of or ex,
        "source": "test.csv",
        "status": status,
        "reason": "",
        "purpose": "p",
    }


def _actions(*rows: dict[str, object]) -> pl.DataFrame:
    return pl.DataFrame(list(rows), schema=ca.ACTION_SCHEMA)


def _adj_close(prices: pl.DataFrame, actions: pl.DataFrame, asof: date) -> list[float]:
    return ca.adjusted_prices(prices, actions, asof)["adj_close"].to_list()


# ---------------------------------------------------------------- parsing


@pytest.mark.parametrize(
    ("purpose", "kind", "factor"),
    [
        (
            "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share",
            "split",
            0.2,
        ),
        ("Fv Split Rs.10 To Re.1", "split", 0.1),
        ("FV Splt Frm Rs 10 To Rs 5", "split", 0.5),
        ("Bonus 1:1", "bonus", 0.5),
        ("Bonus 1:2", "bonus", 2 / 3),
        ("Bonus 2:3", "bonus", 3 / 5),
        ("Bonus - 1:4", "bonus", 0.8),
        ("AGM/Div-Rs.5/Bonus 1:1", "bonus", 0.5),
        (
            "Face Valus Split (Sub-Division) - From Rs 10/- Per To Rs 2/- Per Share",
            "split",
            0.2,
        ),  # CORPBANK 2015
    ],
)
def test_split_and_bonus_purposes(purpose: str, kind: str, factor: float) -> None:
    parsed = ca.parse_purpose(purpose, face_value=None)
    found = [a for a in parsed.actions if a.kind == kind]
    assert len(found) == 1
    assert found[0].status == "applied"
    assert found[0].factor == pytest.approx(factor)


def test_one_purpose_can_hold_a_split_a_bonus_and_a_dividend() -> None:
    parsed = ca.parse_purpose(
        "Bonus 1:1 / Face Value Split From Rs 10/- To Re 1/- / Dividend - Rs 2 Per Share", None
    )
    assert sorted(a.kind for a in parsed.actions) == ["bonus", "dividend", "split"]
    dividend = next(a for a in parsed.actions if a.kind == "dividend")
    assert dividend.amount == pytest.approx(2.0)  # not the Rs 10 of the split


@pytest.mark.parametrize(
    ("purpose", "face_value", "amount"),
    [
        ("Dividend - Rs 5 Per Share", None, 5.0),
        ("Annual General Meeting / Dividend - Re 1/- Per Share", None, 1.0),
        ("Interim Dividend - Rs 3.50 Per Share (Purpose Revised)", None, 3.5),
        ("Int Div-Rs.2/- Per Share", None, 2.0),
        ("Dividend- 250%", 2.0, 5.0),  # percent of face value
    ],
)
def test_dividend_purposes(purpose: str, face_value: float | None, amount: float) -> None:
    parsed = ca.parse_purpose(purpose, face_value)
    assert [a.kind for a in parsed.actions] == ["dividend"]
    assert parsed.actions[0].amount == pytest.approx(amount)


def test_a_dividend_without_an_amount_is_counted_not_guessed() -> None:
    parsed = ca.parse_purpose("Interim Dividend", None)
    assert parsed.actions == []
    assert parsed.unparsed_dividend


def test_percent_dividend_needs_a_face_value() -> None:
    parsed = ca.parse_purpose("Dividend- 250%", None)
    assert parsed.actions == []
    assert parsed.unparsed_dividend


@pytest.mark.parametrize(
    ("purpose", "category"),
    [
        ("Annual General Meeting", None),
        ("Rights 1:5 @ Premium Rs 100/-", "rights"),
        ("Demerger", "demerger"),
        ("Buy Back", "buyback"),
        ("Interest Payment", None),
    ],
)
def test_other_purposes_are_not_modelled(purpose: str, category: str | None) -> None:
    parsed = ca.parse_purpose(purpose, None)
    assert parsed.actions == []
    assert parsed.not_modelled == category


@pytest.mark.parametrize(
    "purpose",
    ["Scheme Of Arrangement - Bonus NCRPS 1:1", "Bonus Debentures 1:1", "Bonus 1 DVR : 1 Eq Share"],
)
def test_a_bonus_that_is_not_equity_is_rejected_not_applied(purpose: str) -> None:
    parsed = ca.parse_purpose(purpose, None)
    assert [a.status for a in parsed.actions] == ["rejected"]
    assert parsed.actions[0].reason


def test_a_split_that_changes_nothing_is_rejected() -> None:
    parsed = ca.parse_purpose("Fv Split Rs 10 To Rs 10", None)
    assert [a.status for a in parsed.actions] == ["rejected"]


def _raw(rows: list[tuple[str, str, str, date]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "symbol": [r[0] for r in rows],
            "company": ["Co"] * len(rows),
            "series": ["EQ"] * len(rows),
            "purpose": [r[1] for r in rows],
            "face_value": [10.0] * len(rows),
            "ex_date": [r[3] for r in rows],
            "source": [r[2] for r in rows],
        }
    )


def test_build_dedupes_revised_rows_and_keeps_the_source_file() -> None:
    ex = date(2019, 5, 6)
    raw = _raw(
        [("ABC", "Bonus 1:1", "a.csv", ex), ("ABC", "Bonus 1:1 (Purpose Revised)", "b.csv", ex)]
    )
    built = ca.build_actions(raw)
    assert built.frame.height == 1
    assert built.frame["status"].to_list() == ["applied"]
    assert built.frame["source"].to_list() == ["a.csv"]
    assert built.report["duplicates_removed"] == 1


def test_build_rejects_conflicting_rows_for_the_same_day() -> None:
    ex = date(2019, 5, 6)
    raw = _raw([("ABC", "Bonus 1:1", "a.csv", ex), ("ABC", "Bonus 1:2", "b.csv", ex)])
    built = ca.build_actions(raw)
    assert built.frame["status"].to_list() == ["rejected", "rejected"]
    assert built.report["conflicts"] == 2


def test_build_sets_as_of_to_the_ex_date_and_counts_what_it_skipped() -> None:
    raw = _raw(
        [
            ("ABC", "Bonus 1:1", "a.csv", date(2019, 5, 6)),
            ("ABC", "Interim Dividend", "a.csv", date(2019, 6, 6)),
            ("ABC", "Rights 1:5", "a.csv", date(2019, 7, 6)),
            ("ABC", "Annual General Meeting", "a.csv", date(2019, 8, 6)),
        ]
    )
    built = ca.build_actions(raw)
    assert built.frame["as_of"].to_list() == built.frame["ex_date"].to_list()
    assert built.report["dividend_unparsed"] == 1
    assert built.report["not_modelled"] == {"rights": 1}
    assert built.report["rows_read"] == 4


def test_read_nse_files_reads_the_real_columns(tmp_path: Path) -> None:
    folder = tmp_path / "raw" / "corporate_actions" / "equity"
    folder.mkdir(parents=True)
    (folder / "CF-CA-equities-01-01-2010-to-31-12-2010.csv").write_text(
        '"SYMBOL","COMPANY NAME","SERIES","PURPOSE","FACE VALUE","EX-DATE","RECORD DATE",'
        '"BOOK CLOSURE START DATE","BOOK CLOSURE END DATE"\n'
        '"LITL","Lanco","EQ","Fv Split Rs.10 To Re.1","1","04-Jan-2010","05-Jan-2010","-","-"\n',
        encoding="utf-8-sig",
    )
    raw = ca.read_nse_files(tmp_path)
    assert raw.row(0, named=True) | {"source": ""} == {
        "symbol": "LITL",
        "company": "Lanco",
        "series": "EQ",
        "purpose": "Fv Split Rs.10 To Re.1",
        "face_value": 1.0,
        "ex_date": date(2010, 1, 4),
        "source": "",
    }


def test_read_nse_files_without_files_says_so(tmp_path: Path) -> None:
    with pytest.raises(ca.ActionsError, match="corporate_actions"):
        ca.read_nse_files(tmp_path)


def test_unmatched_actions_are_counted_not_dropped() -> None:
    actions = _actions(
        _action("bonus", date(2015, 1, 5), factor=0.5, symbol="ABC"),
        _action("bonus", date(2015, 1, 5), factor=0.5, symbol="ZZZ"),
        _action("bonus", date(2025, 1, 5), factor=0.5, symbol="LATE"),
    )
    unmatched = ca.unmatched_actions(actions, traded=["ABC"], history=None, cutoff=date(2025, 1, 1))
    assert unmatched["symbol"].to_list() == ["ZZZ"]  # LATE is after the cutoff: not checkable


def test_a_renamed_symbol_matches_through_the_security_master() -> None:
    history = pl.DataFrame(
        {
            "security_id": ["S1", "S1"],
            "symbol": ["OLD", "NEW"],
            "valid_from": [date(2010, 1, 1), date(2016, 1, 1)],
            "valid_to": [date(2015, 12, 31), None],
            "as_of": [date(2010, 1, 1), date(2016, 1, 1)],
        }
    )
    actions = _actions(_action("bonus", date(2012, 1, 5), factor=0.5, symbol="OLD"))
    assert ca.unmatched_actions(
        actions, traded=["NEW"], history=history, cutoff=date(2025, 1, 1)
    ).is_empty()


# ------------------------------------------------------------ adjustment


def test_split_adjusts_the_days_before_the_ex_date_only() -> None:
    ex = DAY0 + timedelta(days=10)
    prices = _prices()
    prices = prices.with_columns(
        pl.when(pl.col("date") >= ex)
        .then(pl.col("close") * 0.5)
        .otherwise(pl.col("close"))
        .alias("close")
    )
    out = _adj_close(prices, _actions(_action("bonus", ex, factor=0.5)), DAY0 + timedelta(days=19))
    assert out == pytest.approx([50.0] * 20)  # continuous: the ex-date itself is not adjusted


def test_adj_factor_is_one_on_and_after_the_ex_date() -> None:
    ex = DAY0 + timedelta(days=10)
    out = ca.adjusted_prices(
        _prices(), _actions(_action("split", ex, factor=0.2)), DAY0 + timedelta(days=19)
    )
    factors = dict(zip(out["date"].to_list(), out["adj_factor"].to_list(), strict=True))
    assert factors[ex - timedelta(days=1)] == pytest.approx(0.2)
    assert factors[ex] == 1.0


def test_rejected_and_inferred_actions_are_never_applied() -> None:
    ex = DAY0 + timedelta(days=10)
    actions = _actions(
        _action("bonus", ex, factor=0.5, status="rejected"),
        _action("split_or_bonus", ex, factor=0.5, status="inferred"),
    )
    assert set(_adj_close(_prices(), actions, DAY0 + timedelta(days=19))) == {100.0}


def test_volume_moves_the_other_way() -> None:
    ex = DAY0 + timedelta(days=10)
    out = ca.adjusted_prices(
        _prices(), _actions(_action("split", ex, factor=0.1)), DAY0 + timedelta(days=19)
    )
    assert out["adj_volume"][0] == pytest.approx(10_000.0)


def test_keep_key_returns_one_key_for_a_renamed_company() -> None:
    old, new = (
        _prices("OLD", 5),
        _prices("NEW", 5).with_columns((pl.col("date") + pl.duration(days=5)).alias("date")),
    )
    history = pl.DataFrame(
        {
            "security_id": ["S1", "S1"],
            "symbol": ["OLD", "NEW"],
            "valid_from": [DAY0, DAY0 + timedelta(days=5)],
            "valid_to": [DAY0 + timedelta(days=4), None],
            "as_of": [DAY0, DAY0],
        },
        schema_overrides={"valid_to": pl.Date},
    )
    asof = DAY0 + timedelta(days=9)
    out = ca.adjusted_prices(pl.concat([old, new]), _actions(), asof, history, keep_key=True)
    assert out["security_key"].to_list() == ["S1"] * 10
    assert "security_key" not in ca.adjusted_prices(old, _actions(), asof, history).columns


def test_rows_after_asof_are_not_returned() -> None:
    out = ca.adjusted_prices(_prices(), _actions(), DAY0 + timedelta(days=4))
    assert out.height == 5


def test_dividend_is_a_separate_total_return_factor() -> None:
    ex = DAY0 + timedelta(days=10)
    out = ca.adjusted_prices(
        _prices(), _actions(_action("dividend", ex, amount=5.0)), DAY0 + timedelta(days=19)
    )
    assert out["adj_close"].to_list() == [100.0] * 20  # price continuity ignores dividends
    assert out["tr_factor"][0] == pytest.approx(0.95)
    assert out["tr_factor"][-1] == 1.0
    assert out["tr_close"][0] == pytest.approx(95.0)


def test_a_dividend_with_no_earlier_price_is_skipped_and_counted() -> None:
    ex = DAY0  # no session before it
    out = ca.adjusted_prices(
        _prices(), _actions(_action("dividend", ex, amount=5.0)), DAY0 + timedelta(days=5)
    )
    assert set(out["tr_factor"].to_list()) == {1.0}
    assert (
        ca.skipped_dividends(
            _prices(), _actions(_action("dividend", ex, amount=5.0)), DAY0 + timedelta(days=5)
        )
        == 1
    )


def test_a_rename_is_one_series_through_the_security_master() -> None:
    history = pl.DataFrame(
        {
            "security_id": ["S1", "S1"],
            "symbol": ["OLD", "NEW"],
            "valid_from": [date(2019, 1, 1), DAY0 + timedelta(days=10)],
            "valid_to": [DAY0 + timedelta(days=9), None],
            "as_of": [date(2019, 1, 1), DAY0 + timedelta(days=10)],
        }
    )
    old = _prices("OLD", 10)
    new = _prices("NEW", 10).with_columns(pl.col("date") + pl.duration(days=10))
    ex = DAY0 + timedelta(days=15)
    both = pl.concat([old, new])
    out = ca.adjusted_prices(
        both,
        _actions(_action("bonus", ex, factor=0.5, symbol="NEW")),
        DAY0 + timedelta(days=19),
        history,
    )
    assert out.filter(pl.col("symbol") == "OLD")["adj_factor"].to_list() == pytest.approx(
        [0.5] * 10
    )


factors = st.floats(min_value=0.05, max_value=0.99)


@given(f1=factors, f2=factors)
@settings(max_examples=50, deadline=None)
def test_two_actions_compose_by_multiplication(f1: float, f2: float) -> None:
    e1, e2 = DAY0 + timedelta(days=5), DAY0 + timedelta(days=12)
    both = ca.adjusted_prices(
        _prices(),
        _actions(_action("split", e1, factor=f1), _action("bonus", e2, factor=f2)),
        DAY0 + timedelta(days=19),
    )["adj_factor"].to_list()
    assert both[0] == pytest.approx(f1 * f2)
    assert both[8] == pytest.approx(f2)
    assert both[15] == 1.0


@given(f1=factors, f2=factors)
@settings(max_examples=50, deadline=None)
def test_order_of_the_actions_in_the_table_does_not_matter(f1: float, f2: float) -> None:
    e1, e2 = DAY0 + timedelta(days=5), DAY0 + timedelta(days=12)
    a = _action("split", e1, factor=f1)
    b = _action("bonus", e2, factor=f2)
    asof = DAY0 + timedelta(days=19)
    x = ca.adjusted_prices(_prices(), _actions(a, b), asof)["adj_factor"].to_list()
    y = ca.adjusted_prices(_prices(), _actions(b, a), asof)["adj_factor"].to_list()
    assert x == pytest.approx(y)


@given(offset=st.integers(min_value=-6, max_value=6), f=factors)
@settings(max_examples=50, deadline=None)
def test_the_ex_date_boundary(offset: int, f: float) -> None:
    ex = DAY0 + timedelta(days=10)
    asof = ex + timedelta(days=offset)
    out = ca.adjusted_prices(_prices(), _actions(_action("split", ex, factor=f)), asof)
    last = out["adj_factor"][-1]
    if asof >= ex:
        assert out["adj_factor"][
            out["date"].to_list().index(ex - timedelta(days=1))
        ] == pytest.approx(f)
        assert last == 1.0
    else:
        assert set(out["adj_factor"].to_list()) == {1.0}  # not yet ex: nothing is adjusted


@given(f=factors, n=st.integers(min_value=1, max_value=4))
@settings(max_examples=30, deadline=None)
def test_factors_stay_positive_and_at_most_one_for_splits_and_bonuses(f: float, n: int) -> None:
    acts = _actions(
        *[_action("split", DAY0 + timedelta(days=3 * i + 2), factor=f) for i in range(n)]
    )
    out = ca.adjusted_prices(_prices(), acts, DAY0 + timedelta(days=19))["adj_factor"]
    assert all(0 < v <= 1 for v in out.to_list())
    assert out[0] == pytest.approx(f**n) or math.isclose(out[0], f**n, rel_tol=1e-9)


# --------------------------------------------------------------- leakage


@pytest.mark.leakage
def test_an_action_with_a_later_ex_date_does_not_change_the_series_at_asof() -> None:
    asof = DAY0 + timedelta(days=10)
    base = ca.adjusted_prices(_prices(), _actions(), asof)
    later = ca.adjusted_prices(
        _prices(), _actions(_action("split", asof + timedelta(days=1), factor=0.1)), asof
    )
    assert later.equals(base)


@pytest.mark.leakage
def test_an_action_with_a_later_as_of_does_not_change_the_series_at_asof() -> None:
    asof = DAY0 + timedelta(days=10)
    base = ca.adjusted_prices(_prices(), _actions(), asof)
    action = _action("split", DAY0 + timedelta(days=5), factor=0.1, as_of=asof + timedelta(days=1))
    assert ca.adjusted_prices(_prices(), _actions(action), asof).equals(base)


@pytest.mark.leakage
def test_a_later_dividend_does_not_change_the_total_return_series_at_asof() -> None:
    asof = DAY0 + timedelta(days=10)
    base = ca.adjusted_prices(_prices(), _actions(), asof)
    later = ca.adjusted_prices(
        _prices(), _actions(_action("dividend", asof + timedelta(days=2), amount=9.0)), asof
    )
    assert later.equals(base)


@pytest.mark.leakage
def test_prices_after_asof_cannot_move_the_adjustment_at_asof() -> None:
    asof = DAY0 + timedelta(days=10)
    acts = _actions(_action("dividend", DAY0 + timedelta(days=5), amount=5.0))
    short = ca.adjusted_prices(_prices(), acts, asof)
    wild = _prices().with_columns(
        pl.when(pl.col("date") > asof)
        .then(pl.col("close") * 7)
        .otherwise(pl.col("close"))
        .alias("close")
    )
    assert ca.adjusted_prices(wild, acts, asof).equals(short)


@pytest.mark.leakage
def test_the_series_at_asof_is_the_same_whenever_a_later_action_is_added() -> None:
    asof = DAY0 + timedelta(days=12)
    known = _actions(_action("split", DAY0 + timedelta(days=4), factor=0.5))
    plus_future = _actions(
        _action("split", DAY0 + timedelta(days=4), factor=0.5),
        _action("bonus", DAY0 + timedelta(days=13), factor=0.5),
        _action("bonus", DAY0 + timedelta(days=6), factor=0.5, as_of=DAY0 + timedelta(days=14)),
    )
    assert ca.adjusted_prices(_prices(), plus_future, asof).equals(
        ca.adjusted_prices(_prices(), known, asof)
    )


def test_spl_in_a_dividend_is_a_special_dividend_not_a_split() -> None:
    parsed = ca.parse_purpose("Div Fin-30% + Spl-50%", 10.0)
    assert [a.kind for a in parsed.actions] != ["split"]
    assert all(a.kind != "split" for a in parsed.actions)


# ------------------------------------------- review round: face value, fv splits, guards


def _raw_fv(rows: list[tuple[str, str, date, float]]) -> pl.DataFrame:
    """(symbol, purpose, ex_date, face value in the CSV: today's) as read_nse_files returns."""
    return pl.DataFrame(
        {
            "symbol": [r[0] for r in rows],
            "company": ["Co"] * len(rows),
            "series": ["EQ"] * len(rows),
            "purpose": [r[1] for r in rows],
            "face_value": [r[3] for r in rows],
            "ex_date": [r[2] for r in rows],
            "source": ["a.csv"] * len(rows),
        }
    )


def _dividends(built: ca.Built) -> dict[date, tuple[str, float | None, str]]:
    frame = built.frame.filter(pl.col("kind") == "dividend")
    return {
        r["ex_date"]: (r["status"], r["amount"], r["reason"]) for r in frame.iter_rows(named=True)
    }


HDFC_ROWS = [
    ("HDFCBANK", "Agm/ Dividend-45%        Purpose Revised", date(2005, 5, 26), 1.0),
    ("HDFCBANK", "Face Value Split From Rs.10/- To Rs.2/-", date(2011, 7, 14), 1.0),
    ("HDFCBANK", "Annual General Meeting And Dividend - 45%", date(2012, 6, 28), 1.0),
    ("HDFCBANK", "Face Value Split (Sub-Division) - From Rs 2 To Rs 1", date(2019, 9, 19), 1.0),
    ("HDFCBANK", "Dividend - 45%", date(2021, 6, 29), 1.0),
]


def test_a_percent_dividend_uses_the_face_value_on_its_ex_date_not_todays() -> None:
    got = _dividends(ca.build_actions(_raw_fv(HDFC_ROWS)))
    assert got[date(2005, 5, 26)][:2] == ("applied", pytest.approx(4.5))  # Rs 10 face value
    assert got[date(2012, 6, 28)][:2] == ("applied", pytest.approx(0.9))  # Rs 2 face value
    assert got[date(2021, 6, 29)][:2] == ("applied", pytest.approx(0.45))  # today's Re 1


def test_a_later_consolidation_works_the_other_way() -> None:
    raw = _raw_fv(
        [
            ("ABC", "Dividend - 10%", date(2010, 1, 5), 10.0),
            ("ABC", "Face Value Consolidation From Rs 1 To Rs 10", date(2015, 1, 5), 10.0),
        ]
    )
    assert _dividends(ca.build_actions(raw))[date(2010, 1, 5)][:2] == (
        "applied",
        pytest.approx(0.1),
    )


def test_a_bonus_does_not_change_the_face_value() -> None:
    raw = _raw_fv(
        [
            ("ABC", "Dividend - 50%", date(2010, 1, 5), 10.0),
            ("ABC", "Bonus 1:1", date(2015, 1, 5), 10.0),
        ]
    )
    assert _dividends(ca.build_actions(raw))[date(2010, 1, 5)][:2] == (
        "applied",
        pytest.approx(5.0),
    )


def test_a_rupee_dividend_is_not_rescaled_by_a_later_split() -> None:
    raw = _raw_fv(
        [
            ("ABC", "Dividend - Rs 5 Per Share", date(2010, 1, 5), 1.0),
            ("ABC", "Face Value Split From Rs.10/- To Rs.1/-", date(2015, 1, 5), 1.0),
        ]
    )
    assert _dividends(ca.build_actions(raw))[date(2010, 1, 5)][:2] == (
        "applied",
        pytest.approx(5.0),
    )


def test_a_percent_dividend_follows_a_rename_to_the_later_split() -> None:
    history = pl.DataFrame(
        {
            "security_id": ["S1", "S1"],
            "symbol": ["OLD", "NEW"],
            "valid_from": [date(2005, 1, 1), date(2012, 1, 1)],
            "valid_to": [date(2011, 12, 31), None],
            "as_of": [date(2005, 1, 1), date(2012, 1, 1)],
        }
    )
    raw = _raw_fv(
        [
            ("OLD", "Dividend - 50%", date(2010, 1, 5), 1.0),
            ("NEW", "Face Value Split From Rs.10/- To Rs.1/-", date(2015, 1, 5), 1.0),
        ]
    )
    plain = _dividends(ca.build_actions(raw))[date(2010, 1, 5)][1]
    renamed = _dividends(ca.build_actions(raw, history))[date(2010, 1, 5)][1]
    assert plain == pytest.approx(0.5)  # no master: the symbols are strangers
    assert renamed == pytest.approx(5.0)


def test_a_percent_dividend_in_the_same_row_as_a_split_is_rejected_and_counted() -> None:
    raw = _raw_fv(
        [("ERAINFRA", "Agm/Div-20%/Fv Rs10tors2 Purpose Revised", date(2008, 9, 17), 2.0)]
    )
    built = ca.build_actions(raw)
    status, amount, reason = _dividends(built)[date(2008, 9, 17)]
    assert status == "rejected"
    assert amount is None
    assert "split" in reason
    assert built.report["dividend_rejected_face_value"] == 1
    assert built.frame.filter(pl.col("kind") == "split")["status"].to_list() == ["applied"]


def test_a_percent_dividend_before_a_split_with_no_ratio_is_rejected() -> None:
    raw = _raw_fv(
        [
            ("NIRMA", "Agm/Dividend-75%", date(2006, 9, 13), 5.0),
            ("NIRMA", "Sch-Fv Spl-Int Div-80%", date(2007, 3, 14), 5.0),
        ]
    )
    built = ca.build_actions(raw)
    assert _dividends(built)[date(2006, 9, 13)][0] == "rejected"
    assert built.report["dividend_rejected_face_value"] >= 1


@pytest.mark.parametrize(
    ("purpose", "factor"),
    [
        ("Agm/Div-Rs.2/Fv Rs10tors5", 0.5),
        ("Fv Rs10tors2", 0.2),
        ("Fv Rs 10 To Rs 5", 0.5),
    ],
)
def test_a_face_value_from_to_is_a_split_without_the_word_split(
    purpose: str, factor: float
) -> None:
    parsed = ca.parse_purpose(purpose, face_value=None)
    splits = [a for a in parsed.actions if a.kind == "split"]
    assert [(s.status, s.factor) for s in splits] == [("applied", pytest.approx(factor))]


def test_a_face_value_split_with_no_ratio_is_a_rejected_split_not_silence() -> None:
    parsed = ca.parse_purpose("Sch-Fv Spl-Int Div-80%   Purpose Revised", face_value=5.0)
    splits = [a for a in parsed.actions if a.kind == "split"]
    assert [s.status for s in splits] == ["rejected"]
    assert "no from/to" in splits[0].reason


def test_a_bare_fv_with_no_ratio_is_not_a_split() -> None:
    parsed = ca.parse_purpose("Dividend Rs 5 Per Share / Fv Rs 10", face_value=None)
    assert [a.kind for a in parsed.actions] == ["dividend"]


def test_a_face_value_split_adjusts_the_prices_before_it() -> None:
    raw = _raw_fv([("ABC", "Agm/Div-Rs.2/Fv Rs10tors5", DAY0 + timedelta(days=10), 5.0)])
    actions = ca.build_actions(raw).frame
    out = ca.adjusted_prices(_prices(), actions, DAY0 + timedelta(days=19))
    assert out["adj_factor"][0] == pytest.approx(0.5)
    assert out["adj_factor"][19] == 1.0


# Each guard (`_usable` status, `FACTOR_KINDS`) must keep an inferred row out on its own.


@pytest.mark.leakage
def test_an_inferred_split_row_is_not_applied_by_the_status_guard_alone() -> None:
    ex = DAY0 + timedelta(days=10)
    actions = _actions(_action("split", ex, factor=0.5, status="inferred"))
    assert set(_adj_close(_prices(), actions, DAY0 + timedelta(days=19))) == {100.0}


@pytest.mark.leakage
def test_an_inferred_split_or_bonus_row_is_not_applied_by_the_kind_guard_alone() -> None:
    ex = DAY0 + timedelta(days=10)
    actions = _actions(_action("split_or_bonus", ex, factor=0.5, status="applied"))
    assert set(_adj_close(_prices(), actions, DAY0 + timedelta(days=19))) == {100.0}


@pytest.mark.leakage
def test_an_inferred_dividend_row_is_not_applied() -> None:
    ex = DAY0 + timedelta(days=10)
    actions = _actions(_action("dividend", ex, amount=5.0, status="inferred"))
    out = ca.adjusted_prices(_prices(), actions, DAY0 + timedelta(days=19))
    assert set(out["tr_factor"].to_list()) == {1.0}


@pytest.mark.leakage
def test_an_action_announced_earlier_does_not_apply_before_its_ex_date() -> None:
    ex = DAY0 + timedelta(days=10)
    early = _action("split", ex, factor=0.5, as_of=DAY0 + timedelta(days=2))
    asof = DAY0 + timedelta(days=6)  # after as_of, before the ex-date
    base = ca.adjusted_prices(_prices(), _actions(), asof)
    assert ca.adjusted_prices(_prices(), _actions(early), asof).equals(base)
    late = DAY0 + timedelta(days=12)  # once the ex-date has passed it does apply
    assert _adj_close(_prices(), _actions(early), late)[0] == pytest.approx(50.0)


@pytest.mark.leakage
def test_the_reader_research_callers_use_never_returns_holdout_rows(tmp_path: Path) -> None:
    start = holdout_start()
    before, on, after = start - timedelta(days=1), start, start + timedelta(days=30)
    table = _actions(
        _action("bonus", before, factor=0.5),
        _action("bonus", on, factor=0.5),
        _action("dividend", after, amount=3.0),
    )
    ca.write_actions(table, tmp_path)
    assert ca.read_actions(tmp_path)["ex_date"].to_list() == [before]
    assert (
        pl.read_parquet(tmp_path / "reference" / ca.TABLE_NAME).height == 3
    )  # the build keeps all


# ------------------------------------- rename: actions filed under the later symbol (verifier #1)


def _rename_history() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "security_id": ["S1", "S1"],
            "symbol": ["OLD", "NEW"],
            "valid_from": [DAY0, DAY0 + timedelta(days=10)],
            "valid_to": [DAY0 + timedelta(days=9), None],
            "as_of": [DAY0, DAY0 + timedelta(days=10)],
        }
    )


def test_an_action_filed_under_the_new_symbol_before_the_rename_adjusts_the_old_prices() -> None:
    old = _prices("OLD", 10)
    new = _prices("NEW", 10, close=50.0).with_columns(pl.col("date") + pl.duration(days=10))
    ex = DAY0 + timedelta(days=5)  # before the rename: the NSE file says NEW
    out = ca.adjusted_prices(
        pl.concat([old, new]),
        _actions(_action("bonus", ex, factor=0.5, symbol="NEW")),
        DAY0 + timedelta(days=19),
        _rename_history(),
    ).sort("date")
    before = out.filter(pl.col("date") < ex)["adj_factor"].to_list()
    assert before == pytest.approx([0.5] * 5)
    assert out.filter(pl.col("date") >= ex)["adj_factor"].to_list() == pytest.approx([1.0] * 15)


def test_a_rename_after_asof_still_says_which_company_an_action_belongs_to() -> None:
    old = _prices("OLD", 10)
    ex = DAY0 + timedelta(days=5)
    out = ca.adjusted_prices(
        old,
        _actions(_action("bonus", ex, factor=0.5, symbol="NEW")),
        DAY0 + timedelta(days=9),  # the rename (as_of day 10) lies after asof
        _rename_history(),
    )
    # actions are keyed by the company that owns the filed symbol (a fixed fact, no price);
    # the prices' own key stays point in time
    assert out["adj_factor"].to_list() == pytest.approx([0.5] * 5 + [1.0] * 5)


def test_a_dividend_filed_under_the_new_symbol_before_the_rename_reaches_the_old_prices() -> None:
    old = _prices("OLD", 10)
    ex = DAY0 + timedelta(days=5)
    out = ca.adjusted_prices(
        old,
        _actions(_action("dividend", ex, amount=10.0, symbol="NEW")),
        DAY0 + timedelta(days=19),
        _rename_history(),
    ).sort("date")
    assert out["tr_factor"].to_list()[:5] == pytest.approx([0.9] * 5)
    assert out["tr_factor"].to_list()[5:] == pytest.approx([1.0] * 5)


def test_a_percent_dividend_before_the_rename_gets_the_later_split_filed_under_the_new_symbol() -> (
    None
):
    raw = _raw_fv(
        [
            ("NEW", "Dividend - 50%", date(2006, 1, 5), 1.0),  # before the first NEW spell
            ("NEW", "Face Value Split From Rs.10/- To Rs.1/-", date(2015, 1, 5), 1.0),
        ]
    )
    history = _rename_history().with_columns(
        pl.Series("valid_from", [date(2005, 1, 1), date(2012, 1, 1)]),
        pl.Series("valid_to", [date(2011, 12, 31), None], dtype=pl.Date),
        pl.Series("as_of", [date(2005, 1, 1), date(2012, 1, 1)]),
    )
    assert _dividends(ca.build_actions(raw, history))[date(2006, 1, 5)][1] == pytest.approx(5.0)


def test_a_symbol_reused_by_another_company_stays_separate() -> None:
    history = pl.DataFrame(
        {
            "security_id": ["A", "B"],
            "symbol": ["X", "X"],
            "valid_from": [DAY0, DAY0 + timedelta(days=10)],
            "valid_to": [DAY0 + timedelta(days=9), None],
            "as_of": [DAY0, DAY0 + timedelta(days=10)],
        }
    )
    a = _prices("X", 10)
    b = _prices("X", 10).with_columns(pl.col("date") + pl.duration(days=10))
    ex = DAY0 + timedelta(days=15)  # in B's spell
    out = ca.adjusted_prices(
        pl.concat([a, b]),
        _actions(_action("bonus", ex, factor=0.5, symbol="X")),
        DAY0 + timedelta(days=19),
        history,
    ).sort("date")
    assert out["adj_factor"].to_list()[:10] == pytest.approx([1.0] * 10)  # A untouched
    assert out["adj_factor"].to_list()[10:15] == pytest.approx([0.5] * 5)  # B before the ex-date


# ------------------------------------------------ split text, rejected not dropped (verifier #2)


@pytest.mark.parametrize(
    ("purpose", "factor"),
    [
        ("Agm/Div-20%/Spl Rs10-Rs2", 0.2),
        ("Bonus-1:1 Spl-Rs 5/ To 2/", 0.4),
    ],
)
def test_split_wordings_without_to_or_with_a_slash(purpose: str, factor: float) -> None:
    parsed = ca.parse_purpose(purpose, 2.0)
    split = [a for a in parsed.actions if a.kind == "split"]
    assert len(split) == 1 and split[0].status == "applied"
    assert split[0].factor == pytest.approx(factor)


def test_a_split_with_two_face_values_and_no_ratio_is_rejected_not_dropped() -> None:
    parsed = ca.parse_purpose("Spl Rs 10 Rs 2 Per Share", None)
    split = [a for a in parsed.actions if a.kind == "split"]
    assert [a.status for a in split] == ["rejected"]
    assert split[0].reason


def test_a_special_dividend_with_one_rupee_figure_is_not_a_split_candidate() -> None:
    parsed = ca.parse_purpose("Div-Fin Rs.2.5+Spl Re.0.5", None)
    assert [a.kind for a in parsed.actions] == ["dividend"]


def test_the_dividend_beside_an_ambiguous_split_is_rejected() -> None:
    raw = _raw_fv([("CAST", "Agm/Div-20%/Spl Rs10-Rs2", date(2005, 9, 8), 2.0)])
    built = ca.build_actions(raw)
    assert _dividends(built)[date(2005, 9, 8)][0] == "rejected"
    assert built.frame.filter(pl.col("kind") == "split")["status"].to_list() == ["applied"]


# ----------------------------------------------- dividend on a bonus ex-date (verifier #3)


def test_a_dividend_on_a_bonus_ex_date_is_applied_and_counted() -> None:
    raw = _raw_fv(
        [
            ("TCS", "Intdiv-Rs 3persh/Bonus1:1", date(2006, 7, 28), 1.0),
            ("TCS", "Dividend - Rs 5 Per Share", date(2007, 7, 28), 1.0),
        ]
    )
    built = ca.build_actions(raw)
    assert built.report["dividend_on_bonus_exdate"] == 1
    assert _dividends(built)[date(2006, 7, 28)][0] == "applied"


# ------------------------------------------------ additive dividend parts (verifier #4)


@pytest.mark.parametrize(
    ("purpose", "amount"),
    [
        ("Agm/Div-Rs.15 + Spl-Rs.20", 35.0),
        ("Div Int-Rs1.20+Spl-Rs1.30", 2.5),
        ("Div-Fin Rs.2.5+Spl Re.0.5", 3.0),
        ("Agm/Div-Fin 1.40+Spl 0.40", 1.8),
        ("Div-(Fin-Rs4.5+Spl-Rs1.5)", 6.0),
        ("Div Fin-15% + Spl-15%", 3.0),  # face value 10
        ("Agm/Div-150% +Spl Div-50%", 20.0),
    ],
)
def test_additive_dividend_parts_are_summed(purpose: str, amount: float) -> None:
    parsed = ca.parse_purpose(purpose, 10.0)
    assert [a.kind for a in parsed.actions] == ["dividend"]
    assert parsed.actions[0].amount == pytest.approx(amount)
    assert not parsed.dividend_partial


def test_a_part_that_cannot_be_read_is_counted_as_partial() -> None:
    parsed = ca.parse_purpose("Div Fin-Rs 5 + Spl Div as announced", 10.0)
    assert parsed.dividend_partial
    mixed = ca.parse_purpose("Div Fin-Rs 5 + Spl-50%", 10.0)
    assert mixed.dividend_partial


def test_the_build_reports_partial_dividends() -> None:
    raw = _raw_fv([("ABC", "Div Fin-Rs 5 + Spl-50%", date(2010, 1, 5), 10.0)])
    assert ca.build_actions(raw).report["dividend_partial"] == 1


# ------------------------------- additive parts, wider wording, never silent (verifier #3, #2)


@pytest.mark.parametrize(
    ("purpose", "face_value", "amount"),
    [
        ("Agm/Fin Div-15%+Ad Div-5%Bc Dates Revised", 10.0, 2.0),
        ("Agm/Div-(Fin-100%+Sp-30%)", 10.0, 13.0),
        ("Agm/Div-(Fin-25%+Sp-5%)", 10.0, 3.0),
        ("Interim Dividend - Re 1/- Per Share + Additional Dividend - Re 1/- Per Share", 5.0, 2.0),
        ("Agm/Div-Rs10+Gld Jub-Rs10", 1.0, 20.0),
        (
            "Dividend - Rs 5/- Per Share + One Time Silver Jubilee Dividend - Re 1/- Per Share",
            10,
            6,
        ),
        (
            "Second Interim Dividend - Rs 12/- Per Share + First Interim Dividend - Rs 10/- Share",
            10,
            22,
        ),
    ],
)
def test_additive_parts_with_the_wider_wording_are_all_summed(
    purpose: str, face_value: float, amount: float
) -> None:
    parsed = ca.parse_purpose(purpose, face_value)
    assert [a.kind for a in parsed.actions] == ["dividend"]
    assert parsed.actions[0].amount == pytest.approx(amount)
    assert not parsed.dividend_partial


@pytest.mark.parametrize(
    "purpose",
    [
        "Dividend - Rs 5/- Per Share + Mystery Payout Rs 3/- Per Share",
        "Agm/Div-Rs10+Zzz Rs 4",
    ],
)
def test_a_plus_row_with_a_money_part_that_was_not_summed_is_partial_never_silent(
    purpose: str,
) -> None:
    assert ca.parse_purpose(purpose, 10.0).dividend_partial


@pytest.mark.parametrize(
    "purpose",
    [
        "Dividend Re1/- Per Share + Rights Issue 5:6",
        "Interim Div - Rs 6/- Per Share + Face Value Split (Sub-Division) - From Rs 10/- To Re 1/-",
        "Dividend Rs 5 + Bonus 1:1",
    ],
)
def test_a_plus_row_whose_other_part_is_not_a_dividend_is_not_partial(purpose: str) -> None:
    assert not ca.parse_purpose(purpose, 10.0).dividend_partial


# ----------------------- a face value filed under an old symbol is the one then (verifier #1)


def _renamed_history() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "security_id": ["S1", "S1"],
            "symbol": ["OLD", "NEW"],
            "valid_from": [date(2005, 1, 1), date(2014, 1, 1)],
            "valid_to": [date(2013, 12, 31), None],
            "as_of": [date(2005, 1, 1), date(2014, 1, 1)],
        }
    )


def test_a_percent_dividend_filed_under_an_old_symbol_with_another_face_value_is_rejected() -> None:
    raw = _raw_fv(
        [
            ("OLD", "Interim Dividend @ 12% On Equity Shares.", date(2013, 2, 6), 10.0),
            ("NEW", "Face Value Split (Sub-Division) - From Rs 10 To Re 1", date(2015, 8, 17), 1.0),
            ("NEW", "Annual General Meeting", date(2016, 9, 22), 1.0),
        ]
    )
    built = ca.build_actions(raw, _renamed_history())
    status, amount, reason = _dividends(built)[date(2013, 2, 6)]
    assert (status, amount) == ("rejected", None)
    assert "face value" in reason
    assert built.report["dividend_rejected_face_value"] == 1


def test_a_rupee_dividend_filed_under_an_old_symbol_stays_applied() -> None:
    raw = _raw_fv(
        [
            ("OLD", "Dividend - Rs 3 Per Share", date(2013, 2, 6), 10.0),
            ("NEW", "Face Value Split (Sub-Division) - From Rs 10 To Re 1", date(2015, 8, 17), 1.0),
        ]
    )
    built = ca.build_actions(raw, _renamed_history())
    assert _dividends(built)[date(2013, 2, 6)][:2] == ("applied", pytest.approx(3.0))
    assert built.report["dividend_rejected_face_value"] == 0


def test_with_nothing_under_the_latest_symbol_the_newest_row_of_the_security_is_the_reference() -> (
    None
):
    raw = _raw_fv(
        [
            ("OLD", "Dividend - 50%", date(2012, 2, 6), 10.0),
            ("OLD", "Dividend - 50%", date(2013, 2, 6), 5.0),
            ("OLD", "Annual General Meeting", date(2013, 9, 6), 5.0),
        ]
    )
    built = ca.build_actions(raw, _renamed_history())
    assert _dividends(built)[date(2012, 2, 6)][0] == "rejected"
    assert _dividends(built)[date(2013, 2, 6)][:2] == ("applied", pytest.approx(2.5))


def test_a_percent_dividend_under_an_old_symbol_with_the_same_face_value_is_still_rebased() -> None:
    raw = _raw_fv(
        [
            ("OLD", "Dividend - 50%", date(2013, 2, 6), 1.0),
            ("NEW", "Face Value Split (Sub-Division) - From Rs 10 To Re 1", date(2015, 8, 17), 1.0),
        ]
    )
    built = ca.build_actions(raw, _renamed_history())
    assert _dividends(built)[date(2013, 2, 6)][:2] == ("applied", pytest.approx(5.0))


def test_a_percent_dividend_on_the_latest_symbol_with_another_face_value_is_rejected() -> None:
    raw = _raw_fv(
        [
            ("NEW", "Dividend - 50%", date(2014, 6, 6), 2.0),
            ("NEW", "Annual General Meeting/Dividend - 10%", date(2016, 6, 6), 1.0),
        ]
    )
    built = ca.build_actions(raw, _renamed_history())
    assert _dividends(built)[date(2014, 6, 6)][0] == "rejected"
    assert _dividends(built)[date(2016, 6, 6)][0] == "applied"


# ------------------------------ symbol reuse: each guard alone must matter (verifier #4)


def _reuse_history(overlap: bool = False) -> pl.DataFrame:
    a_to = DAY0 + timedelta(days=14 if overlap else 9)
    return pl.DataFrame(
        {
            "security_id": ["A", "B"],
            "symbol": ["X", "X"],
            "valid_from": [DAY0, DAY0 + timedelta(days=10)],
            "valid_to": [a_to, None],
            "as_of": [DAY0, DAY0 + timedelta(days=10)],
        }
    )


def _key_on(day: int, overlap: bool = False) -> str:
    frame = pl.DataFrame({"symbol": ["X"], "ex_date": [DAY0 + timedelta(days=day)]})
    spells = ca._spells(_reuse_history(overlap), date(9999, 12, 31))
    return str(ca._keyed(frame, "ex_date", spells)["_key"][0])


def test_a_reused_symbol_is_keyed_by_the_spell_that_holds_it_on_the_day() -> None:
    assert _key_on(15) == "B"
    assert _key_on(3) == "A"


def test_an_action_outside_every_spell_of_a_reused_symbol_stays_on_the_plain_symbol() -> None:
    # day 12 falls in the gap between A's spell (to day 9) and B's (from day 15)
    history = _reuse_history().with_columns(
        pl.Series("valid_from", [DAY0, DAY0 + timedelta(days=15)])
    )
    frame = pl.DataFrame({"symbol": ["X"], "ex_date": [DAY0 + timedelta(days=12)]})
    spells = ca._spells(history, date(9999, 12, 31))
    assert ca._keyed(frame, "ex_date", spells)["_key"][0] == "X"


def test_an_action_in_the_gap_of_a_reused_symbol_adjusts_neither_company() -> None:
    history = _reuse_history().with_columns(
        pl.Series("valid_from", [DAY0, DAY0 + timedelta(days=15)])
    )
    a = _prices("X", 10)
    b = _prices("X", 10).with_columns(pl.col("date") + pl.duration(days=15))
    out = ca.adjusted_prices(
        pl.concat([a, b]),
        _actions(_action("bonus", DAY0 + timedelta(days=12), factor=0.5, symbol="X")),
        DAY0 + timedelta(days=30),
        history,
    )
    assert out["adj_factor"].to_list() == pytest.approx([1.0] * 20)


def test_two_spells_claiming_the_symbol_on_the_same_day_leave_it_on_the_plain_symbol() -> None:
    assert _key_on(12, overlap=True) == "X"  # A (to day 14) and B (from day 10) both claim it


# ---- listed demergers break the series (nothing is adjusted) ---------------------------------

DEM_DAYS = [date(2020, 1, 6), date(2020, 1, 7), date(2020, 1, 9), date(2020, 1, 10)]


def _dem_raw(purpose: str, ex: date = date(2020, 1, 8), symbol: str = "AAA") -> pl.DataFrame:
    return pl.DataFrame(
        {
            "symbol": [symbol],
            "company": [""],
            "series": ["EQ"],
            "purpose": [purpose],
            "face_value": [10.0],
            "ex_date": [ex],
            "source": ["CF-CA-equities.csv"],
        }
    )


def _dem_prices(symbol: str = "AAA") -> pl.DataFrame:
    return pl.DataFrame(
        {
            "date": DEM_DAYS,
            "symbol": [symbol] * 4,
            "series": ["EQ"] * 4,
            "close": [100.0, 101.0, 70.0, 71.0],
            "volume": [10] * 4,
        }
    )


@pytest.mark.parametrize(
    "purpose", ["Demerger", " Scheme Of Demerger", "De-Merger", "Rights 1:1 / Demerger"]
)
def test_a_listed_demerger_is_stored_as_listed_never_applied(purpose: str) -> None:
    rows = ca.build_actions(_dem_raw(purpose)).frame.filter(pl.col("kind") == ca.DEMERGER)
    assert rows.select("status", "factor", "as_of").rows() == [(ca.LISTED, None, date(2020, 1, 8))]


def test_a_scheme_that_does_not_say_demerger_is_not_listed_as_one() -> None:
    assert ca.build_actions(_dem_raw("Scheme Of Arrangement")).frame.is_empty()


@pytest.mark.leakage
def test_the_first_trade_from_a_listed_demerger_is_marked_and_no_price_changes() -> None:
    table = ca.build_actions(_dem_raw("Demerger")).frame  # ex-date a day without trading
    out = ca.adjusted_prices(_dem_prices(), table, DEM_DAYS[-1])
    assert out["price_break"].to_list() == [False, False, True, False]
    assert out["adj_close"].to_list() == out["close"].to_list()
    early = ca.adjusted_prices(_dem_prices(), table, DEM_DAYS[1])  # not ex yet
    assert "price_break" not in early.columns


def test_a_demerger_filed_under_a_later_symbol_marks_the_old_one() -> None:
    history = pl.DataFrame(
        {
            "security_id": ["S1", "S1"],
            "symbol": ["AAA", "NEW"],
            "valid_from": [date(2005, 1, 3), date(2022, 1, 3)],
            "valid_to": [date(2022, 1, 2), None],
            "as_of": [date(2005, 1, 3), date(2022, 1, 3)],
        }
    )
    table = ca.build_actions(_dem_raw("Demerger", symbol="NEW")).frame
    out = ca.adjusted_prices(_dem_prices(), table, DEM_DAYS[-1], history)
    assert out["price_break"].to_list() == [False, False, True, False]


def test_demerger_rows_of_bond_series_are_not_listed_against_the_share() -> None:
    """IDFC 2015: the bonds (H1..HE) are filed ex 29 September, the share ex 1 October."""
    filed = _dem_raw(" Demerger", date(2015, 9, 29), "IDFC")
    bonds = [filed.with_columns(pl.lit(name).alias("series")) for name in ("HA", "HE", "H1", "H9")]
    share = _dem_raw(" Demerger", date(2015, 10, 1), "IDFC")
    built = ca.build_actions(pl.concat([*bonds, share]))
    rows = built.frame.filter(pl.col("kind") == ca.DEMERGER)
    assert rows.select("ex_date", "series").rows() == [(date(2015, 10, 1), "EQ")]


@pytest.mark.parametrize("series", ["BE", "BZ"])
def test_a_demerger_of_a_share_in_trade_for_trade_is_listed(series: str) -> None:
    raw = _dem_raw("Demerger").with_columns(pl.lit(series).alias("series"))
    assert ca.build_actions(raw).frame.filter(pl.col("kind") == ca.DEMERGER).height == 1

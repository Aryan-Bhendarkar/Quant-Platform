"""The security master (P0-11): permanent ids across renames and delistings.

Every price and name below is made up except the ticker names and dates the ticket pins
(TISCO to TATASTEEL, INFOSYSTCH to INFY, HDFC merged on 2023-07-12), which are public facts.
Tests marked `leakage` check that nothing known only later is visible on an earlier day.
"""

import itertools
import os
import zipfile
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from qp.data import security_master as sm

CUTOFF = date(2025, 1, 1)
LISTED = date(2026, 12, 9)

RUN_SCHEMA = {
    "symbol": pl.String,
    "series": pl.String,
    "first_date": pl.Date,
    "last_date": pl.Date,
    "days": pl.Int64,
}
ISIN_SCHEMA = {
    "symbol": pl.String,
    "isin": pl.String,
    "first_date": pl.Date,
    "last_date": pl.Date,
}


def inputs(
    runs: list[tuple[str, date, date]],
    *,
    isins: list[tuple[str, str, date, date]] | None = None,
    listings: list[tuple[str, str, date, str | None]] | None = None,
    delisted: list[tuple[str, str | None, date, str]] | None = None,
    renames: list[tuple[str, str, date, str]] | None = None,
    name_changes: list[tuple[str, str, str, date]] | None = None,
    isin_history: list[tuple[str, str, date, date | None]] | None = None,
    events: pl.DataFrame | None = None,
) -> sm.Inputs:
    return sm.Inputs(
        runs=pl.DataFrame(
            [
                {
                    "symbol": s,
                    "series": "EQ",
                    "first_date": f,
                    "last_date": e,
                    "days": (e - f).days + 1,
                }
                for s, f, e in runs
            ],
            schema=RUN_SCHEMA,
        ),
        price_isins=pl.DataFrame(
            [
                {"symbol": s, "isin": i, "first_date": f, "last_date": e}
                for s, i, f, e in isins or []
            ],
            schema=ISIN_SCHEMA,
        ),
        listings=pl.DataFrame(
            [
                {"symbol": s, "name": n, "series": "EQ", "listed": d, "isin": i}
                for s, n, d, i in listings or []
            ],
            schema=sm._LISTING,
        ),
        delisted=pl.DataFrame(
            [
                {"symbol": s, "isin": i, "name": s, "delisted_on": d, "kind": k}
                for s, i, d, k in delisted or []
            ],
            schema=sm._DELISTED,
        ),
        renames=pl.DataFrame(
            [
                {
                    "old_symbol": o,
                    "new_symbol": n,
                    "effective": d,
                    "name": "",
                    "kind": "symbol change",
                    "source": src,
                }
                for o, n, d, src in renames or []
            ],
            schema=sm._RENAME,
        ),
        name_changes=pl.DataFrame(
            [
                {"symbol": s, "old_name": o, "new_name": n, "effective": d}
                for s, o, n, d in name_changes or []
            ],
            schema=sm._NAME_CHANGE,
        ),
        isin_history=pl.DataFrame(
            [
                {"isin": i, "symbol": s, "from_date": f, "to_date": t}
                for i, s, f, t in isin_history or []
            ],
            schema=sm._ISIN_HISTORY,
        ),
        events=events if events is not None else pl.DataFrame(schema=sm._EVENT),
        cutoff=CUTOFF,
        listing_date=LISTED,
    )


def security(master: sm.Master, symbol: str) -> dict[str, Any]:
    return master.securities.filter(pl.col("security_id") == master.component[symbol]).to_dicts()[0]


# --- the three pinned cases ---


def test_tisco_becomes_tatasteel_under_one_id() -> None:
    master = sm.build(
        inputs(
            [
                ("TISCO", date(2005, 1, 3), date(2005, 10, 14)),
                ("TATASTEEL", date(2005, 10, 17), date(2024, 12, 31)),
            ],
            renames=[("TISCO", "TATASTEEL", date(2005, 10, 17), "nse_symbolchange")],
            listings=[("TATASTEEL", "Tata Steel Limited", date(1995, 1, 1), None)],
        )
    )
    assert master.component["TISCO"] == master.component["TATASTEEL"]
    history = master.symbol_history
    assert sm.resolve(history, "TISCO", date(2005, 10, 14)) == master.component["TATASTEEL"]
    assert sm.resolve(history, "TATASTEEL", date(2005, 10, 17)) == master.component["TISCO"]
    assert sm.resolve(history, "TISCO", date(2005, 10, 17)) is None  # the old ticker is gone
    assert security(master, "TISCO")["status"] == "active"


def test_infosystch_becomes_infy_under_one_id() -> None:
    master = sm.build(
        inputs(
            [
                ("INFOSYSTCH", date(2005, 1, 3), date(2011, 6, 28)),
                ("INFY", date(2011, 6, 29), date(2024, 12, 31)),
            ],
            isins=[
                ("INFOSYSTCH", "INE009A01021", date(2005, 1, 3), date(2011, 6, 28)),
                ("INFY", "INE009A01021", date(2011, 6, 29), date(2024, 12, 31)),
            ],
            renames=[("INFOSYSTCH", "INFY", date(2011, 6, 29), "nse_symbolchange")],
            listings=[("INFY", "Infosys Limited", date(1993, 6, 14), "INE009A01021")],
        )
    )
    assert master.component["INFOSYSTCH"] == master.component["INFY"]
    assert sm.symbols_of(master.symbol_history, master.component["INFY"], date(2008, 1, 1)) == [
        "INFOSYSTCH"
    ]
    assert sm.symbols_of(master.symbol_history, master.component["INFY"], date(2020, 1, 1)) == [
        "INFY"
    ]


def test_hdfc_ltd_ends_2023_07_12_as_merged() -> None:
    master = sm.build(
        inputs(
            [
                ("HDFC", date(2005, 1, 3), date(2023, 7, 12)),
                ("HDFCBANK", date(2005, 1, 3), date(2024, 12, 31)),
            ],
            isins=[("HDFC", "INE001A01036", date(2010, 1, 1), date(2023, 7, 12))],
            listings=[("HDFCBANK", "HDFC Bank Limited", date(1995, 11, 8), "INE040A01034")],
            events=sm.read_events(),  # the packaged events file, as shipped
        )
    )
    hdfc = security(master, "HDFC")
    assert hdfc["status"] == "merged"
    assert hdfc["delisted_on"] == date(2023, 7, 13)
    ends = master.symbol_history.filter(pl.col("symbol") == "HDFC")["valid_to"].to_list()
    assert ends == [date(2023, 7, 12)]
    assert master.component["HDFC"] != master.component["HDFCBANK"]  # a merger is not a rename


@pytest.mark.leakage
@pytest.mark.parametrize(
    ("symbol", "isin", "last", "record_date"),
    [
        ("MAHINDUGIN", "INE850A01010", date(2014, 12, 22), date(2014, 12, 24)),
        ("RANBAXY", "INE015A01028", date(2015, 4, 1), date(2015, 4, 7)),
        ("CMC", "INE314A01017", date(2015, 9, 29), date(2015, 10, 1)),
        ("BLUESTINFO", "INE504B01011", date(2016, 6, 1), date(2016, 6, 3)),
        ("IFGLREFRAC", "INE023B01012", date(2017, 9, 13), date(2017, 9, 15)),
        ("EXCELCROP", "INE223G01017", date(2019, 8, 28), date(2019, 8, 31)),
    ],
)
def test_amalgamations_on_record_end_as_merged_from_the_record_date(
    symbol: str, isin: str, last: date, record_date: date
) -> None:
    master = sm.build(
        inputs(
            [(symbol, date(2005, 1, 3), last)],
            isins=[(symbol, isin, date(2011, 1, 3), last)],
            events=sm.read_events(),  # the packaged events file, as shipped
        )
    )
    row = security(master, symbol)
    assert (row["status"], row["delisted_on"]) == ("merged", record_date)
    # nobody knew it as merged the day before the record date
    before = sm.securities_as_of(master, record_date - timedelta(days=1))
    assert before.filter(pl.col("security_id") == row["security_id"])["status"].to_list() == [
        "active"
    ]


def test_each_amalgamation_row_cites_its_suspension_circular_and_known_successor() -> None:
    rows = {r["symbol"]: r for r in sm.read_events().iter_rows(named=True)}
    circulars = {
        "MAHINDUGIN": "NSE/CML/28355",
        "RANBAXY": "NSE/CML/29253",
        "CMC": "NSE/CML/30802",
        "BLUESTINFO": "NSE/CML/32470",
        "IFGLREFRAC": "NSE/CML/35707",
        "EXCELCROP": "NSE/CML/41958",
    }
    for symbol, circular in circulars.items():
        assert circular in rows[symbol]["source"], symbol
    assert rows["IFGLREFRAC"]["into_symbol"] == "IFGLEXPOR"
    assert "NSE/CML/36283" in rows["IFGLREFRAC"]["source"]


def test_event_ignored_when_the_prices_disagree() -> None:
    """A recorded merger only applies to the ticker whose last print matches the event."""
    master = sm.build(
        inputs([("HDFC", date(2005, 1, 3), date(2019, 3, 1))], events=sm.read_events())
    )
    assert security(master, "HDFC")["status"] == "ended_unexplained"


# --- never fabricate a link ---


def test_unrelated_tickers_stay_separate_and_the_gap_is_counted() -> None:
    master = sm.build(
        inputs(
            [
                ("AAA", date(2005, 1, 3), date(2010, 1, 1)),
                ("BBB", date(2010, 1, 5), date(2024, 12, 31)),
            ]
        )
    )
    assert master.component["AAA"] != master.component["BBB"]
    assert security(master, "AAA")["status"] == "ended_unexplained"
    assert master.stats["ended_unexplained"] == 1


def test_rename_row_rejected_when_old_ticker_keeps_trading() -> None:
    master = sm.build(
        inputs(
            [
                ("OLDX", date(2005, 1, 3), date(2012, 1, 1)),
                ("NEWX", date(2008, 1, 1), date(2012, 1, 1)),
            ],
            renames=[("OLDX", "NEWX", date(2008, 1, 1), "nse_symbolchange")],
        )
    )
    assert master.component["OLDX"] != master.component["NEWX"]
    rejected = master.links.filter(~pl.col("accepted"))
    assert rejected.height == 1
    assert "kept trading" in rejected["reason"][0]
    assert master.unresolved.filter(pl.col("kind") == "rename_rejected").height == 1


def test_rename_row_rejected_when_the_new_ticker_was_already_trading() -> None:
    master = sm.build(
        inputs(
            [
                ("OLDY", date(2005, 1, 3), date(2012, 1, 1)),
                ("NEWY", date(2005, 1, 3), date(2024, 12, 31)),
            ],
            renames=[("OLDY", "NEWY", date(2012, 1, 2), "nse_symbolchange")],
        )
    )
    assert master.component["OLDY"] != master.component["NEWY"]


def test_same_isin_tickers_trading_together_are_not_merged() -> None:
    master = sm.build(
        inputs(
            [
                ("AAA", date(2005, 1, 3), date(2020, 1, 1)),
                ("BBB", date(2005, 1, 3), date(2020, 1, 1)),
            ],
            isins=[
                ("AAA", "INE000000011", date(2011, 1, 1), date(2020, 1, 1)),
                ("BBB", "INE000000011", date(2011, 1, 1), date(2020, 1, 1)),
            ],
        )
    )
    assert master.component["AAA"] != master.component["BBB"]
    assert master.unresolved.filter(pl.col("kind") == "same_isin_trading_together").height == 1


def test_same_isin_one_after_the_other_is_one_company() -> None:
    master = sm.build(
        inputs(
            [
                ("OLD", date(2005, 1, 3), date(2012, 1, 1)),
                ("NEW", date(2012, 1, 2), date(2024, 12, 31)),
            ],
            isin_history=[
                ("INE000000029", "OLD", date(2005, 1, 3), date(2012, 1, 1)),
                ("INE000000029", "NEW", date(2012, 1, 2), None),
            ],
        )
    )
    assert master.component["OLD"] == master.component["NEW"]
    assert security(master, "OLD")["isin"] == "INE000000029"


def test_isin_history_for_a_different_period_is_ignored() -> None:
    """The ticker was reused: the ISIN history of the earlier holder must not attach."""
    master = sm.build(
        inputs(
            [("ZED", date(2015, 1, 1), date(2024, 12, 31))],
            isin_history=[("INE000000037", "ZED", date(2005, 1, 3), date(2008, 1, 1))],
        )
    )
    assert security(master, "ZED")["isin"] is None


def test_delisting_with_a_conflicting_isin_is_not_attached() -> None:
    master = sm.build(
        inputs(
            [("DEL", date(2005, 1, 3), date(2012, 1, 1))],
            isins=[("DEL", "INE000000045", date(2011, 1, 1), date(2012, 1, 1))],
            delisted=[("DEL", "INE000000052", date(2012, 6, 1), "Compulsory Delisting")],
        )
    )
    assert security(master, "DEL")["status"] == "ended_unexplained"
    assert master.unresolved.filter(pl.col("kind") == "delisted_isin_mismatch").height == 1


def test_delisted_security_with_no_prices_is_kept_with_its_date() -> None:
    master = sm.build(
        inputs(
            [("AAA", date(2005, 1, 3), date(2024, 12, 31))],
            delisted=[("GONE", "INE000000060", date(2003, 5, 5), "Voluntary Delisting")],
        )
    )
    gone = master.securities.filter(pl.col("status") == "delisted")
    assert gone.height == 1
    assert gone["delisted_on"][0] == date(2003, 5, 5)
    assert master.stats["delisted_without_prices"] == 1


def test_delisted_ticker_is_marked_with_the_list_date() -> None:
    master = sm.build(
        inputs(
            [("DEL", date(2005, 1, 3), date(2012, 1, 1))],
            delisted=[("DEL", None, date(2012, 3, 1), "Compulsory Delisting")],
        )
    )
    row = security(master, "DEL")
    assert (row["status"], row["delisted_on"]) == ("delisted", date(2012, 3, 1))


def test_ticker_listed_again_long_after_it_stopped_is_flagged_not_linked() -> None:
    master = sm.build(
        inputs(
            [
                ("ARI", date(2005, 1, 3), date(2012, 1, 1)),
                ("KEEP", date(2005, 1, 3), date(2024, 12, 31)),
            ],
            listings=[
                ("ARI", "Ari Ltd", date(2026, 4, 20), None),
                ("KEEP", "Keep Ltd", date(1999, 1, 1), None),
            ],
        )
    )
    assert security(master, "ARI")["status"] == "ended_unexplained"
    assert master.unresolved.filter(pl.col("kind") == "ticker_reused_or_relisted").height == 1


def test_post_cutoff_rename_is_recorded_but_prices_after_cutoff_are_never_read() -> None:
    master = sm.build(
        inputs(
            [("OLDCO", date(2005, 1, 3), date(2024, 12, 31))],
            renames=[("OLDCO", "NEWCO", date(2025, 6, 2), "nse_symbolchange")],
            listings=[("NEWCO", "New Co", date(1999, 1, 1), None)],
        )
    )
    assert master.component["OLDCO"] == master.component["NEWCO"]
    # visible only from the effective date
    assert sm.resolve(master.symbol_history, "NEWCO", date(2024, 12, 31)) is None
    assert sm.resolve(master.symbol_history, "NEWCO", date(2025, 6, 2)) == master.component["OLDCO"]
    assert sm.resolve(master.symbol_history, "OLDCO", date(2025, 6, 1)) == master.component["OLDCO"]
    assert sm.resolve(master.symbol_history, "OLDCO", date(2025, 6, 2)) is None


@pytest.mark.leakage
def test_summarise_prices_never_reads_the_holdout() -> None:
    frame = pl.DataFrame(
        {
            "date": [date(2024, 12, 31), date(2025, 1, 1), date(2026, 1, 5)],
            "symbol": ["AAA"] * 3,
            "series": ["EQ"] * 3,
            "isin": ["INE000000011"] * 3,
        }
    )
    runs, isins = sm.summarise_prices(frame.lazy(), CUTOFF)
    assert runs["last_date"].to_list() == [date(2024, 12, 31)]
    assert isins["last_date"].to_list() == [date(2024, 12, 31)]
    assert sm.trading_gaps(frame.lazy(), CUTOFF)["symbol"].to_list() == ["AAA"]


# --- point in time ---


def _chain_master() -> sm.Master:
    return sm.build(
        inputs(
            [
                ("TISCO", date(2005, 1, 3), date(2005, 10, 14)),
                ("TATASTEEL", date(2005, 10, 17), date(2024, 12, 31)),
                ("HDFC", date(2005, 1, 3), date(2023, 7, 12)),
            ],
            renames=[("TISCO", "TATASTEEL", date(2005, 10, 17), "nse_symbolchange")],
            name_changes=[
                (
                    "TATASTEEL",
                    "Tata Iron and Steel Co. Ltd.",
                    "Tata Steel Limited",
                    date(2005, 10, 17),
                )
            ],
            listings=[("TATASTEEL", "Tata Steel Limited", date(1995, 1, 1), None)],
            events=sm.read_events(),
        )
    )


@pytest.mark.leakage
def test_a_ticker_means_nothing_before_its_first_day() -> None:
    master = _chain_master()
    assert sm.resolve(master.symbol_history, "TATASTEEL", date(2005, 10, 14)) is None
    assert sm.resolve(master.symbol_history, "TATASTEEL", date(2005, 10, 17)) is not None


@pytest.mark.leakage
def test_an_early_day_sees_the_name_of_that_day_not_todays() -> None:
    master = _chain_master()
    early = sm.securities_as_of(master, date(2005, 6, 1))
    row = early.filter(pl.col("security_id") == master.component["TISCO"])
    assert row["name"][0] == "Tata Iron and Steel Co. Ltd."
    late = sm.securities_as_of(master, date(2005, 10, 17))
    assert (
        late.filter(pl.col("security_id") == master.component["TISCO"])["name"][0]
        == "Tata Steel Limited"
    )


@pytest.mark.leakage
def test_a_later_name_is_not_in_the_name_table_for_an_earlier_day() -> None:
    master = _chain_master()
    early = sm.names_as_of(master.name_history, date(2005, 6, 1))
    assert (early["as_of"] <= date(2005, 6, 1)).all()
    assert "Tata Steel Limited" not in early["name"].to_list()


@pytest.mark.leakage
def test_a_merger_is_invisible_until_it_happens() -> None:
    master = _chain_master()
    hdfc = master.component["HDFC"]
    before = sm.securities_as_of(master, date(2023, 7, 12)).filter(pl.col("security_id") == hdfc)
    assert before["status"][0] == "active"
    assert before["delisted_on"][0] is None
    after = sm.securities_as_of(master, date(2023, 7, 13)).filter(pl.col("security_id") == hdfc)
    assert after["status"][0] == "merged"
    assert after["delisted_on"][0] == date(2023, 7, 13)


@pytest.mark.leakage
def test_the_end_of_a_ticker_is_hidden_from_days_before_it() -> None:
    master = _chain_master()
    on_a_2008_day = sm.history_as_of(master.symbol_history, date(2008, 1, 2))
    hdfc = on_a_2008_day.filter(pl.col("symbol") == "HDFC")
    assert hdfc["valid_to"][0] is None  # nobody in 2008 knew HDFC would end in 2023
    tisco = on_a_2008_day.filter(pl.col("symbol") == "TISCO")
    assert tisco["valid_to"][0] == date(2005, 10, 16)  # the rename had already happened
    in_2023 = sm.history_as_of(master.symbol_history, date(2023, 7, 12))
    assert in_2023.filter(pl.col("symbol") == "HDFC")["valid_to"][0] is None
    assert sm.history_as_of(master.symbol_history, date(2023, 7, 13)).filter(
        pl.col("symbol") == "HDFC"
    )["valid_to"][0] == date(2023, 7, 12)


@pytest.mark.leakage
def test_a_security_does_not_exist_before_it_first_traded() -> None:
    master = sm.build(inputs([("LATE", date(2015, 3, 2), date(2024, 12, 31))]))
    assert sm.securities_as_of(master, date(2015, 3, 1)).is_empty()
    assert sm.securities_as_of(master, date(2015, 3, 2)).height == 1


# --- properties ---


@st.composite
def worlds(draw: st.DrawFn) -> list[list[tuple[str, date, date]]]:
    """Several companies; each trades under 1 to 3 tickers in turn, with a unique ticker each."""
    companies = []
    counter = 0
    for _ in range(draw(st.integers(1, 6))):
        start = date(2005, 1, 3) + timedelta(days=draw(st.integers(0, 3000)))
        chain = []
        for _ in range(draw(st.integers(1, 3))):
            length = draw(st.integers(30, 1500))
            end = start + timedelta(days=length)
            chain.append((f"T{counter}", start, end))
            counter += 1
            start = end + timedelta(days=1)
        companies.append(chain)
    return companies


def _world_inputs(world: list[list[tuple[str, date, date]]]) -> sm.Inputs:
    runs = [piece for chain in world for piece in chain]
    renames = [
        (a[0], b[0], b[1], "nse_symbolchange")
        for chain in world
        for a, b in itertools.pairwise(chain)
    ]
    return inputs(runs, renames=renames)


@settings(max_examples=60, deadline=None)
@given(worlds())
def test_property_each_company_is_one_id_and_no_two_companies_share_one(
    world: list[list[tuple[str, date, date]]],
) -> None:
    master = sm.build(_world_inputs(world))
    ids = []
    for chain in world:
        company_ids = {master.component[symbol] for symbol, _, _ in chain}
        assert len(company_ids) == 1  # following renames never splits a company
        ids.append(company_ids.pop())
    assert len(set(ids)) == len(world)  # and never merges two


@settings(max_examples=60, deadline=None)
@given(worlds())
def test_property_every_price_day_resolves_to_exactly_its_company(
    world: list[list[tuple[str, date, date]]],
) -> None:
    master = sm.build(_world_inputs(world))
    for chain in world:
        expected = master.component[chain[0][0]]
        for symbol, first, last in chain:
            for day in (first, last, first + (last - first) / 2):
                assert sm.resolve(master.symbol_history, symbol, day) == expected


@settings(max_examples=60, deadline=None)
@given(worlds(), st.integers(0, 4000))
def test_property_the_mapping_is_a_function_at_every_day(
    world: list[list[tuple[str, date, date]]], offset: int
) -> None:
    master = sm.build(_world_inputs(world))
    day = date(2005, 1, 3) + timedelta(days=offset)
    view = sm.history_as_of(master.symbol_history, day)
    live = view.filter(
        (pl.col("valid_from") <= day) & (pl.col("valid_to").is_null() | (pl.col("valid_to") >= day))
    )
    assert live.group_by("symbol").agg(pl.col("security_id").n_unique())["security_id"].max() in (
        None,
        1,
    )
    for security_id in live["security_id"].unique():  # one ticker per company per day
        assert len(sm.symbols_of(master.symbol_history, security_id, day)) == 1


@settings(max_examples=60, deadline=None)
@given(worlds())
def test_property_forward_then_backward_returns_the_same_company(
    world: list[list[tuple[str, date, date]]],
) -> None:
    master = sm.build(_world_inputs(world))
    for chain in world:
        newest, oldest = chain[-1], chain[0]
        forward = sm.resolve(master.symbol_history, oldest[0], oldest[1])
        assert forward is not None
        assert sm.symbols_of(master.symbol_history, forward, newest[2]) == [newest[0]]
        assert sm.resolve(master.symbol_history, newest[0], newest[2]) == forward
        assert sm.symbols_of(master.symbol_history, forward, oldest[1]) == [oldest[0]]


@settings(max_examples=40, deadline=None)
@given(worlds(), st.randoms(use_true_random=False))
def test_property_ids_do_not_depend_on_input_order(
    world: list[list[tuple[str, date, date]]], rng: Any
) -> None:
    first = sm.build(_world_inputs(world))
    shuffled_world = [list(chain) for chain in world]
    rng.shuffle(shuffled_world)
    base = _world_inputs(shuffled_world)
    base.runs = base.runs.sample(fraction=1.0, shuffle=True, seed=3)
    base.renames = base.renames.sample(fraction=1.0, shuffle=True, seed=5)
    second = sm.build(base)
    assert first.component == second.component
    assert first.securities.equals(second.securities)


@pytest.mark.leakage
@settings(max_examples=40, deadline=None)
@given(worlds(), st.integers(0, 4000))
def test_property_as_of_never_shows_a_later_end_or_a_later_security(
    world: list[list[tuple[str, date, date]]], offset: int
) -> None:
    master = sm.build(_world_inputs(world))
    day = date(2005, 1, 3) + timedelta(days=offset)
    view = sm.history_as_of(master.symbol_history, day)
    assert (view["as_of"] <= day).all()
    assert (view["valid_to"].drop_nulls() < day).all()
    assert (sm.securities_as_of(master, day)["as_of"] <= day).all()


# --- parsing the real file layouts ---


def test_parse_nse_dates() -> None:
    assert sm.parse_nse_date("06-OCT-2008") == date(2008, 10, 6)
    assert sm.parse_nse_date("08-Jan-02") == date(2002, 1, 8)
    assert sm.parse_nse_date("2011-06-29") == date(2011, 6, 29)
    assert sm.parse_nse_date("") is None
    with pytest.raises(sm.SecurityMasterError):
        sm.parse_nse_date("yesterday")


def test_parse_symbol_changes_and_name_changes(tmp_path: Path) -> None:
    changes = tmp_path / "symbolchange.csv"
    changes.write_text(
        "NAME OF THE COMPANY,OLD SYMBOL,NEW SYMBOL,EFFECTIVE DATE\n"
        "Tata Steel Limited,TISCO,TATASTEEL,17-OCT-2005\n"
        ",SAME,SAME,01-JAN-2020\n",
        encoding="utf-8",
    )
    frame = sm.parse_symbol_changes(changes)
    assert frame.select("old_symbol", "new_symbol", "effective").rows() == [
        ("TISCO", "TATASTEEL", date(2005, 10, 17))
    ]
    names = tmp_path / "namechange.csv"
    names.write_text(
        "SYMBOL,OLD NAME OF THE COMPANY,NEW NAME OF THE COMPANY,EFFECTIVE DATE\n"
        "INFY,Infosys Technologies Limited,Infosys Limited,29-JUN-2011\n",
        encoding="utf-8",
    )
    assert sm.parse_name_changes(names)["new_name"].to_list() == ["Infosys Limited"]


def test_parse_scrip_master_rejects_a_changed_layout(tmp_path: Path) -> None:
    path = tmp_path / "EQUITY_L.csv"
    path.write_text("SYMBOL,NAME\nAAA,Aaa\n", encoding="utf-8")
    with pytest.raises(sm.SecurityMasterError, match="missing"):
        sm.parse_equity_l(path)


def _xlsx(path: Path, rows: list[list[str | None]], *, extra: str = "") -> None:
    strings: list[str] = []

    def cell(ref: str, value: str | None, number: bool = False) -> str:
        if value is None:
            return f'<c r="{ref}"/>'
        if number:
            return f'<c r="{ref}"><v>{value}</v></c>'
        strings.append(value)
        return f'<c r="{ref}" t="s"><v>{len(strings) - 1}</v></c>'

    body = ""
    for i, row in enumerate(rows, 1):
        cells = "".join(
            cell(f"{'ABCDEF'[j]}{i}", v, number=(j == 4 and i > 1)) for j, v in enumerate(row)
        )
        body += f'<row r="{i}">{cells}</row>'
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    sheet = (
        f'<?xml version="1.0"?>{extra}<worksheet xmlns="{ns}">'
        f"<sheetData>{body}</sheetData></worksheet>"
    )
    shared = (
        f'<?xml version="1.0"?><sst xmlns="{ns}">'
        + "".join(f"<si><t>{s}</t></si>" for s in strings)
        + "</sst>"
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("xl/worksheets/sheet1.xml", sheet)
        archive.writestr("xl/sharedStrings.xml", shared)


HEADER = ["Symbol", "ISIN", "Company Name", "Board", "Delisted Date", "Type of Delisting"]


def test_parse_delisted_workbook_reads_excel_serial_dates(tmp_path: Path) -> None:
    path = tmp_path / "delisted.xlsx"
    _xlsx(
        path,
        [
            HEADER,
            [
                "CABOTINDIA",
                "INE144B01016",
                "Cabot India Ltd",
                "Main Board",
                "37361",
                "Voluntary Delisting ",
            ],
        ],
    )
    frame = sm.parse_delisted(path)
    assert frame.select("symbol", "isin", "delisted_on", "kind").rows() == [
        ("CABOTINDIA", "INE144B01016", date(2002, 4, 15), "Voluntary Delisting")
    ]


def test_parse_delisted_workbook_refuses_entity_declarations(tmp_path: Path) -> None:
    path = tmp_path / "bad.xlsx"
    _xlsx(path, [HEADER], extra='<!DOCTYPE x [<!ENTITY a "b">]>')
    with pytest.raises(sm.SecurityMasterError, match="entities"):
        sm.parse_delisted(path)


def test_events_file_ships_with_a_source_for_every_row() -> None:
    events = sm.read_events()
    assert events.height >= 1
    assert all(len(s) > 20 for s in events["source"])


# --- the real files (skipped where they are not on disk) ---


def _real_dir() -> Path | None:
    value = os.environ.get("QP_DATA_DIR")
    path = Path(value) if value else Path("A:/qp-data")
    return path if (path / "raw" / "reference" / "EQUITY_L").exists() else None


@pytest.mark.skipif(_real_dir() is None, reason="needs the real reference files and price store")
def test_real_files_link_the_pinned_renames() -> None:
    data_dir = _real_dir()
    assert data_dir is not None
    master = sm.build(sm.load_inputs(data_dir))
    assert master.component["TISCO"] == master.component["TATASTEEL"]
    assert master.component["INFOSYSTCH"] == master.component["INFY"]
    hdfc = security(master, "HDFC")
    assert hdfc["status"] == "merged"
    assert master.component["HDFC"] != master.component["HDFCBANK"]
    # no price day maps to two securities, and no row in the tables is knowable before its as_of
    live = master.symbol_history
    assert (
        live.select(pl.col("security_id").n_unique()).item()
        == master.securities.height - master.stats["delisted_without_prices"]
    )


def test_post_cutoff_rename_into_a_priced_ticker_is_not_linked() -> None:
    master = sm.build(
        inputs(
            [
                ("OLDZ", date(2005, 1, 3), date(2024, 12, 31)),
                ("NEWZ", date(2010, 1, 4), date(2024, 12, 31)),
            ],
            renames=[("OLDZ", "NEWZ", date(2025, 6, 2), "nse_symbolchange")],
        )
    )
    assert master.component["OLDZ"] != master.component["NEWZ"]


def test_a_stale_delisting_on_an_early_member_does_not_end_the_chain() -> None:
    master = sm.build(
        inputs(
            [
                ("AOLD", date(2005, 1, 3), date(2010, 1, 1)),
                ("ANEW", date(2010, 1, 4), date(2024, 12, 31)),
            ],
            renames=[("AOLD", "ANEW", date(2010, 1, 4), "nse_symbolchange")],
            delisted=[("AOLD", None, date(2010, 2, 1), "Compulsory Delisting")],
        )
    )
    assert master.component["AOLD"] == master.component["ANEW"]
    assert security(master, "ANEW")["status"] != "delisted"


def test_report_counts_a_relisted_ticker_as_missing_not_current() -> None:
    master = sm.build(
        inputs(
            [("ARI", date(2005, 1, 3), date(2012, 1, 1))],
            listings=[("ARI", "Ari Ltd", date(2026, 4, 20), None)],
        )
    )
    assert "ARI" not in master.current_symbols
    day = pl.DataFrame({"symbol": ["ARI"], "turnover": [100.0]})
    report = sm.classify_first_day(master, day, set(master.current_symbols))
    assert report["class"].to_list() == ["unknown"]

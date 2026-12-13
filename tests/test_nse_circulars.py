"""P0-16: searching NSE's circular index without trusting it.

The two failures these tests exist for are both silent: the endpoint answers HTTP 200 and
substitutes its default window when a parameter name is wrong, and a capped window looks like a
complete one. Either would make a missing rate boundary look like a rate that never changed.
"""

from datetime import date, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from qp.data import nse_circulars as nc
from qp.data.nse_circulars import (
    WINDOW_ROW_LIMIT,
    Circular,
    CircularsError,
    audit_window,
    cost_candidates,
    index,
    search,
)

D = date
ARCHIVE = "https://nsearchives.nseindia.in/content/circulars"


def entry(
    number: str,
    day: str,
    *,
    dept: str = "cmtr",
    subject: str = "Revision in transaction charges",
    link: str | None = None,
) -> dict[str, Any]:
    return {
        "cirDate": day,
        "circCategory": "Trading",
        "circDepartment": "Capital Market",
        "circDisplayNo": f"NSE/{dept.upper()}/{number}",
        "circFilelink": link if link is not None else f"{ARCHIVE}/{dept.upper()}{number}.pdf",
        "circFilename": f"{dept.upper()}{number}.pdf",
        "circNumber": number,
        "fileDept": dept,
        "sub": subject,
    }


class FakeIndex:
    """Answers like the real endpoint, including its habit of substituting a default window."""

    def __init__(
        self,
        rows: dict[tuple[str, str], list[dict[str, Any]]] | None = None,
        *,
        ignore_range: bool = False,
        payload: Any = None,
    ) -> None:
        self.rows = rows or {}
        self.ignore_range = ignore_range
        self.payload = payload
        self.asked: list[tuple[str, str]] = []

    def get_json(self, url: str) -> Any:
        query = parse_qs(urlsplit(url).query)
        wanted = (query["fromDate"][0], query["toDate"][0])
        self.asked.append(wanted)
        if self.payload is not None:
            return self.payload
        if self.ignore_range:  # what the real endpoint does for a misspelled parameter
            return {
                "fromDate": "06-12-2026",
                "toDate": "13-12-2026",
                "data": [entry("77937", "20261211")],
            }
        return {
            "fromDate": wanted[0],
            "toDate": wanted[1],
            "data": self.rows.get(wanted, []),
        }


# --- the range must be the range we asked for --------------------------------------------------


def test_a_substituted_window_is_refused_not_returned() -> None:
    """The real endpoint answers 200 with the last seven days when a parameter name is wrong.
    Returning those rows would make a search of 2008 look like it found nothing."""
    with pytest.raises(CircularsError, match="echoed"):
        index(FakeIndex(ignore_range=True), D(2008, 1, 1), D(2008, 3, 31))


def test_rows_outside_the_window_are_refused() -> None:
    rows = {("01-01-2008", "31-03-2008"): [entry("1", "20080115"), entry("2", "20261211")]}
    with pytest.raises(CircularsError, match="outside"):
        index(FakeIndex(rows), D(2008, 1, 1), D(2008, 3, 31))


def test_a_matching_window_is_returned() -> None:
    rows = {("01-01-2008", "31-03-2008"): [entry("11", "20080115"), entry("12", "20080220")]}
    found = index(FakeIndex(rows), D(2008, 1, 1), D(2008, 3, 31))
    assert [c.number for c in found] == ["11", "12"]
    assert found[0].day == D(2008, 1, 15)
    assert found[0].display_no == "NSE/CMTR/11"
    assert found[0].url.endswith("CMTR11.pdf")


def test_the_dates_are_sent_the_way_the_endpoint_wants_them() -> None:
    fake = FakeIndex({("01-01-2008", "31-03-2008"): []})
    index(fake, D(2008, 1, 1), D(2008, 3, 31))
    assert fake.asked == [("01-01-2008", "31-03-2008")], "dd-mm-yyyy, camelCase fromDate/toDate"


def test_a_backwards_range_is_refused() -> None:
    with pytest.raises(CircularsError, match="after"):
        index(FakeIndex(), D(2008, 3, 31), D(2008, 1, 1))


# --- shape changes are refusals, not things to parse around ------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"data": [], "toDate": "31-03-2008"},
        {"fromDate": "01-01-2008", "toDate": "31-03-2008", "data": "none"},
        {"fromDate": "soon", "toDate": "31-03-2008", "data": []},
    ],
)
def test_an_unexpected_shape_is_refused(payload: Any) -> None:
    with pytest.raises(CircularsError):
        index(FakeIndex(payload=payload), D(2008, 1, 1), D(2008, 3, 31))


def test_a_link_to_another_host_is_refused() -> None:
    """A link we would download has to be on an NSE host; anything else is a shape change."""
    rows = {
        ("01-01-2008", "31-03-2008"): [
            entry("13", "20080115", link="https://files.example.net/CMTR13.pdf")
        ]
    }
    with pytest.raises(CircularsError, match="not an NSE URL"):
        index(FakeIndex(rows), D(2008, 1, 1), D(2008, 3, 31))


# --- a capped window must be split, not trusted ------------------------------------------------


def test_a_window_at_the_row_limit_is_split() -> None:
    """A truncated window silently drops a rate boundary, which makes the earlier rate look as
    if it stayed in force. So a full-looking window is re-read in halves."""
    full = [entry(str(n), "20080115") for n in range(WINDOW_ROW_LIMIT)]
    rows = {
        ("01-01-2008", "31-03-2008"): full,
        ("01-01-2008", "15-02-2008"): [entry("a1", "20080115")],
        ("16-02-2008", "31-03-2008"): [entry("a2", "20080301")],
    }
    fake = FakeIndex(rows)
    found = search(fake, D(2008, 1, 1), D(2008, 3, 31), window_days=91)
    assert [c.number for c in found] == ["a1", "a2"]
    assert len(fake.asked) == 3, "the full window, then both halves"


def test_a_single_day_still_at_the_limit_stops_the_search() -> None:
    full = [entry(str(n), "20080115") for n in range(WINDOW_ROW_LIMIT)]
    fake = FakeIndex({("15-01-2008", "15-01-2008"): full})
    with pytest.raises(CircularsError, match="cannot be split"):
        search(fake, D(2008, 1, 15), D(2008, 1, 15), window_days=1)


def test_the_whole_range_is_covered_by_the_windows() -> None:
    fake = FakeIndex({})
    search(fake, D(2008, 1, 1), D(2008, 12, 31), window_days=92)
    asked = fake.asked
    assert asked[0][0] == "01-01-2008"
    assert asked[-1][1] == "31-12-2008"
    # no gaps and no overlaps between consecutive windows
    for before, after in pairwise(asked):
        end = datetime.strptime(before[1], "%d-%m-%Y").date()  # noqa: DTZ007
        start = datetime.strptime(after[0], "%d-%m-%Y").date()  # noqa: DTZ007
        assert start == end + timedelta(days=1), (before, after)


def test_the_same_circular_in_two_windows_is_counted_once() -> None:
    same = entry("14", "20080115")
    rows = {("01-01-2008", "31-01-2008"): [same], ("01-02-2008", "29-02-2008"): []}
    found = search(FakeIndex(rows), D(2008, 1, 1), D(2008, 2, 29), window_days=31)
    assert len(found) == 1


# --- picking the candidates --------------------------------------------------------------------


@pytest.mark.parametrize(
    "subject",
    [
        "Revision in transaction charges",
        "Transaction charges payable by trading members",
        "Securities Transaction Tax - amendment",
        "Change in stamp duty rates",
        "SEBI turnover fees",
        "Investor Protection Fund Trust (IPFT) charges",
        "Revision in charges levied on members",
        "Clearing charges for the capital market segment",
    ],
)
def test_a_charge_subject_is_a_candidate(subject: str) -> None:
    circular = nc._row(entry("1", "20080115", subject=subject))
    assert circular.matches_cost, subject


@pytest.mark.parametrize(
    "subject",
    [
        "Settlement Calendar for Buyback Offer",
        "Listing of further issues of securities",
        "Trading holidays for the calendar year 2026",
        "Change in name of the company",
    ],
)
def test_an_unrelated_subject_is_not_a_candidate(subject: str) -> None:
    circular = nc._row(entry("1", "20080115", subject=subject))
    assert not circular.matches_cost, subject


def test_candidates_keep_a_charge_subject_whatever_desk_issued_it() -> None:
    """The real case this protects: NSE/faac/6665, 2005-09-20, "Reduction in Transaction charges
    payable in respect of Capital Market Segment" — the most relevant circular in the archive,
    issued by a finance desk that an allowlist of trading departments would have dropped."""
    rows = [
        nc._row(
            entry(
                "6665",
                "20050920",
                dept="faac",
                subject=(
                    "Reduction in Transaction charges payable in respect of Capital Market Segment"
                ),
            )
        ),
        nc._row(entry("2", "20080116", dept="memb", subject="Payment of Stamp Duty")),
        nc._row(entry("3", "20080117", dept="cmtr", subject="Trading holidays 2009")),
    ]
    assert [c.number for c in cost_candidates(rows)] == ["6665", "2"]


@pytest.mark.parametrize(
    "subject",
    [
        "Transaction Charges for Electronic Gold Receipts (EGRs)",
        "Transaction charges for Futures and Options contracts on Nifty India FPI 150 Index",
        "Transaction charges for Currency Derivative Segment",
        "Change of rates of Securities Transaction Tax-F&O Segment",
        "Payment of Stamp Duty on WDM Segment",
        "Transaction charges for the Mutual Fund Service System",
        "Charges payable for Securities Lending and Borrowing",
    ],
)
def test_a_charge_in_a_segment_we_do_not_trade_is_dropped(subject: str) -> None:
    """CLAUDE.md rule 9: NSE cash equity and approved ETFs only. These are all real subject lines
    from the archive, and all of them announce a charge we must never price a cash trade with."""
    circular = nc._row(entry("1", "20080115", subject=subject))
    assert circular.matches_cost, "the charge pattern should still match"
    assert not circular.is_cash_equity, subject
    assert cost_candidates([circular]) == []


def test_a_charge_naming_no_segment_is_kept_for_a_human_to_read() -> None:
    """Reading one PDF too many is cheaper than missing a rate boundary."""
    circular = nc._row(entry("1", "20080115", subject="Revision in transaction charges"))
    assert circular.is_cash_equity
    assert cost_candidates([circular]) == [circular]


def test_the_cash_market_segment_is_kept_even_when_f_and_o_words_are_nearby() -> None:
    cash = nc._row(
        entry("2", "20050920", subject="Reduction in Transaction charges - Capital Market Segment")
    )
    assert cost_candidates([cash]) == [cash]


def test_the_department_case_change_over_the_years_does_not_matter() -> None:
    """2008 rows say `cmtr`, 2026 rows say `CMTR`."""
    old = nc._row(entry("1", "20080115", dept="cmtr"))
    new = nc._row(entry("2", "20261211", dept="CMTR"))
    assert old.department == new.department == "cmtr"
    assert len(cost_candidates([old, new])) == 2


def test_a_row_carries_the_circular_date_not_an_effective_date() -> None:
    """`cirDate` is when the circular was published; the effective date is in the PDF body and is
    usually weeks later. Anything that treats this as `effective_from` is a bug."""
    circular = nc._row(entry("1", "20080115"))
    assert circular.day == D(2008, 1, 15)
    assert "effective" not in Circular.__dataclass_fields__


def test_a_candidate_row_is_ready_for_the_evidence_note() -> None:
    row = nc._row(entry("1", "20080115", subject="Revision   in\ntransaction charges")).as_row()
    assert row == {
        "circular": "NSE/CMTR/1",
        "date": "2008-01-15",
        "department": "cmtr",
        "subject": "Revision in transaction charges",
        "url": f"{ARCHIVE}/CMTR1.pdf",
    }


# --- downloading -------------------------------------------------------------------------------


def test_the_completeness_audit_notices_a_truncated_window() -> None:
    """The response carries no total, so a truncated window looks like a quiet one. Reading it
    whole and then in halves is the only check available."""
    rows = {
        ("01-01-2008", "31-12-2008"): [entry("1", "20080115")],  # pretends row 2 does not exist
        ("01-01-2008", "01-07-2008"): [entry("1", "20080115")],
        ("02-07-2008", "31-12-2008"): [entry("2", "20081101")],
    }
    report = audit_window(FakeIndex(rows), D(2008, 1, 1), D(2008, 12, 31))
    assert report["agrees"] is False
    assert report["missing_from_whole"] == ["NSE/CMTR/2"]
    assert report["rows_whole"] == 1
    assert report["rows_in_halves"] == 2


def test_the_completeness_audit_passes_a_complete_window() -> None:
    rows = {
        ("01-01-2008", "31-12-2008"): [entry("1", "20080115"), entry("2", "20081101")],
        ("01-01-2008", "01-07-2008"): [entry("1", "20080115")],
        ("02-07-2008", "31-12-2008"): [entry("2", "20081101")],
    }
    report = audit_window(FakeIndex(rows), D(2008, 1, 1), D(2008, 12, 31))
    assert report["agrees"] is True
    assert report["missing_from_whole"] == []


def test_the_audit_halves_cover_the_window_without_a_gap() -> None:
    fake = FakeIndex({})
    audit_window(fake, D(2008, 1, 1), D(2008, 12, 31))
    whole, first, second = fake.asked
    assert whole == ("01-01-2008", "31-12-2008")
    assert first[0] == whole[0]
    assert second[1] == whole[1]
    end_of_first = datetime.strptime(first[1], "%d-%m-%Y").date()  # noqa: DTZ007
    start_of_second = datetime.strptime(second[0], "%d-%m-%Y").date()  # noqa: DTZ007
    assert start_of_second == end_of_first + timedelta(days=1)


# --- the evidence note -------------------------------------------------------------------------


def test_the_report_says_nothing_has_been_read_yet() -> None:
    """The report is a candidate list for the owner to approve, not a set of conclusions."""
    rows = [
        nc._row(entry("6665", "20050920", dept="faac", subject="Reduction in Transaction charges"))
    ]
    text = nc.candidate_report(rows, per_year={2005: (1295, 1)}, audit=None, today=D(2026, 12, 13))
    assert "Nothing here" in text and "has been read yet" in text
    assert "effective date is in the PDF body" in text
    assert "NSE/faac/6665" in text
    assert "| 2005 | 1295 | 1 |" in text
    assert "What the owner has to decide" in text


def test_the_report_shouts_when_the_audit_disagreed() -> None:
    audit = {
        "window": "2026-01-01..2026-12-13",
        "rows_whole": 10,
        "rows_in_halves": 11,
        "missing_from_whole": ["NSE/CMTR/9"],
        "agrees": False,
    }
    text = nc.candidate_report([], per_year={2026: (10, 0)}, audit=audit, today=D(2026, 12, 13))
    assert "DISAGREE" in text
    assert "NSE/CMTR/9" in text


def test_a_circular_without_a_link_is_not_downloaded(tmp_path: Path) -> None:
    circular = Circular("1", "NSE/CMTR/1", D(2008, 1, 15), "cmtr", "Trading", "x", "x.pdf", "")
    with pytest.raises(CircularsError, match="no file link"):
        nc.download(FakeIndex(), circular, tmp_path)

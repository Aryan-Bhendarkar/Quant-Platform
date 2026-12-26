"""NSE session calendar: never guess a date that has no published holiday list."""

from datetime import date, datetime
from pathlib import Path

import pytest

from qp.data.calendar import IST, CalendarError, NseCalendar

# Made-up holidays for testing only. 2030-01-01 is a Tuesday.
TOML = """
[2030]
source = "test fixture"
holidays = [2030-01-03]
special_sessions = [2030-01-06]
"""


@pytest.fixture
def calendar(tmp_path: Path) -> NseCalendar:
    path = tmp_path / "holidays.toml"
    path.write_text(TOML, encoding="utf-8")
    return NseCalendar.load(path)


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (date(2030, 1, 2), True),  # Wednesday
        (date(2030, 1, 3), False),  # holiday
        (date(2030, 1, 5), False),  # Saturday
        (date(2030, 1, 6), True),  # special Sunday session
    ],
)
def test_is_session(calendar: NseCalendar, day: date, expected: bool) -> None:
    assert calendar.is_session(day) is expected


def test_uncovered_year_raises(calendar: NseCalendar) -> None:
    with pytest.raises(CalendarError, match="2031"):
        calendar.is_session(date(2031, 1, 2))


def test_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(CalendarError):
        NseCalendar.load(tmp_path / "absent.toml")


def test_year_without_source_raises(tmp_path: Path) -> None:
    path = tmp_path / "holidays.toml"
    path.write_text("[2030]\nholidays = []\n", encoding="utf-8")
    with pytest.raises(CalendarError, match="source"):
        NseCalendar.load(path)


def test_holiday_in_wrong_year_raises(tmp_path: Path) -> None:
    path = tmp_path / "holidays.toml"
    path.write_text('[2030]\nsource = "x"\nholidays = [2029-01-01]\n', encoding="utf-8")
    with pytest.raises(CalendarError, match="2029"):
        NseCalendar.load(path)


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (datetime(2030, 1, 2, 16, 29, tzinfo=IST), date(2030, 1, 1)),  # close not yet known
        (datetime(2030, 1, 2, 16, 30, tzinfo=IST), date(2030, 1, 2)),
        (datetime(2030, 1, 3, 20, 0, tzinfo=IST), date(2030, 1, 2)),  # holiday
        (datetime(2030, 1, 5, 12, 0, tzinfo=IST), date(2030, 1, 4)),  # weekend
    ],
)
def test_last_completed_session(calendar: NseCalendar, now: datetime, expected: date) -> None:
    assert calendar.last_completed_session(now) == expected


def test_last_completed_session_needs_aware_time(calendar: NseCalendar) -> None:
    with pytest.raises(ValueError, match="timezone"):
        calendar.last_completed_session(datetime(2030, 1, 2, 20, 0))  # noqa: DTZ001


def test_sessions_after(calendar: NseCalendar) -> None:
    assert calendar.sessions_between(date(2030, 1, 1), date(2030, 1, 7)) == [
        date(2030, 1, 2),
        date(2030, 1, 4),
        date(2030, 1, 6),
        date(2030, 1, 7),
    ]


def test_next_session(calendar: NseCalendar) -> None:
    assert calendar.next_session(date(2030, 1, 2)) == date(2030, 1, 4)


def test_published_2026_calendar() -> None:
    """The committed file against circulars NSE/CMTR/71775, 72260 and 72349."""
    real = NseCalendar.load()
    holidays = real.holidays[2026]
    assert len(holidays) == 16  # 15 in the annual list plus one amendment
    assert all(day.weekday() < 5 for day in holidays)
    assert not real.is_session(date(2026, 1, 15))
    assert not real.is_session(date(2026, 12, 25))
    assert real.is_session(date(2026, 2, 1))  # Budget Sunday
    assert real.is_session(date(2026, 11, 8))  # Muhurat Sunday
    # 261 weekdays - 16 holidays + 2 weekend sessions
    assert len(real.sessions_between(date(2026, 1, 1), date(2026, 12, 31))) + 1 == 247


def test_published_2027_calendar() -> None:
    """The committed file against circular NSE/CMTR/78111."""
    real = NseCalendar.load()
    assert real.holidays[2027] == {
        date(2027, 1, 26),
        date(2027, 3, 10),
        date(2027, 3, 22),
        date(2027, 3, 26),
        date(2027, 4, 14),
        date(2027, 4, 15),
        date(2027, 4, 19),
        date(2027, 5, 17),
        date(2027, 6, 16),
        date(2027, 10, 29),
    }
    assert all(day.weekday() < 5 for day in real.holidays[2027])
    assert real.is_session(date(2027, 10, 29))  # Muhurat Friday, listed as a holiday too
    assert real.next_session(date(2026, 12, 31)) == date(2027, 1, 1)
    # 261 weekdays - 10 holidays + 1 Muhurat session on a holiday
    assert len(real.sessions_between(date(2026, 12, 31), date(2027, 12, 31))) == 252


def test_previous_session_skips_holidays_and_weekends() -> None:
    calendar = NseCalendar.load()
    assert calendar.previous_session(date(2026, 12, 28)) == date(2026, 12, 24)  # 25th holiday
    assert calendar.previous_session(date(2026, 11, 9)) == date(2026, 11, 8)  # Muhurat Sunday

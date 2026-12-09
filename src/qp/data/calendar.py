"""NSE cash-market session calendar, built from the exchange's published holiday circulars.

A year without a published list raises `CalendarError`: dates are never assumed.
"""

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Self

IST = timezone(timedelta(hours=5, minutes=30), "IST")  # India has no daylight saving
CLOSE_KNOWN_AT = time(16, 30)  # official close is available after this (IST)
HOLIDAYS_FILE = Path(__file__).with_name("nse_holidays.toml")
SATURDAY = 5
MAX_GAP_DAYS = 15


class CalendarError(Exception):
    """The calendar cannot answer: missing or invalid holiday data."""


@dataclass(frozen=True)
class NseCalendar:
    holidays: Mapping[int, frozenset[date]]
    special_sessions: frozenset[date]  # sessions on weekends or holidays, e.g. Muhurat

    @classmethod
    def load(cls, path: Path | None = None) -> Self:
        path = path or HOLIDAYS_FILE
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as error:
            raise CalendarError(f"cannot read holiday file {path}: {error}") from error
        holidays: dict[int, frozenset[date]] = {}
        special: set[date] = set()
        for key, table in raw.items():
            year = int(key)
            if not table.get("source"):
                raise CalendarError(f"{year}: missing 'source' (the NSE circular number)")
            days = [*table.get("holidays", []), *table.get("special_sessions", [])]
            for day in days:
                if not isinstance(day, date) or day.year != year:
                    raise CalendarError(f"{year}: {day} is not a date in that year")
            holidays[year] = frozenset(table.get("holidays", []))
            special.update(table.get("special_sessions", []))
        return cls(holidays=holidays, special_sessions=frozenset(special))

    def is_session(self, day: date) -> bool:
        if day.year not in self.holidays:
            raise CalendarError(
                f"no NSE holiday list for {day.year}; add it to {HOLIDAYS_FILE.name} "
                "from the exchange circular"
            )
        if day in self.special_sessions:
            return True
        return day.weekday() < SATURDAY and day not in self.holidays[day.year]

    def last_completed_session(self, now: datetime) -> date:
        """Latest session whose official close was knowable at `now`."""
        if now.tzinfo is None:
            raise ValueError("`now` must carry a timezone")
        local = now.astimezone(IST)
        day = local.date()
        if local.time() < CLOSE_KNOWN_AT:
            day -= timedelta(days=1)
        for _ in range(MAX_GAP_DAYS):
            if self.is_session(day):
                return day
            day -= timedelta(days=1)
        raise CalendarError(f"no session in the {MAX_GAP_DAYS} days before {local.date()}")

    def next_session(self, after: date) -> date:
        day = after
        for _ in range(MAX_GAP_DAYS):
            day += timedelta(days=1)
            if self.is_session(day):
                return day
        raise CalendarError(f"no session in the {MAX_GAP_DAYS} days after {after}")

    def previous_session(self, before: date) -> date:
        day = before
        for _ in range(MAX_GAP_DAYS):
            day -= timedelta(days=1)
            if self.is_session(day):
                return day
        raise CalendarError(f"no session in the {MAX_GAP_DAYS} days before {before}")

    def sessions_between(self, after: date, until: date) -> list[date]:
        """Sessions in (after, until], oldest first."""
        days = (after + timedelta(days=n) for n in range(1, (until - after).days + 1))
        return [day for day in days if self.is_session(day)]

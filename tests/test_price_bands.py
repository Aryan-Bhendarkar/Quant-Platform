"""NSE's daily price band list (P1-11 gap): parsed strictly, fetched once, read point-in-time."""

import hashlib
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from qp.data import price_bands

HEADER = "Symbol,Series,Security Name,Band,Remarks\n"
BODY = (
    'AAA,EQ,A LIMITED,20,"-"\n'
    'BBB,BE,B LIMITED,5,"GSM STAGE - 0"\n'
    'CCC,EQ,C LIMITED,No Band,"-"\n'
    'DDD,SM,D LIMITED,2,"-"\n'
)


@pytest.fixture(autouse=True)
def _small_files(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(price_bands, "MIN_ROWS", 1)


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class Fake:
    """Stands in for the NSE transport; counts requests."""

    def __init__(self, text: str) -> None:
        self.text, self.urls = text, []

    def download(self, url: str, destination: Path) -> tuple[str, int]:
        self.urls.append(url)
        body = self.text.encode()
        destination.write_bytes(body)
        return hashlib.sha256(body).hexdigest(), len(body)


def test_bands_are_fractions_and_unknown_ones_are_left_out(tmp_path: Path) -> None:
    found = price_bands.read(write(tmp_path / "f.csv", HEADER + BODY))
    # "No Band" is not a number we may price against, and SM is not the main board
    assert found == {"AAA": Decimal("0.20"), "BBB": Decimal("0.05")}


@pytest.mark.parametrize(
    "text",
    [
        "Symbol,Band\nAAA,20\n",
        HEADER + "AAA,EQ,A,abc,-\n",
        HEADER + "AAA,EQ,A,0,-\n",
        HEADER + "AAA,EQ,A,20,-\nAAA,BE,A,5,-\n",
        HEADER + "AAA,EQ,A,20,-,extra\n",
        HEADER,
    ],
)
def test_a_doubtful_file_is_refused(tmp_path: Path, text: str) -> None:
    with pytest.raises(price_bands.PriceBandError):
        price_bands.read(write(tmp_path / "f.csv", text))


def test_a_short_file_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(price_bands, "MIN_ROWS", 100)
    with pytest.raises(price_bands.PriceBandError):
        price_bands.read(write(tmp_path / "f.csv", HEADER + BODY))


def held(data_dir: Path, day: date, band: str, got: datetime) -> None:
    price_bands.fetch(Fake(HEADER + f"AAA,EQ,A,{band},-\n"), data_dir, day, now=got)


def evening(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 14, 0, tzinfo=UTC)  # 19:30 IST


def test_a_session_is_asked_for_once(tmp_path: Path) -> None:
    fake = Fake(HEADER + BODY)
    first = price_bands.fetch(fake, tmp_path, date(2026, 12, 30))
    again = price_bands.fetch(fake, tmp_path, date(2026, 12, 30))
    assert first == again and first.name == "sec_list_30122026.csv"
    assert fake.urls == ["https://nsearchives.nseindia.com/content/equities/sec_list_30122026.csv"]


def test_a_bad_download_is_not_cached(tmp_path: Path) -> None:
    with pytest.raises(price_bands.PriceBandError):
        price_bands.fetch(Fake(HEADER), tmp_path, date(2026, 12, 30))
    assert price_bands.load(tmp_path, date(2026, 12, 30)) == {}
    assert not list(tmp_path.rglob("sec_list_*"))


def test_a_list_is_usable_only_after_its_day_and_the_day_we_got_it(tmp_path: Path) -> None:
    held(tmp_path, date(2026, 12, 23), "10", evening(date(2026, 12, 23)))
    held(tmp_path, date(2026, 12, 29), "5", evening(date(2026, 12, 31)))  # fetched late
    ten, five = {"AAA": Decimal("0.10")}, {"AAA": Decimal("0.05")}
    assert price_bands.load(tmp_path, date(2026, 12, 23)) == {}
    assert price_bands.load(tmp_path, date(2026, 12, 24)) == ten
    assert price_bands.load(tmp_path, date(2026, 12, 30)) == ten
    assert price_bands.load(tmp_path, date(2026, 12, 31)) == {}  # 8 days old, the other too new
    assert price_bands.load(tmp_path, date(2027, 1, 1)) == five
    assert price_bands.load(tmp_path, date(2027, 2, 1)) == {}


def test_a_file_with_no_record_of_when_we_got_it_is_not_used(tmp_path: Path) -> None:
    write(tmp_path / "raw" / "nse" / "sec_list_23122026.csv", HEADER + BODY)
    assert price_bands.load(tmp_path, date(2026, 12, 24)) == {}

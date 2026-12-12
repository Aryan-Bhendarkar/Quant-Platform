"""Parse NSE capital-market bhavcopy files into the `prices_daily` schema (ADR 0012).

Two layouts exist: the old one (SYMBOL, SERIES, ...) and the current one (TradDt, TckrSymb, ...).
A file with any suspect row is rejected whole.
"""

import io
import re
import zipfile
from datetime import date, datetime
from pathlib import Path

import polars as pl

from qp.data.calendar import CLOSE_KNOWN_AT, IST

PRICES = ("open", "high", "low", "close")
SCHEMA: dict[str, pl.DataType] = {
    "date": pl.Date(),
    "symbol": pl.String(),
    "series": pl.String(),
    "isin": pl.String(),
    "open": pl.Float64(),
    "high": pl.Float64(),
    "low": pl.Float64(),
    "close": pl.Float64(),
    "last": pl.Float64(),
    "prev_close": pl.Float64(),
    "volume": pl.Int64(),
    "turnover": pl.Float64(),
    "trades": pl.Int64(),
    "as_of": pl.Datetime("us", "UTC"),
    "source": pl.String(),  # provenance (ADR 0014): nse_manual, tejhq, nsedata4me
}
SOURCE = "nse_manual"  # an official bhavcopy file downloaded by hand
OLD_COLUMNS = {
    "symbol": "SYMBOL",
    "series": "SERIES",
    "isin": "ISIN",  # absent in early files
    "open": "OPEN",
    "high": "HIGH",
    "low": "LOW",
    "close": "CLOSE",
    "last": "LAST",
    "prev_close": "PREVCLOSE",
    "volume": "TOTTRDQTY",
    "turnover": "TOTTRDVAL",
    "trades": "TOTALTRADES",  # absent in early files
}
NEW_COLUMNS = {
    "symbol": "TckrSymb",
    "series": "SctySrs",
    "isin": "ISIN",
    "open": "OpnPric",
    "high": "HghPric",
    "low": "LwPric",
    "close": "ClsPric",
    "last": "LastPric",
    "prev_close": "PrvsClsgPric",
    "volume": "TtlTradgVol",
    "turnover": "TtlTrfVal",
    "trades": "TtlNbOfTxsExctd",
}
OPTIONAL = {"isin", "trades"}
OLD_NAME = re.compile(r"cm(\d{2}[A-Z]{3}\d{4})bhav", re.IGNORECASE)
NEW_NAME = re.compile(r"BhavCopy_NSE_CM_\d_\d_\d_(\d{8})_", re.IGNORECASE)


class BhavcopyError(Exception):
    """The file is not a usable bhavcopy."""


def _read_bytes(path: Path) -> bytes:
    if path.suffix.lower() != ".zip":
        return path.read_bytes()
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if len(names) != 1:
            raise BhavcopyError(f"{path.name}: expected one file in the zip, found {len(names)}")
        return archive.read(names[0])


def date_in_name(name: str) -> date | None:
    if match := OLD_NAME.search(name):
        return datetime.strptime(match[1].title(), "%d%b%Y").date()  # noqa: DTZ007
    if match := NEW_NAME.search(name):
        return datetime.strptime(match[1], "%Y%m%d").date()  # noqa: DTZ007
    return None


def parse(path: Path) -> pl.DataFrame:
    raw = pl.read_csv(io.BytesIO(_read_bytes(path)), infer_schema=False)
    if "TckrSymb" in raw.columns:
        columns, date_column, date_format = NEW_COLUMNS, "TradDt", "%Y-%m-%d"
    elif "SYMBOL" in raw.columns:
        columns, date_column, date_format = OLD_COLUMNS, "TIMESTAMP", "%d-%b-%Y"
    else:
        raise BhavcopyError(f"{path.name}: not a bhavcopy (unknown columns)")
    if raw.is_empty():
        raise BhavcopyError(f"{path.name}: no rows")
    required = {src for name, src in columns.items() if name not in OPTIONAL} | {date_column}
    if absent := sorted(required - set(raw.columns)):
        raise BhavcopyError(f"{path.name}: missing columns {absent}")

    try:
        frame = raw.select(
            pl.col(date_column).str.strip_chars().str.to_date(date_format).alias("date"),
            *(
                (
                    pl.col(source).str.strip_chars()
                    if source in raw.columns
                    else pl.lit(None, pl.String)
                )
                .cast(SCHEMA[name])
                .alias(name)
                for name, source in columns.items()
            ),
        )
    except pl.exceptions.PolarsError as error:
        raise BhavcopyError(f"{path.name}: unreadable value ({error})") from error

    _check(frame, path.name)
    day: date = frame["date"][0]
    known_at = datetime.combine(day, CLOSE_KNOWN_AT, IST)
    return frame.with_columns(
        pl.lit(known_at).dt.convert_time_zone("UTC").cast(SCHEMA["as_of"]).alias("as_of"),
        pl.lit(SOURCE).alias("source"),
    ).select(list(SCHEMA))


def _check(frame: pl.DataFrame, name: str) -> None:
    if frame["date"].n_unique() != 1:
        raise BhavcopyError(f"{name}: more than one trade date")
    expected = date_in_name(name)
    if expected and frame["date"][0] != expected:
        raise BhavcopyError(f"{name}: holds {frame['date'][0]}, not the date in the file name")
    check_rows(frame, name)


def check_rows(frame: pl.DataFrame, name: str) -> None:
    """Rules every stored price row meets, whatever its source. Raises BhavcopyError."""
    needed = ["date", "symbol", "series", *PRICES, "volume"]
    if sum(frame.select(needed).null_count().row(0)):
        raise BhavcopyError(f"{name}: missing values in required columns")
    if frame.select(pl.any_horizontal(pl.col(*PRICES) <= 0).any()).item():
        raise BhavcopyError(f"{name}: non-positive price")
    if not frame.filter(pl.col("high") < pl.col("low")).is_empty():
        raise BhavcopyError(f"{name}: high below low")
    if frame.select("date", "symbol", "series").is_duplicated().any():
        raise BhavcopyError(f"{name}: duplicate date, symbol and series")

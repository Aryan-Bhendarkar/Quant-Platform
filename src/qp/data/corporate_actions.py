"""Corporate actions and point-in-time adjusted prices (P0-05, ADR 0014 section 5).

The table (`reference/corporate_actions.parquet`) is built from the NSE corporate-action CSVs filed
under `raw/corporate_actions/equity`, plus the tracked rows of `corporate_actions_recorded.csv`
for actions those files do not carry (ADR 0022). One CSV row can hold several actions in its
free-text purpose ("Bonus 1:1 / Face Value Split From Rs 10/- To Re 1/- / Dividend - Rs 2"), so
one row may
become several table rows. Columns: see `ACTION_SCHEMA`.

- `kind`: `split`, `bonus`, `dividend`, `demerger`, or `split_or_bonus` (inferred from a price
  jump).
- `factor`: for split and bonus, the multiplier for prices **before** the ex-date (new face value
  over old; bonus a:b is b / (a + b)). Null for dividends. `amount`: rupees per share.
- `as_of`: the first day the row is knowable. The CSVs carry no announcement date, so it is the
  ex-date, the one day we can show the market knew (a later date is never wrong, an earlier one
  could leak).
- `status`: `applied` (parsed from a source row, used for adjustment), `inferred` (a clean-ratio
  price jump with no action; reported, never applied), `rejected` (parsed but unusable, with
  the reason; never applied) or `listed` (a demerger: NSE names the ex-date and no factor, so
  nothing is adjusted and `adjusted_prices` only marks where the series breaks).

Never guess: purposes that cannot be parsed are counted and reported, not dropped. Rights,
demergers, buy-backs and mergers are not modelled and are counted by category (a demerger also
gives a `listed` row, so that features do not read a return across it).

`read_actions` returns only rows with `ex_date` before the holdout start; `write_actions` (the
build) stores them all. `read_actions` refuses a table without this version's mark
(`TABLE_FORMAT`): one written before demerger rows existed would build features that look right.

Point in time: `adjusted_prices(prices, actions, asof)` uses only applied actions with
`ex_date <= asof` and `as_of <= asof`, and only price rows with `date <= asof`. Adjustment is
multiplicative with ex-date semantics: the factor applies to prices strictly before the ex-date.
Dividends are a separate total-return factor (`tr_factor`); they never touch `adj_close`.

Which company an action belongs to: NSE files every action under the company's latest symbol, so
an action dated before a rename carries a symbol the prices of that day do not. Each action is
keyed by the security that owns its filed symbol in the whole security master (all spells, also
renames dated after `asof`); the prices stay keyed by the spells known at `asof`. The rename is a
fixed fact about which company an action belongs to, not a price. A symbol that two companies have
held is matched by day, then by the plain symbol.

Holdout-period INFORMATION (no price data): the CSV face value is today's, so a percent dividend
before 2025 is rebased with the splits dated 2025 or later, and the rename mapping above includes
2025-2026 renames. Both are facts about corporate structure, stated here for the owner.

UNVERIFIED: a dividend on the same ex-date as a bonus (`dividend_on_bonus_exdate` in the build
report). `_dividend_factors` uses the unadjusted pre-ex close, correct only if the dividend is per
pre-bonus share; the data cannot tell (too few, too noisy), so those rows stay `applied` and are
counted. Dividends parsed from only part of their text are counted in `dividend_partial`.

Research code may not import the ingestion modules (tests/test_holdout.py), so the security-master
history is read by the caller and passed in as a frame, and nothing here reads prices itself.
"""

import math
import re
from bisect import bisect_left
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import polars as pl

from qp.validation.guard import research_end
from qp.validation.holdout import HoldoutError

ACTION_SCHEMA: dict[str, Any] = {
    "symbol": pl.String,
    "company": pl.String,
    "series": pl.String,
    "kind": pl.String,
    "ex_date": pl.Date,
    "factor": pl.Float64,
    "amount": pl.Float64,
    "ratio": pl.String,
    "as_of": pl.Date,
    "source": pl.String,
    "status": pl.String,
    "reason": pl.String,
    "purpose": pl.String,
}
TABLE_NAME = "corporate_actions.parquet"
APPLIED = "applied"
INFERRED = "inferred"
REJECTED = "rejected"
LISTED = "listed"
DEMERGER = "demerger"
DEMERGER_WORD = re.compile(r"de[\s-]?merger|demeger")  # also "Rights/Demerger", which counts once
DEMERGER_SERIES = ("EQ", "BE", "BZ")  # the share's rows: a bond's ex-date can differ (IDFC 2015)
FACTOR_KINDS = ("split", "bonus")
# kept in the parquet's metadata, so that a table an older build wrote is not taken for this one
FORMAT_KEY = "qp_actions_format"
TABLE_FORMAT = "2"  # 2: demerger rows
RAW_FOLDER = ("raw", "corporate_actions", "equity")
RECORDED_FILE = Path(__file__).with_name("corporate_actions_recorded.csv")
RECORDED_TOLERANCE = 0.05  # how far the ex-date price move may be from a recorded factor
RECORDED_WINDOW_DAYS = 10  # about a week of sessions: one event, however NSE dates it
# the reason on an NSE row that gives way to a recorded one (`confirm_recorded`)
MISDATED = "misdated: the stored prices show this factor on the recorded ex-date, not on this one"
NUMBER = r"(\d+(?:\.\d+)?)"
TWO_FACE_VALUES = 2


class ActionsError(Exception):
    """The corporate-action table cannot be built or read."""


@dataclass(frozen=True)
class ParsedAction:
    kind: str
    status: str
    factor: float | None = None
    amount: float | None = None
    ratio: str = ""
    reason: str = ""
    percent: float | None = None  # dividends written as a percent of the face value


@dataclass
class ParseResult:
    actions: list[ParsedAction] = field(default_factory=list)
    unparsed_dividend: bool = False
    dividend_partial: bool = False
    not_modelled: str | None = None
    demerger: bool = False


BONUS = re.compile(
    r"\bbon(?:us)?(?![a-z])(?:\s+issue)?(?:\s+shares)?(?:\s+in\s+the\s+ratio\s+of)?[\s-]*"
    r"(ncrps?|debentures?|deb|preference(?:\s+shares)?|dvr)?[\s-]*(\d+)\s*:\s*(\d+)"
)
SPLIT_WORD = re.compile(r"\b(?:split|splt|spl|sub-?\s?division|consolidation|fv(?![a-z]))")
STRONG_SPLIT_WORD = re.compile(r"\b(?:split|sub-?\s?division|consolidation)")
FV_SPL = re.compile(r"\bfv\s*-?\s*spl")  # "Sch-Fv Spl-Int Div-80%": a face value split, no ratio
SPLIT_RATIO = re.compile(
    rf"(?:rs|re)?\.?\s*{NUMBER}\s*(?:/-|/|-)?\s*(?:per(?:\s+(?:equity\s+)?share)?\s*)?(?:each\s*)?"
    rf"(?:to\s*(?:face\s+value\s+)?(?:rs|re)?\.?\s*|(?<=[-/])\s*(?:rs|re)\.?\s*){NUMBER}"
)
RUPEES = re.compile(r"\b(?:rs|re)\.?\s*(\d+(?:\.\d+)?|\.\d+)")
PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*%")
BARE = re.compile(r"(?<![\d.:])(\d+(?:\.\d+)?)(?![\d:])")
LIKE_PART = re.compile(
    r"^\W*(?:fin\w*|fn\b|int\w*|spl\w*|sp\b|special|interim|final|f\b|div\w*|ad\b|add\w*"
    r"|gld|gol\w*|jub\w*|silver|one\s*time|first|second|third)"
)
# a '+' part that carries money but is plainly something else than a dividend
OTHER_PART = re.compile(
    r"bon(?:us)?\b|right|split|splt|sub-?\s?division|consolidation|face\s*value|\bfv\b|buy"
    r"|demerger|scheme|capital|record|book|\bbc\b|\bagm\b|annual|general"
)
FACE_VALUE_TEXT = re.compile(
    r"(?:fv|face\s*value|from|prem\w*|prm|(?:share|shares|sh)(?:\s+of)?)\W*$"
)
DIVIDEND_WORD = re.compile(r"div(?!ision)\w*|distribution")
DIVIDEND_AMOUNT = re.compile(
    rf"(?:div(?!ision)\w*|distribution)\W*?(?:of\s+)?(?:rs|re)\.?\s*{NUMBER}"
)
DIVIDEND_PERCENT = re.compile(rf"div(?!ision)\w*\W*?{NUMBER}\s*%")
CATEGORIES = (
    ("rights", re.compile(r"right")),
    ("demerger", re.compile(r"demerger")),
    ("buyback", re.compile(r"buy\s*-?back")),
    ("capital_reduction", re.compile(r"capital reduction")),
    ("scheme", re.compile(r"scheme|sch of|amalgamation|merger")),
)


def _ratio_text(a: float, b: float) -> str:
    return f"{a:g}:{b:g}"


def _parse_bonus(text: str) -> ParsedAction | None:
    if not re.search(r"\bbon(?:us)?(?![a-z])", text):
        return None
    match = BONUS.search(text)
    if match is None:
        return ParsedAction("bonus", REJECTED, reason="bonus with no a:b ratio (not equity?)")
    share_class, a, b = match.group(1), int(match.group(2)), int(match.group(3))
    ratio = f"{a}:{b}"
    if share_class:
        return ParsedAction("bonus", REJECTED, ratio=ratio, reason=f"bonus of {share_class}")
    if a <= 0 or b <= 0:
        return ParsedAction("bonus", REJECTED, ratio=ratio, reason="bonus ratio not positive")
    return ParsedAction("bonus", APPLIED, factor=b / (a + b), ratio=ratio)


def _split_problem(old: float, new: float, text: str) -> str:
    if old <= 0 or new <= 0 or old == new:
        return "face value does not change"
    if "reduction" in text:
        return "capital reduction as well"
    if new > old and "consolidation" not in text:
        return "split that raises face value"
    return ""


Span = tuple[int, int]


def _parse_split(text: str, used: list[Span]) -> tuple[ParsedAction | None, Span | None]:
    """The split action (or None) and the text span of its ratio. `used` are the spans the
    dividend parse consumed: two other rupee figures after a split word that no dividend explains
    are two face values with no ratio, rejected and counted rather than dropped."""
    trigger = SPLIT_WORD.search(text)
    if trigger is None:
        return None, None
    match = SPLIT_RATIO.search(text, trigger.start())
    if match is None:
        if STRONG_SPLIT_WORD.search(text) or FV_SPL.search(text):
            return ParsedAction("split", REJECTED, reason="split with no from/to face value"), None
        figures = [
            m
            for m in RUPEES.finditer(text, trigger.start())
            if not any(a <= m.start() < b for a, b in used)
        ]
        if len(figures) >= TWO_FACE_VALUES:
            return (
                ParsedAction("split", REJECTED, reason="two face values but no readable ratio"),
                None,
            )
        return None, None  # "Spl-50%" is a special dividend; a bare "Fv Rs 10" states a face value
    old, new = float(match.group(1)), float(match.group(2))
    ratio = f"{old:g}->{new:g}"
    problem = _split_problem(old, new, text)
    if problem:
        return ParsedAction("split", REJECTED, ratio=ratio, reason=problem), match.span()
    return ParsedAction("split", APPLIED, factor=new / old, ratio=ratio), match.span()


def _part_value(segment: str) -> tuple[str, float] | None:
    """The one figure of an additive dividend part: ('r' rupees, 'p' percent, 'b' bare number)."""
    rupees = [float(m.group(1)) for m in RUPEES.finditer(segment)]
    percents = [float(m.group(1)) for m in PERCENT.finditer(segment)]
    if len(rupees) + len(percents) == 1:
        return ("r", rupees[0]) if rupees else ("p", percents[0])
    if rupees or percents:
        return None
    bare = [float(m.group(1)) for m in BARE.finditer(segment)]
    return ("b", bare[0]) if len(bare) == 1 else None


def _additive_parts(text: str) -> tuple[list[tuple[str, float]], list[Span], bool] | None:
    """'Div-Rs.15 + Spl-Rs.20': the parts, their spans and whether any part was unreadable or the
    units clash (rupees with percent). None when the text has no '+' dividend structure."""
    first = DIVIDEND_WORD.search(text)
    if first is None or "+" not in text[first.start() :]:
        return None
    parts: list[tuple[str, float]] = []
    spans: list[Span] = []
    partial = False
    pos = 0
    for index, whole in enumerate(text.split("+")):
        start, pos = pos, pos + len(whole) + 1
        segment = whole
        if index == 0:
            offset = max(first.start() - start, 0)
            segment, start = whole[offset:], start + offset
            if DIVIDEND_WORD.search(segment) is None:
                continue
        elif LIKE_PART.match(whole) is None:
            # "+ bonus 1:1" is not a dividend part; a money figure in an unknown part is not silent
            if (RUPEES.search(whole) or PERCENT.search(whole)) and not OTHER_PART.search(whole):
                partial = True
            continue
        value = _part_value(segment)
        spans.append((start, start + len(segment)))
        if value is None:
            partial = True
        else:
            parts.append(value)
    if not parts:
        return None
    units = {unit for unit, _ in parts}
    if "p" in units and units != {"p"}:
        partial = True  # rupees or a bare number beside a percent: the unit is ambiguous
        keep = parts[0][0] if parts[0][0] != "b" else "p"
        parts = [(u, v) for u, v in parts if u == keep or (keep == "r" and u == "b")]
    return parts, spans, partial


def _parse_dividend(
    text: str, face_value: float | None, ratio_span: Span | None
) -> tuple[ParsedAction | None, bool, bool, list[Span]]:
    """The dividend action (or None), whether a dividend was named but not parsed, whether only
    part of the dividend text was read, and the spans consumed.

    `face_value` is the face value on the ex-date; it only matters for a percent dividend."""
    if DIVIDEND_WORD.search(text) is None:
        return None, False, False, []
    amounts = [float(m.group(1)) for m in DIVIDEND_AMOUNT.finditer(text)]
    percents = [float(m.group(1)) for m in DIVIDEND_PERCENT.finditer(text)]
    used = [m.span() for m in DIVIDEND_AMOUNT.finditer(text)]
    used += [m.span() for m in DIVIDEND_PERCENT.finditer(text)]
    partial = False
    additive = _additive_parts(text)
    if additive is not None:
        parts, used, partial = additive
        amounts = [v for u, v in parts if u in ("r", "b")]
        percents = [v for u, v in parts if u == "p"]
        if percents and amounts:
            amounts = []  # a percent and rupees together: only the percent parts are kept
    else:
        spare = [
            m
            for m in [*RUPEES.finditer(text), *PERCENT.finditer(text)]
            if not any(a <= m.start() < b for a, b in used)
            and not (ratio_span and ratio_span[0] <= m.start() < ratio_span[1])
            and not FACE_VALUE_TEXT.search(text[: m.start()])
            and not (text[m.start() - 1 : m.start()] == "(" and text[m.end() :].lstrip()[:1] == ")")
        ]
        # a REIT / InvIT "Distribution - Rs 3 Consisting Of ..." states the total, its parts are a
        # breakdown; "Dividend - Rs 1 Per Unit/Interest - Rs 2 Per Unit" lists the dividend beside
        # interest and capital repayments, which are not dividends. A "(18%)" beside "Rs 1.80" only
        # restates it.
        partial = bool(spare) and "distribution" not in text and "unit" not in text
    from_percent = bool(percents) and not amounts
    if from_percent:
        if face_value is None or face_value <= 0:
            return None, True, False, used
        amounts = [p / 100.0 * face_value for p in percents]
    total = sum(amounts)
    if not amounts or total <= 0:
        return None, True, False, used
    percent = sum(percents) if from_percent else None
    reason = "only part of the dividend text was read" if partial else ""
    action = ParsedAction(
        "dividend", APPLIED, amount=total, ratio=f"Rs {total:g}", reason=reason, percent=percent
    )
    return action, False, partial, used


def parse_purpose(purpose: str, face_value: float | None) -> ParseResult:
    """Every action the free-text purpose of one NSE row names; what it cannot read is flagged."""
    text = " ".join(purpose.lower().split())
    result = ParseResult()
    # the dividend is parsed first only to learn which rupee figures it explains
    _, _, _, used = _parse_dividend(text, face_value, None)
    split, ratio_span = _parse_split(text, used)
    dividend, unparsed, partial, _ = _parse_dividend(text, face_value, ratio_span)
    for parsed in (split, _parse_bonus(text)):
        if parsed is not None:
            result.actions.append(parsed)
    if dividend is not None:
        result.actions.append(dividend)
    result.unparsed_dividend = unparsed
    result.dividend_partial = partial
    result.demerger = DEMERGER_WORD.search(text) is not None
    for name, pattern in CATEGORIES:
        if pattern.search(text):
            result.not_modelled = name
            break
    return result


def read_nse_files(data_dir: Path) -> pl.DataFrame:
    """The filed NSE corporate-action CSVs as one frame (one row per CSV row)."""
    folder = data_dir.joinpath(*RAW_FOLDER)
    files = sorted(folder.glob("*.csv"))
    if not files:
        raise ActionsError(f"no corporate_actions CSV files in {folder}")
    frames = []
    for file in files:
        frame = pl.read_csv(file, infer_schema_length=0, encoding="utf8-lossy")
        frame = frame.rename({name: name.strip().lstrip("\ufeff") for name in frame.columns})
        missing = {"SYMBOL", "SERIES", "PURPOSE", "FACE VALUE", "EX-DATE"} - set(frame.columns)
        if missing:
            raise ActionsError(f"{file.name}: missing columns {sorted(missing)}")
        frames.append(
            frame.select(
                pl.col("SYMBOL").str.strip_chars().alias("symbol"),
                (pl.col("COMPANY NAME") if "COMPANY NAME" in frame.columns else pl.lit(""))
                .cast(pl.String)
                .alias("company"),
                pl.col("SERIES").str.strip_chars().alias("series"),
                pl.col("PURPOSE").fill_null("").alias("purpose"),
                pl.col("FACE VALUE").cast(pl.Float64, strict=False).alias("face_value"),
                pl.col("EX-DATE")
                .str.strip_chars()
                .str.to_date("%d-%b-%Y", strict=False)
                .alias("ex_date"),
                pl.lit(file.name).alias("source"),
            )
        )
    raw = pl.concat(frames)
    bad = raw.filter(pl.col("ex_date").is_null())
    if not bad.is_empty():
        raise ActionsError(f"{bad.height} rows have an unreadable EX-DATE, first: {bad.row(0)}")
    return raw


def read_recorded(path: Path = RECORDED_FILE) -> pl.DataFrame:
    """The hand-recorded actions in the shape of `read_nse_files`, so one parser reads both."""
    frame = pl.read_csv(path, infer_schema=False, comment_prefix="#")
    return frame.select(
        "symbol",
        pl.lit("").alias("company"),
        pl.lit("EQ").alias("series"),
        "purpose",
        pl.lit(None, pl.Float64).alias("face_value"),
        pl.col("ex_date").str.to_date("%Y-%m-%d"),
        pl.lit(path.name).alias("source"),
    )


def _closes(ordered: pl.DataFrame, symbol: str) -> tuple[list[date], list[float]]:
    """One close per day of `symbol`, oldest first. `ordered` has the EQ rows first."""
    days = (
        ordered.filter((pl.col("symbol") == symbol) & pl.col("close").is_not_null())
        .unique(subset="date", keep="first", maintain_order=True)
        .sort("date")
    )
    return days["date"].to_list(), days["close"].to_list()


def _shows(days: list[date], closes: list[float], ex: date, factor: float) -> bool:
    """Whether the first close on or after `ex` over the last one before it is `factor`: what
    applying a factor from `ex` needs to be true."""
    at = bisect_left(days, ex)
    return 0 < at < len(days) and math.isclose(
        closes[at] / closes[at - 1], factor, rel_tol=RECORDED_TOLERANCE
    )


def _misdated(
    near: list[dict[str, Any]], factor: float, days: list[date], closes: list[float]
) -> bool:
    """Whether every split or bonus near a recorded one (which the prices show) is that same event
    on a wrong date: they are NSE rows, those of each date multiply to the recorded factor, and the
    prices do not show it at that date."""
    per_day: dict[date, float] = {}
    for row in near:
        if row["source"] == RECORDED_FILE.name:
            return False
        per_day[row["ex_date"]] = per_day.get(row["ex_date"], 1.0) * row["factor"]
    return all(
        math.isclose(product, factor, rel_tol=1e-6) and not _shows(days, closes, ex, product)
        for ex, product in per_day.items()
    )


def confirm_recorded(
    table: pl.DataFrame, prices: pl.DataFrame | None, history: pl.DataFrame | None = None
) -> pl.DataFrame:
    """A recorded row is a hand transcription: the stored prices must show it, and it must stand
    alone.

    An applied row from `RECORDED_FILE` is rejected unless the close on its ex-date over the close
    before it is within `RECORDED_TOLERANCE` of its factor (a dividend has no factor, so it cannot
    be recorded this way). It is also rejected when the same security has another applied split or
    bonus within `RECORDED_WINDOW_DAYS`: NSE may date or word the same event differently, and it
    must not count twice. The exception (`_misdated`): where those are NSE rows with the same
    factor that the prices do not show on their dates, they are rejected (`MISDATED`) and the
    recorded row stays. Rows on a symbol `prices` does not hold, and all recorded rows when there
    are no prices, are left out. Other NSE rows are not checked against prices. Uses no price
    after the later of the two ex-dates (or the first trade after it).
    """
    held = set() if prices is None else set(prices["symbol"].unique().to_list())
    out = table.filter((pl.col("source") != RECORDED_FILE.name) | pl.col("symbol").is_in(held))
    if prices is None or out.is_empty():
        return out
    ordered = prices.sort(pl.col("series") != "EQ", maintain_order=True)
    owners = _spells(history, NO_DATE) if history is not None else None
    keys = _keyed(out.with_row_index("_row"), "ex_date", owners).sort("_row")["_key"].to_list()
    rows = out.to_dicts()
    factors = [
        (i, keys[i], row["ex_date"])
        for i, row in enumerate(rows)
        if row["status"] == APPLIED and row["kind"] in FACTOR_KINDS
    ]
    statuses, reasons = out["status"].to_list(), out["reason"].to_list()
    for i, row in enumerate(rows):
        if row["source"] != RECORDED_FILE.name or row["status"] != APPLIED:
            continue
        days, closes = _closes(ordered, row["symbol"])
        ex, factor = row["ex_date"], row["factor"]
        # a close on the day itself, not only after it
        shown = factor is not None and ex in days and _shows(days, closes, ex, factor)
        if not shown:
            statuses[i] = REJECTED
            reasons[i] = "recorded action not shown by the stored prices on its ex-date"
            continue
        near = [
            j
            for j, key, other in factors
            if j != i and key == keys[i] and abs((other - ex).days) <= RECORDED_WINDOW_DAYS
        ]
        if not near:
            continue
        if _misdated([rows[j] for j in near], factor, days, closes):
            for j in near:
                statuses[j], reasons[j] = REJECTED, MISDATED
        else:
            statuses[i] = REJECTED
            reasons[i] = "another applied split or bonus of this security is within days of it"
    return out.with_columns(
        pl.Series("status", statuses, dtype=pl.String),
        pl.Series("reason", reasons, dtype=pl.String),
    )


@dataclass(frozen=True)
class Built:
    frame: pl.DataFrame
    report: dict[str, Any]


HELPERS: dict[str, Any] = {"_percent": pl.Float64, "_fv": pl.Float64, "_same_row": pl.Boolean}
NO_DATE = date(9999, 12, 31)


def _ambiguous_base(
    ex: date,
    same_row: bool,
    applied: list[tuple[date, float]],
    unusable: list[date],
    moved: bool,
) -> str:
    """Why the face value on `ex` cannot be known, or an empty string when it can."""
    if same_row:
        return "percent dividend in the same row as a split: face value base is ambiguous"
    if moved or any(d == ex for d, _ in applied) or ex in unusable:
        return "percent dividend on a split's ex-date: face value base is ambiguous"
    if any(d > ex for d in unusable):
        return "percent dividend before a split with no usable ratio: face value unknown"
    return ""


def _latest_symbols(history: pl.DataFrame | None) -> dict[str, str]:
    """The symbol each security holds last (a delisted security keeps its final one)."""
    if history is None or history.is_empty():
        return {}
    last = history.sort("valid_from").group_by("security_id", maintain_order=True).last()
    return dict(zip(last["security_id"], last["symbol"], strict=True))


def _reference_face_values(
    frame: pl.DataFrame, keys: list[str], latest: dict[str, str]
) -> dict[str, float]:
    """Per security, the CSV face value on its newest row filed under its latest symbol; when no
    row is filed under the latest symbol, on its newest row of any symbol."""
    newest: dict[str, tuple[date, float]] = {}
    fallback: dict[str, tuple[date, float]] = {}
    for key, symbol, ex, face_value in zip(
        keys, frame["symbol"], frame["ex_date"], frame["_fv"], strict=True
    ):
        if face_value is None:
            continue
        target = newest if latest.get(key) == symbol else fallback
        if key not in target or ex >= target[key][0]:
            target[key] = (ex, face_value)
    return {key: fv for key, (_, fv) in {**fallback, **newest}.items()}


def _rebase_percent_dividends(
    frame: pl.DataFrame, history: pl.DataFrame | None
) -> tuple[pl.DataFrame, int, int]:
    """Turn each percent dividend into rupees at the face value of its own ex-date.

    The CSV `FACE VALUE` column is today's, so the face value then is today's divided by the
    factors of the splits applied after the ex-date (a bonus leaves it alone; a consolidation
    works the other way). A dividend whose base is unknowable is rejected, not guessed: one in
    the same CSV row as a split, one on a split's ex-date, or one before a split with no usable
    ratio. Returns the frame, the number rebased to another face value and the number rejected.

    The CSV face value is today's only for rows NSE filed under the company's latest symbol; a row
    left under an OLD symbol carries the face value then. So a percent dividend whose CSV face
    value differs from the one on the newest latest-symbol row (or that has none to compare with,
    being filed under an old symbol) is rejected as ambiguous, not rebased.
    """
    if frame.is_empty():
        return frame, 0, 0
    spells = _spells(history, NO_DATE) if history is not None else None
    keyed = _keyed(frame.with_row_index("_row"), "ex_date", spells)
    keys, ex_dates = keyed["_key"].to_list(), keyed["ex_date"].to_list()
    applied: dict[str, list[tuple[date, float]]] = {}
    unusable: dict[str, list[date]] = {}
    for i, (kind, status, factor) in enumerate(
        zip(frame["kind"], frame["status"], frame["factor"], strict=True)
    ):
        if kind != "split" or frame["reason"][i] == MISDATED:
            continue  # a misdated row is not a split of unknown ratio: the recorded row counts it
        if status == APPLIED and factor is not None:
            applied.setdefault(keys[i], []).append((ex_dates[i], factor))
        elif status == REJECTED and frame["source"][i] != RECORDED_FILE.name:
            # a rejected recorded row is our own transcription, not evidence of a split
            unusable.setdefault(keys[i], []).append(ex_dates[i])
    # where NSE put a split the recorded file dates better: a percent there stays ambiguous
    moved = {
        (keys[i], ex_dates[i])
        for i, (kind, reason) in enumerate(zip(frame["kind"], frame["reason"], strict=True))
        if kind == "split" and reason == MISDATED
    }
    latest = _latest_symbols(history)
    reference = _reference_face_values(frame, keys, latest)
    statuses, reasons = frame["status"].to_list(), frame["reason"].to_list()
    amounts = frame["amount"].to_list()
    rebased = rejected = 0
    for i, (percent, face_value, same_row) in enumerate(
        zip(frame["_percent"], frame["_fv"], frame["_same_row"], strict=True)
    ):
        if percent is None or statuses[i] != APPLIED:
            continue
        ex, key = ex_dates[i], keys[i]
        problem = _ambiguous_base(
            ex, same_row, applied.get(key, []), unusable.get(key, []), (key, ex) in moved
        )
        if not problem and key in latest:
            known = reference.get(key)
            if known is not None and not math.isclose(face_value, known):
                problem = (
                    "percent dividend with a face value that is not today's (filed under an "
                    "earlier symbol or differing from the latest symbol's): face value base "
                    "is ambiguous"
                )
        if problem:
            statuses[i], reasons[i], amounts[i] = REJECTED, problem, None
            rejected += 1
            continue
        later = 1.0
        for d, factor in applied.get(key, []):
            if d > ex:
                later *= factor
        face_then = face_value / later
        rebased += not math.isclose(face_then, face_value)
        amounts[i] = percent / 100.0 * face_then
    out = frame.with_columns(
        pl.Series("status", statuses, dtype=pl.String),
        pl.Series("reason", reasons, dtype=pl.String),
        pl.Series("amount", amounts, dtype=pl.Float64),
    )
    return out, rebased, rejected


def build_actions(
    raw: pl.DataFrame,
    history: pl.DataFrame | None = None,
    prices: pl.DataFrame | None = None,
) -> Built:
    """Parse every row, drop exact repeats (revised-purpose rows), reject conflicting rows.

    Percent dividends are converted at the face value on their ex-date (see
    `_rebase_percent_dividends`); `history` (the security master's symbol spells) lets a split
    filed under a company's later symbol count. Hand-recorded rows are built only as far as
    `prices` confirms them (`confirm_recorded`), before any dividend is rebased on them.
    """
    rows: list[dict[str, Any]] = []
    not_modelled: Counter[str] = Counter()
    unparsed_dividends = 0
    partial_dividends = 0
    ordered = raw.sort(pl.col("series") != "EQ", maintain_order=True)  # EQ rows win a tie
    for row in ordered.iter_rows(named=True):
        parsed = parse_purpose(row["purpose"], row["face_value"])
        unparsed_dividends += parsed.unparsed_dividend
        partial_dividends += parsed.dividend_partial
        if parsed.not_modelled:
            not_modelled[parsed.not_modelled] += 1
        demerger = parsed.demerger and row["series"] in DEMERGER_SERIES
        listed = [ParsedAction(DEMERGER, LISTED)] if demerger else []
        for action in [*parsed.actions, *listed]:
            rows.append(
                {
                    "symbol": row["symbol"],
                    "company": row["company"],
                    "series": row["series"],
                    "kind": action.kind,
                    "ex_date": row["ex_date"],
                    "factor": action.factor,
                    "amount": action.amount,
                    "ratio": action.ratio,
                    "as_of": row["ex_date"],
                    "source": row["source"],
                    "status": action.status,
                    "reason": action.reason,
                    "purpose": row["purpose"],
                    "_percent": action.percent,
                    "_fv": row["face_value"],
                    "_same_row": any(a.kind == "split" for a in parsed.actions),
                }
            )
    frame = pl.DataFrame(rows, schema={**ACTION_SCHEMA, **HELPERS})
    before = frame.height
    frame = frame.unique(
        subset=["symbol", "ex_date", "kind", "factor", "amount", "status", "reason"],
        keep="first",
        maintain_order=True,
    )
    duplicates = before - frame.height
    group = ["symbol", "ex_date", "kind"]
    applied_count = (
        frame.select([*group, "status"])
        .with_columns((pl.col("status") == APPLIED).cast(pl.Int64).alias("a"))
        .with_columns(pl.col("a").sum().over(group).alias("n_applied"))["n_applied"]
    )
    conflicting = (frame["status"] == APPLIED) & (applied_count > 1)
    frame = frame.with_columns(
        pl.when(conflicting).then(pl.lit(REJECTED)).otherwise(pl.col("status")).alias("status"),
        pl.when(conflicting)
        .then(pl.lit("conflicting rows for the same symbol, ex-date and kind"))
        .otherwise(pl.col("reason"))
        .alias("reason"),
    )
    frame = confirm_recorded(frame, prices, history)
    frame, rebased, rejected_dividends = _rebase_percent_dividends(frame, history)
    frame = frame.drop(list(HELPERS))
    bonus_days = frame.filter((pl.col("kind") == "bonus") & (pl.col("status") == APPLIED)).select(
        "symbol", "ex_date"
    )
    on_bonus = frame.filter((pl.col("kind") == "dividend") & (pl.col("status") == APPLIED)).join(
        bonus_days, on=["symbol", "ex_date"], how="semi"
    )
    report = {
        "rows_read": raw.height,
        "actions": frame.height,
        "duplicates_removed": duplicates,
        "conflicts": int(conflicting.sum()),
        "dividend_unparsed": unparsed_dividends,
        "dividend_partial": partial_dividends,
        "dividend_on_bonus_exdate": on_bonus.height,
        "dividend_percent_rebased_to_ex_date_face_value": rebased,
        "dividend_rejected_face_value": rejected_dividends,
        "nse_rows_rejected_as_misdated": frame.filter(pl.col("reason") == MISDATED).height,
        "not_modelled": dict(not_modelled),
        "by_kind_status": {
            f"{r['kind']}/{r['status']}": r["n"]
            for r in frame.group_by("kind", "status").agg(pl.len().alias("n")).iter_rows(named=True)
        },
    }
    return Built(frame.sort("ex_date", "symbol", "kind"), report)


def write_actions(frame: pl.DataFrame, data_dir: Path) -> Path:
    file = data_dir / "reference" / TABLE_NAME
    file.parent.mkdir(parents=True, exist_ok=True)
    frame.write_parquet(file, metadata={FORMAT_KEY: TABLE_FORMAT})
    return file


def ex_dates(actions: pl.DataFrame, history: pl.DataFrame | None) -> frozenset[tuple[str, date]]:
    """(security, ex-date) and (symbol, ex-date) of every announced action, keyed as
    `adjusted_prices` keys prices, so a renamed company is found under its old name. An inferred
    row is left out: its date is read off the prices afterwards, so no order could have known to
    skip it."""
    announced = actions.filter(pl.col("status") != INFERRED)
    keyed = _keyed(announced, "ex_date", None if history is None else _spells(history, NO_DATE))
    return frozenset(
        pair
        for key, symbol, day in keyed.select("_key", "symbol", "ex_date").iter_rows()
        for pair in ((key, day), (symbol, day))
    )


def read_actions(data_dir: Path) -> pl.DataFrame:
    """The table for research callers: rows with `ex_date` before `holdout.start` only (CLAUDE.md
    rule 5). The build (`write_actions`) keeps every row in the parquet; this reader is the
    filter, so nothing from the locked holdout reaches research code."""
    file = data_dir / "reference" / TABLE_NAME
    if not file.exists():
        raise ActionsError(f"no {TABLE_NAME} in {file.parent}: run `qp data actions`")
    if pl.read_parquet_metadata(file).get(FORMAT_KEY) != TABLE_FORMAT:
        raise ActionsError(
            f"{file} was written by another version of the code (it may lack the demerger rows): "
            "run `qp data actions` first, then `qp features build`"
        )
    try:
        cutoff = research_end()
    except HoldoutError as error:
        raise ActionsError(f"cannot read the holdout start: {error}") from error
    return pl.read_parquet(file).filter(pl.col("ex_date") < cutoff)


# ------------------------------------------------------------------ matching


def _ids(history: pl.DataFrame | None, symbols: Iterable[str]) -> dict[str, set[str]]:
    wanted = set(symbols)
    if history is None:
        return {s: set() for s in wanted}
    out: dict[str, set[str]] = {s: set() for s in wanted}
    for symbol, sid in history.select("symbol", "security_id").unique().iter_rows():
        if symbol in out:
            out[symbol].add(sid)
    return out


def unmatched_actions(
    actions: pl.DataFrame,
    traded: Iterable[str],
    history: pl.DataFrame | None,
    cutoff: date,
) -> pl.DataFrame:
    """Actions before `cutoff` whose symbol (or, through the security master, any other spelling
    of the same company) never traded in the price store."""
    traded_set = set(traded)
    due = actions.filter(pl.col("ex_date") < cutoff)
    symbols = set(due["symbol"].to_list())
    link = _ids(history, symbols | traded_set)
    traded_ids = set().union(*(link[s] for s in traded_set)) if traded_set else set()
    missing = {s for s in symbols if s not in traded_set and not (link[s] & traded_ids)}
    return due.filter(pl.col("symbol").is_in(missing))


# ---------------------------------------------------------------- adjustment


def _spells(history: pl.DataFrame, asof: date) -> pl.DataFrame:
    """Symbol spells as known at the close of `asof` (the rule of `security_master.history_as_of`,
    restated: research code may not import the ingestion modules)."""
    return (
        history.filter(pl.col("as_of") <= asof)
        .with_columns(
            pl.when(pl.col("valid_to") >= asof)
            .then(None)
            .otherwise(pl.col("valid_to"))
            .alias("valid_to")
        )
        .select("security_id", "symbol", "valid_from", "valid_to")
    )


def _keyed(frame: pl.DataFrame, date_col: str, spells: pl.DataFrame | None) -> pl.DataFrame:
    """Add `_key`: the security a row belongs to, else the symbol itself.

    1. If exactly one spell claims the symbol on that day, that security.
    2. Otherwise, if the symbol belongs to exactly one security in all the spells known, that
       security. NSE files every action under the company's LATEST symbol, so an action dated
       before the company took that symbol (a rename) would otherwise never meet the prices of
       that period, which sit under the old symbol. Which company a symbol belongs to is a fixed
       fact about the company, not a price. The rename is used from whatever `spells` the caller
       passes: prices get the spells known at `asof`, but ACTIONS get the whole master
       (`_prepared`: `_spells(history, NO_DATE)`), so a rename dated after `asof` (even 2025-26)
       still routes an older action to its company. That only routes; it never adds a price
       (verified by the PR #30 review). A symbol that more than one company has held (reuse)
       is NOT mapped here: it stays by day (rule 1) or by the plain symbol.
    """
    if spells is None or frame.is_empty():
        return frame.with_columns(pl.col("symbol").alias("_key"))
    pairs = frame.select("symbol", date_col).unique()
    joined = pairs.join(spells, on="symbol", how="inner").filter(
        (pl.col("valid_from") <= pl.col(date_col))
        & (pl.col("valid_to").is_null() | (pl.col("valid_to") >= pl.col(date_col)))
    )
    per = (
        joined.group_by("symbol", date_col)
        .agg(
            pl.col("security_id").n_unique().alias("n"), pl.col("security_id").first().alias("sid")
        )
        .with_columns(pl.when(pl.col("n") == 1).then(pl.col("sid")).otherwise(None).alias("sid"))
        .select("symbol", date_col, "sid")
    )
    owner = (
        spells.group_by("symbol")
        .agg(pl.col("security_id").n_unique().alias("n"), pl.col("security_id").first().alias("o"))
        .filter(pl.col("n") == 1)
        .select("symbol", "o")
    )
    return (
        frame.join(per, on=["symbol", date_col], how="left")
        .join(owner, on="symbol", how="left")
        .with_columns(pl.coalesce("sid", "o", "symbol").alias("_key"))
        .drop("sid", "o")
    )


def _future_product(events: pl.DataFrame, value: str) -> pl.DataFrame:
    """Per key, the product of `value` over events on or after each event's date."""
    return (
        events.sort("_key", "ex_date", descending=[False, True])
        .with_columns(pl.col(value).cum_prod().over("_key").alias("_fut"))
        .select("_key", "ex_date", "_fut")
        .sort("ex_date")
    )


def _apply_future(px: pl.DataFrame, events: pl.DataFrame, value: str, out: str) -> pl.DataFrame:
    """Add `out` = product of `value` over events with ex_date strictly after the row's date."""
    if events.is_empty():
        return px.with_columns(pl.lit(1.0).alias(out))
    fut = _future_product(events, value)
    joined = px.sort("date").join_asof(
        fut,
        left_on="date",
        right_on="ex_date",
        by="_key",
        strategy="forward",
        allow_exact_matches=False,
        check_sortedness=False,
    )
    return joined.with_columns(pl.col("_fut").fill_null(1.0).alias(out)).drop("_fut", "ex_date")


def _usable(actions: pl.DataFrame, asof: date) -> pl.DataFrame:
    return actions.filter(
        (pl.col("status") == APPLIED) & (pl.col("ex_date") <= asof) & (pl.col("as_of") <= asof)
    )


def _dividend_factors(px: pl.DataFrame, divs: pl.DataFrame) -> pl.DataFrame:
    """Per dividend, `(P - D) / P` with P the close of the last earlier session; null if no P."""
    ref = (
        px.sort(pl.col("series") != "EQ", maintain_order=True)
        .unique(subset=["_key", "date"], keep="first")
        .select("_key", "date", pl.col("close").alias("_p"))
        .sort("date")
    )
    grouped = divs.group_by("_key", "ex_date").agg(pl.col("amount").sum()).sort("ex_date")
    joined = grouped.join_asof(
        ref,
        left_on="ex_date",
        right_on="date",
        by="_key",
        strategy="backward",
        allow_exact_matches=False,
        check_sortedness=False,
    )
    return joined.with_columns(
        pl.when((pl.col("_p") > pl.col("amount")) & (pl.col("amount") > 0))
        .then((pl.col("_p") - pl.col("amount")) / pl.col("_p"))
        .otherwise(None)
        .alias("dfac")
    ).select("_key", "ex_date", "dfac")


def _prepared(
    prices: pl.DataFrame, actions: pl.DataFrame, asof: date, history: pl.DataFrame | None
) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    spells = _spells(history, asof) if history is not None else None
    owners = _spells(history, NO_DATE) if history is not None else None
    px = _keyed(prices.filter(pl.col("date") <= asof), "date", spells).with_row_index("_i")
    acts = _usable(actions, asof)
    factors = _keyed(
        acts.filter(pl.col("kind").is_in(FACTOR_KINDS) & pl.col("factor").is_not_null()),
        "ex_date",
        owners,
    )
    divs = _keyed(
        acts.filter((pl.col("kind") == "dividend") & pl.col("amount").is_not_null()),
        "ex_date",
        owners,
    )
    return px, factors, divs


def _mark_breaks(
    px: pl.DataFrame, actions: pl.DataFrame, asof: date, history: pl.DataFrame | None
) -> pl.DataFrame:
    """Add `price_break` when a demerger is due: see `adjusted_prices`."""
    due = actions.filter(
        (pl.col("kind") == DEMERGER)
        & (pl.col("status") == LISTED)
        & (pl.col("ex_date") <= asof)
        & (pl.col("as_of") <= asof)
    )
    if due.is_empty():
        return px
    owners = _spells(history, NO_DATE) if history is not None else None
    first = (
        _keyed(due, "ex_date", owners)
        .select("_key", "ex_date")
        .sort("ex_date")
        .join_asof(
            px.select("_key", "date").unique().sort("date"),
            left_on="ex_date",
            right_on="date",
            by="_key",
            strategy="forward",
            check_sortedness=False,
        )
        .drop_nulls("date")
        .select("_key", "date", pl.lit(True).alias("price_break"))
        .unique()
    )
    return px.join(first, on=["_key", "date"], how="left").with_columns(
        pl.col("price_break").fill_null(False)
    )


def adjusted_prices(
    prices: pl.DataFrame,
    actions: pl.DataFrame,
    asof: date,
    history: pl.DataFrame | None = None,
    keep_key: bool = False,
) -> pl.DataFrame:
    """`prices` up to `asof`, with the factors a backtest standing at `asof` may use.

    Where a listed demerger is due, a `price_break` column is added: true on the company's first
    row from its ex-date. No price is changed for it.

    Adds `adj_factor` (splits and bonuses: price continuity), `adj_open/high/low/close`,
    `adj_volume` (volume divided by the factor), `tr_factor` (price factor times the dividend
    factor) and `tr_close`. Only applied actions with `ex_date <= asof` and `as_of <= asof` count;
    the factor applies to rows strictly before the ex-date. Rows keep their order. With `history`
    (the security master's symbol spells) a renamed company is one series. `keep_key` also returns
    that series' key as `security_key` (the security id, else the symbol): a company's rows under
    its old and new names share one key.

    Point in time ONLY when called with the backtest's own `asof` (the decision day). One call at
    a late `asof` divides every earlier price LEVEL by the splits that came later: returns are
    unaffected, but anything that reads levels (a price floor, a price band, `adj_volume`, a
    turnover in rupees) would then know the future. Re-call it for each decision day.
    """
    px, factors, divs = _prepared(prices, actions, asof, history)
    sb = factors.group_by("_key", "ex_date").agg(pl.col("factor").product().alias("f"))
    px = _apply_future(px, sb, "f", "adj_factor")
    if divs.is_empty():
        px = px.with_columns(pl.lit(1.0).alias("_div"))
    else:
        dividends = _dividend_factors(px, divs).drop_nulls("dfac")
        px = _apply_future(px, dividends, "dfac", "_div")
    scaled = [
        pl.col(name).cast(pl.Float64).mul(pl.col("adj_factor")).alias(f"adj_{name}")
        for name in ("open", "high", "low", "close")
        if name in px.columns
    ]
    px = _mark_breaks(px, actions, asof, history)
    out = px.sort("_i").with_columns(
        *scaled,
        (pl.col("volume").cast(pl.Float64) / pl.col("adj_factor")).alias("adj_volume"),
        (pl.col("adj_factor") * pl.col("_div")).alias("tr_factor"),
    )
    out = out.with_columns(
        (pl.col("close").cast(pl.Float64) * pl.col("tr_factor")).alias("tr_close")
    )
    if keep_key:
        out = out.with_columns(pl.col("_key").alias("security_key"))
    return out.drop("_i", "_key", "_div")


def skipped_dividends(
    prices: pl.DataFrame, actions: pl.DataFrame, asof: date, history: pl.DataFrame | None = None
) -> int:
    """Applied dividends due at `asof` that could not become a factor (no earlier price, or an
    amount not below it). Reported, never guessed."""
    px, _, divs = _prepared(prices, actions, asof, history)
    if divs.is_empty():
        return 0
    return int(_dividend_factors(px, divs)["dfac"].null_count())

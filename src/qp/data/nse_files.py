"""Fetch a short, named list of files from NSE's archives (ADR 0017).

One file at a time through `qp.data.nse_web`: paced, cached, budgeted. A file already held costs
no request, so running the same list again picks up where the last run stopped.
"""

import re
import shutil
import urllib.error
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from qp.data import nse_web
from qp.data.nse_web import ThrottledTransport, fetch, is_nse

ARCHIVE: Final = "https://nsearchives.nseindia.in/content"
OLD_BHAVCOPY: Final = re.compile(r"cm\d{2}([A-Z]{3})(\d{4})bhav\.csv\.zip")
UDIFF_BHAVCOPY: Final = re.compile(r"BhavCopy_NSE_CM_0_0_0_\d{8}_F_0000\.csv\.zip")


def url_for(entry: str) -> str:
    """A full NSE URL as it is, or the archive URL of a bhavcopy file name."""
    if entry.startswith("https://"):
        if not is_nse(entry):
            raise ValueError(f"not an NSE URL: {entry}")
        return entry
    if match := OLD_BHAVCOPY.fullmatch(entry):
        month, year = match.groups()
        return f"{ARCHIVE}/historical/EQUITIES/{year}/{month}/{entry}"
    if UDIFF_BHAVCOPY.fullmatch(entry):
        return f"{ARCHIVE}/cm/{entry}"
    raise ValueError(f"neither an NSE URL nor a bhavcopy file name: {entry!r}")


@dataclass
class Result:
    saved: list[Path] = field(default_factory=list)
    not_found: list[str] = field(default_factory=list)
    left: list[str] = field(default_factory=list)  # not tried: this run's budget was spent


def fetch_all(
    transport: ThrottledTransport, entries: Sequence[str], data_dir: Path, target: Path
) -> Result:
    """Copy each entry into `target`. A 404 is recorded and skipped; a refusal propagates and
    stops the whole list (ADR 0017 clause 6)."""
    urls = [url_for(entry) for entry in entries]  # reject a bad list before any request
    target.mkdir(parents=True, exist_ok=True)
    result = Result()
    for position, url in enumerate(urls):
        name = url.rsplit("/", 1)[-1]
        held = nse_web.cached(data_dir, name)
        if held is None and nse_web.requests_left() == 0:
            result.left = list(entries[position:])
            break
        try:
            held = held or fetch(transport, url, data_dir)
        except urllib.error.HTTPError as error:
            if error.code != 404:  # noqa: PLR2004
                raise
            result.not_found.append(url)
            continue
        result.saved.append(Path(shutil.copy2(held, target / name)))
    return result

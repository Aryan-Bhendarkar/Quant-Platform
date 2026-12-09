"""The step registry for the daily run (system spec §8).

A step with `run=None` is not built yet: it is skipped, and so is every step that needs it.
Later tickets replace `None` with the real function.
"""

import shutil
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import yaml

from qp.data.broker_jobs import CandleSource, daily_symbols, fetch_broker_sessions
from qp.data.calendar import IST
from qp.data.smartapi import (
    FINAL_AFTER,
    Credentials,
    SmartApiClient,
    SmartApiError,
    download_scrip_master,
)
from qp.data.update import MissingDataError, update_day

MIN_FREE_BYTES = 1_000_000_000
CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"

# Opens a candle source (used as a context manager) and returns it with the symbol-to-token map.
BrokerFactory = Callable[
    [], tuple[AbstractContextManager[CandleSource] | CandleSource, Mapping[str, str]]
]


class StepDeferred(Exception):  # noqa: N818 (a signal, not an error)
    """The step cannot run yet (e.g. the close is not final); the session stays pending and the
    run ends as "deferred", without an alert."""


@dataclass(frozen=True)
class Step:
    name: str
    run: Callable[[date], None] | None
    needs: tuple[str, ...] = ()


def allowed_etfs(config_dir: Path = CONFIG_DIR) -> list[str]:
    raw = yaml.safe_load((config_dir / "risk_limits.yaml").read_text(encoding="utf-8"))
    return [str(symbol) for symbol in raw["instruments"]["allowed_etfs"]]


def smartapi_broker(data_dir: Path) -> BrokerFactory:
    def open_source() -> tuple[SmartApiClient, Mapping[str, str]]:
        credentials = Credentials.from_env()  # first, so a missing setting costs no download
        tokens = download_scrip_master(data_dir, datetime.now(IST).date())
        return SmartApiClient(credentials), tokens

    return open_source


def default_steps(
    data_dir: Path,
    *,
    sessions_through: Callable[[date], Sequence[date]] | None = None,
    broker: BrokerFactory | None = None,
    etfs: Sequence[str] | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(IST),
) -> list[Step]:
    """`sessions_through(day)` gives `day` and every later completed session, so one SmartAPI
    request per symbol covers a whole catch-up."""

    def health_check(_: date) -> None:
        free = shutil.disk_usage(data_dir).free
        if free < MIN_FREE_BYTES:
            raise RuntimeError(f"only {free / 1e9:.1f} GB free on the data drive")

    def market_data(session: date) -> None:
        try:
            update_day(data_dir, session)
            return
        except MissingDataError as no_file:
            if broker is None or sessions_through is None:
                raise
            try:
                source, tokens = broker()
            except SmartApiError as error:
                raise MissingDataError(f"{no_file}; SmartAPI unavailable: {error}") from None
        symbols = daily_symbols(
            data_dir, etfs if etfs is not None else allowed_etfs(), on_or_before=session
        )
        sessions = list(sessions_through(session))
        if isinstance(source, AbstractContextManager):
            with source as api:
                report = fetch_broker_sessions(data_dir, api, tokens, symbols, sessions, now=now)
        else:
            report = fetch_broker_sessions(data_dir, source, tokens, symbols, sessions, now=now)
        if session in report.deferred:
            raise StepDeferred(
                f"no bhavcopy in the inbox and SmartAPI closes for {session} are taken only "
                f"after {FINAL_AFTER:%H:%M} IST"
            )

    return [
        Step("health_check", health_check),
        Step("market_data", market_data, needs=("health_check",)),
        Step("quality_checks", None, needs=("market_data",)),
        Step("features", None, needs=("quality_checks",)),
        Step("news", None, needs=("health_check",)),
        Step("signals", None, needs=("features",)),
        Step("orders", None, needs=("signals",)),
        Step("reconciliation", None, needs=("orders",)),
        Step("report", None, needs=("health_check",)),
    ]

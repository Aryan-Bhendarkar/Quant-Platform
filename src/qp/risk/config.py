"""PROTECTED. The risk limits in force: `config/risk_limits.yaml` as committed 24+ hours ago.

The working tree is never read. `load` walks the first-parent history of HEAD (so a commit merged
today counts from the merge, not from the day it was written) and takes the newest version whose
commit time is at least `DELAY` old. No git, no such version or an invalid one raises
`ConfigError`: there is no fallback and no default.

The delay is a code constant, not read from the file, so a new commit cannot shorten its own wait.
Commit times are the committer's clock: the delay guards against haste, not against forgery.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

ROOT = Path(__file__).resolve().parents[3]
RELATIVE = "config/risk_limits.yaml"
DELAY = timedelta(hours=24)
TRIGGERS = (
    "drawdown_ladder",
    "reconciliation_mismatch",
    "order_errors",
    "stale_data",
    "manual",
)
ON_FIRE = ("cancel_open_orders", "stop_strategies", "move_to_safe_etf", "alert")
RESTART_REQUIRES = ("human", "post_mortem", "paper_pass")
LADDER_ACTIONS = ("alert_and_review", "halve_exposure", "kill_switch")


class ConfigError(Exception):
    """The limits in force cannot be established, so nothing may be approved."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


Fraction = Annotated[Decimal, Field(gt=0, le=1)]
Money = Annotated[Decimal, Field(gt=0)]
Count = Annotated[int, Field(gt=0)]


class Capital(_Model):
    max_live_capital_inr: Money
    initial_live_capital_inr: Money
    # None only in a version committed before this setting existed: that version is still the one
    # in force for `DELAY` after the commit that adds it, and must keep loading.
    paper_capital_inr: Money | None = None

    def paper(self) -> Decimal:
        """The starting cash of the paper account, or `ConfigError`: there is no default."""
        if self.paper_capital_inr is None:
            raise ConfigError("capital.paper_capital_inr is not in the limits in force")
        return self.paper_capital_inr

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.initial_live_capital_inr > self.max_live_capital_inr:
            raise ValueError("initial_live_capital_inr is above max_live_capital_inr")
        return self


class Instruments(_Model):
    allowed_segments: tuple[Literal["NSE_EQ"], ...]
    allowed_etfs: tuple[str, ...]
    allow_intraday: Literal[False]
    allow_short: Literal[False]
    allow_leverage: Literal[False]
    allow_derivatives: Literal[False]


class PositionLimits(_Model):
    max_weight_per_stock: Fraction
    min_holdings_momentum_sleeve: Count
    max_sector_weight: Fraction
    no_averaging_down: Literal[True]


class PortfolioLimits(_Model):
    target_annual_volatility: Fraction
    max_daily_turnover_fraction: Fraction


class Orders(_Model):
    type: Literal["LIMIT"]
    session: Literal["next_open"]
    live_variety: Literal["AMO"]
    max_price_deviation_from_last_close: Fraction
    # the exchange asks for registration at 10 a second
    max_orders_per_second: Annotated[int, Field(gt=0, lt=10)]
    max_order_errors_before_halt: Count


class Data(_Model):
    decision_uses: Literal["last_completed_session_close"]
    max_pending_sessions_to_catch_up: Count


class DisasterStop(_Model):
    enabled: Literal[True]
    atr_days: Count
    atr_multiple: Money
    min_distance: Fraction
    max_distance: Fraction
    resync: Literal["daily"]

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if not self.min_distance <= self.max_distance < 1:
            raise ValueError("need min_distance <= max_distance < 1")
        return self


class Rebalance(_Model):
    no_trade_band: Literal[True]
    tax_aware_hold_days: Annotated[int, Field(ge=0)]


class Rung(_Model):
    drawdown: Fraction
    action: str


class Kill(_Model):
    triggers: tuple[str, ...]
    on_fire: tuple[str, ...]
    safe_etf: str
    restart_requires: tuple[str, ...]


class ChangeControl(_Model):
    effective_delay_hours: Annotated[int, Field(ge=24)]


class RiskConfig(_Model):
    version: Literal[1]
    capital: Capital
    instruments: Instruments
    position: PositionLimits
    portfolio: PortfolioLimits
    orders: Orders
    data: Data
    disaster_stop: DisasterStop
    rebalance: Rebalance
    drawdown_ladder: tuple[Rung, ...]
    kill_switch: Kill
    change_control: ChangeControl

    @model_validator(mode="after")
    def _safe(self) -> Self:
        steps = [rung.drawdown for rung in self.drawdown_ladder]
        if tuple(r.action for r in self.drawdown_ladder) != LADDER_ACTIONS or not (
            steps[0] < steps[1] < steps[2]
        ):
            raise ValueError(f"drawdown_ladder must rise through {LADDER_ACTIONS}")
        kill = self.kill_switch
        for name, have, need in (
            ("triggers", kill.triggers, TRIGGERS),
            ("on_fire", kill.on_fire, ON_FIRE),
            ("restart_requires", kill.restart_requires, RESTART_REQUIRES),
        ):
            if sorted(have) != sorted(need):
                raise ValueError(f"kill_switch.{name} must be exactly {need}")
        if kill.safe_etf not in self.instruments.allowed_etfs:
            raise ValueError("kill_switch.safe_etf is not an allowed ETF")
        return self


@dataclass(frozen=True)
class LoadedConfig:
    config: RiskConfig
    commit: str
    committed_at: datetime


def parse(text: str) -> RiskConfig:
    try:
        return RiskConfig.model_validate(yaml.safe_load(text))
    except (yaml.YAMLError, ValidationError) as error:
        raise ConfigError(f"not a valid risk limits file: {error}") from error


def _git(root: Path, *args: str) -> str:
    git = shutil.which("git")
    if git is None:
        raise ConfigError("git is not installed: the 24-hour delay cannot be checked")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        done = subprocess.run(  # noqa: S603 (fixed arguments, no shell)
            [git, "--no-replace-objects", "-C", str(root), *args],
            env=env,
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            check=True,
        )
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise ConfigError(f"git {args[0]} failed in {root}: {error}") from error
    return done.stdout


def load(root: Path = ROOT) -> LoadedConfig:
    """The limits in force now, from the git repository at `root`."""
    log = _git(root, "log", "--first-parent", "--format=%H %ct", "HEAD", "--", RELATIVE)
    cutoff = datetime.now(UTC) - DELAY
    for line in log.splitlines():  # newest first
        commit, stamp = line.split()
        committed_at = datetime.fromtimestamp(int(stamp), UTC)
        if committed_at <= cutoff:
            text = _git(root, "show", f"{commit}:./{RELATIVE}")
            return LoadedConfig(parse(text), commit, committed_at)
    raise ConfigError(f"no committed version of {RELATIVE} is {DELAY} old")

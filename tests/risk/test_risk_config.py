"""qp.risk.config: the limits in force are a committed version at least 24 hours old."""

from __future__ import annotations

import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

from qp.risk import config as risk_config
from qp.risk.config import ConfigError, load, parse

ROOT = Path(__file__).resolve().parents[2]
TEXT = (ROOT / "config" / "risk_limits.yaml").read_text(encoding="utf-8")
GIT = shutil.which("git") or "git"


def git(repo: Path, *args: str, age: timedelta | None = None) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    if age is not None:
        stamp = (datetime.now(UTC) - age).strftime("%Y-%m-%dT%H:%M:%S+0000")
        env |= {"GIT_COMMITTER_DATE": stamp, "GIT_AUTHOR_DATE": stamp}
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    identity += ["-c", "commit.gpgsign=false", "-c", "core.autocrlf=false"]
    done = subprocess.run(  # noqa: S603 (test repository, fixed git)
        [GIT, "-C", str(repo), *identity, *args],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def with_weight(weight: str) -> str:
    return TEXT.replace("max_weight_per_stock: 0.10", f"max_weight_per_stock: {weight}")


def write(repo: Path, text: str) -> None:
    (repo / "config").mkdir(parents=True, exist_ok=True)
    (repo / "config" / "risk_limits.yaml").write_text(text, encoding="utf-8")


def commit(repo: Path, text: str, age: timedelta) -> str:
    write(repo, text)
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "limits", age=age)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    return tmp_path


def test_the_repo_file_parses_to_the_stated_limits() -> None:
    cfg = parse(TEXT)
    assert cfg.position.max_weight_per_stock == Decimal("0.1")
    assert cfg.position.max_sector_weight == Decimal("0.3")
    assert cfg.position.min_holdings_momentum_sleeve == 15
    assert cfg.orders.max_price_deviation_from_last_close == Decimal("0.02")
    assert cfg.instruments.allowed_etfs == ("NIFTYBEES", "LIQUIDBEES")
    assert cfg.kill_switch.safe_etf == "LIQUIDBEES"


def test_an_old_enough_commit_is_used(repo: Path) -> None:
    sha = commit(repo, TEXT, timedelta(hours=25))
    loaded = load(repo)
    assert loaded.commit == sha
    assert loaded.config == parse(TEXT)


def test_a_younger_commit_is_not_used(repo: Path) -> None:
    old = commit(repo, TEXT, timedelta(hours=48))
    commit(repo, with_weight("0.50"), timedelta(hours=23, minutes=59))
    loaded = load(repo)
    assert loaded.commit == old
    assert loaded.config.position.max_weight_per_stock == Decimal("0.1")


def test_the_delay_boundary(repo: Path) -> None:
    commit(repo, TEXT, timedelta(hours=48))
    new = commit(repo, with_weight("0.08"), timedelta(hours=24, seconds=30))
    assert load(repo).commit == new


def test_uncommitted_and_staged_changes_are_not_used(repo: Path) -> None:
    commit(repo, TEXT, timedelta(hours=25))
    write(repo, with_weight("0.50"))
    assert load(repo).config.position.max_weight_per_stock == Decimal("0.1")
    git(repo, "add", "-A")
    assert load(repo).config.position.max_weight_per_stock == Decimal("0.1")


def test_no_old_enough_version_fails_closed(repo: Path) -> None:
    commit(repo, TEXT, timedelta(hours=1))
    with pytest.raises(ConfigError, match="no committed version"):
        load(repo)


def test_a_file_never_committed_fails_closed(repo: Path) -> None:
    git(repo, "commit", "--allow-empty", "-m", "empty", age=timedelta(hours=48))
    write(repo, TEXT)
    with pytest.raises(ConfigError, match="no committed version"):
        load(repo)


def test_an_old_commit_merged_recently_counts_from_the_merge(repo: Path) -> None:
    old = commit(repo, TEXT, timedelta(days=10))
    git(repo, "checkout", "-q", "-b", "side")
    commit(repo, with_weight("0.50"), timedelta(days=9))
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "--no-ff", "-m", "merge", "side", age=timedelta(hours=1))
    assert load(repo).commit == old


def test_a_shallow_clone_without_an_old_version_fails_closed(repo: Path, tmp_path: Path) -> None:
    commit(repo, TEXT, timedelta(hours=48))
    commit(repo, with_weight("0.08"), timedelta(hours=1))
    shallow = tmp_path.parent / f"{tmp_path.name}-shallow"
    git(repo, "clone", "-q", "--depth", "1", repo.as_uri(), str(shallow))
    with pytest.raises(ConfigError):
        load(shallow)


def test_an_invalid_version_in_force_does_not_fall_back(repo: Path) -> None:
    commit(repo, TEXT, timedelta(hours=72))
    commit(repo, "not: a risk file\n", timedelta(hours=48))
    with pytest.raises(ConfigError, match="not a valid"):
        load(repo)


def test_a_deleted_file_in_force_fails_closed(repo: Path) -> None:
    commit(repo, TEXT, timedelta(hours=72))
    git(repo, "rm", "-q", "config/risk_limits.yaml")
    git(repo, "commit", "-m", "remove", age=timedelta(hours=48))
    with pytest.raises(ConfigError):
        load(repo)


def test_not_a_git_repository_fails_closed(tmp_path: Path) -> None:
    write(tmp_path, TEXT)
    with pytest.raises(ConfigError, match="git"):
        load(tmp_path)


def test_git_not_installed_fails_closed(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    commit(repo, TEXT, timedelta(hours=25))
    monkeypatch.setattr(risk_config.shutil, "which", lambda name: None)
    with pytest.raises(ConfigError, match="git is not installed"):
        load(repo)


def test_git_that_cannot_start_fails_closed(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args: Any, **kwargs: Any) -> Any:
        raise OSError("no")

    monkeypatch.setattr(risk_config.subprocess, "run", broken)
    with pytest.raises(ConfigError, match="git"):
        load(repo)


def test_git_environment_variables_cannot_redirect_the_read(
    repo: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sha = commit(repo, TEXT, timedelta(hours=25))
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    assert load(repo).commit == sha


def change(path: list[str], value: object) -> str:
    raw = yaml.safe_load(TEXT)
    node = raw
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return yaml.safe_dump(raw)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (["instruments", "allow_intraday"], True),
        (["instruments", "allow_short"], True),
        (["instruments", "allow_leverage"], True),
        (["instruments", "allow_derivatives"], True),
        (["instruments", "allowed_segments"], ["NSE_EQ", "NSE_FO"]),
        (["position", "no_averaging_down"], False),
        (["position", "max_weight_per_stock"], 1.5),
        (["position", "max_sector_weight"], 0),
        (["portfolio", "max_daily_turnover_fraction"], -0.1),
        (["orders", "type"], "MARKET"),
        (["orders", "session"], "same_close"),
        (["orders", "live_variety"], "REGULAR"),
        (["orders", "max_orders_per_second"], 10),
        (["data", "decision_uses"], "live_price"),
        (["disaster_stop", "enabled"], False),
        (["disaster_stop", "min_distance"], 0.3),
        (["rebalance", "no_trade_band"], False),
        (["change_control", "effective_delay_hours"], 1),
        (["kill_switch", "triggers"], ["manual"]),
        (["kill_switch", "on_fire"], ["alert"]),
        (["kill_switch", "restart_requires"], ["human"]),
        (["kill_switch", "safe_etf"], "GOLDBEES"),
        (["drawdown_ladder"], [{"drawdown": 0.2, "action": "kill_switch"}]),
        (
            ["drawdown_ladder"],
            [
                {"drawdown": 0.2, "action": "alert_and_review"},
                {"drawdown": 0.15, "action": "halve_exposure"},
                {"drawdown": 0.25, "action": "kill_switch"},
            ],
        ),
        (["capital", "initial_live_capital_inr"], 200000),
        (["position", "new_rule"], 1),
    ],
)
def test_an_unsafe_or_unknown_setting_is_refused(path: list[str], value: object) -> None:
    with pytest.raises(ConfigError):
        parse(change(path, value))


@pytest.mark.parametrize("text", ["", "[1, 2]", "a: [", "version: 1"])
def test_text_that_is_not_a_risk_file_is_refused(text: str) -> None:
    with pytest.raises(ConfigError):
        parse(text)


def test_the_limits_cannot_be_changed_at_runtime() -> None:
    cfg = parse(TEXT)
    with pytest.raises(Exception, match="frozen"):
        cfg.position.max_weight_per_stock = Decimal(1)  # type: ignore[misc]


def test_paper_capital_is_ten_lakh_and_the_live_ceiling_is_unchanged() -> None:
    capital = parse(TEXT).capital
    assert capital.paper() == Decimal(1_000_000)
    assert capital.max_live_capital_inr == Decimal(100_000)
    assert capital.initial_live_capital_inr == Decimal(25_000)


def test_limits_without_paper_capital_still_load_but_give_no_paper_capital() -> None:
    """The version in force for 24 hours after this setting is added has no such key."""
    old = yaml.safe_load(TEXT)
    old["capital"].pop("paper_capital_inr", None)
    capital = parse(yaml.safe_dump(old)).capital
    with pytest.raises(ConfigError, match="paper_capital_inr"):
        capital.paper()

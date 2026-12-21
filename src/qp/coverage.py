"""The `coverage` stamp (ADR 0014 section 6): does a dataset include the companies that died?

`full` means the data holds delisted securities up to their last trading day, so a backtest on it
does not only see winners that survived to today. `survivor_only` means it may not. A backtest
gate must refuse `survivor_only`: its returns are biased upward and prove nothing.

The refusal inside the protected validation package is proposed in
`docs/proposals/2026-12-21-survivor-only-gate.md`; until that is applied, data and backtest callers
outside it use `require_full`.
"""

from enum import StrEnum


class Coverage(StrEnum):
    FULL = "full"
    SURVIVOR_ONLY = "survivor_only"


class SurvivorOnlyError(Exception):
    """A survivor-only dataset or backtest was used where only full coverage is allowed."""


def require_full(coverage: Coverage | str, what: str) -> None:
    """Raise `SurvivorOnlyError` unless `coverage` is `full`. An unknown value also refuses."""
    try:
        stamp = Coverage(coverage)
    except ValueError as error:
        raise SurvivorOnlyError(
            f"{what}: coverage {coverage!r} is not one of {[c.value for c in Coverage]}; "
            "refusing (an unstamped dataset is treated as survivor-only)"
        ) from error
    if stamp is not Coverage.FULL:
        raise SurvivorOnlyError(
            f"{what}: coverage is {stamp.value}. The data may hold only companies that survived "
            "to today, which overstates returns (CLAUDE.md rule 2, ADR 0014 section 6). "
            "Add the delisted companies' price history before using it for a backtest."
        )

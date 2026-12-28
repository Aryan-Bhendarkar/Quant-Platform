# ADR 0026: how the holdout is locked and opened

- Date: 2026-12-28
- Status: proposed (ticket P1-05; the owner reviews)

## Decision

- **One look per strategy name, ever.** New parameters, code, config or a moved `holdout.start` do
  not buy another; a new name with an opened candidate's parameters is refused too. Only a
  fingerprint (`trials.code_version`) that `qp validate` passed, at default capital, is opened.
  A qualified pass (exit 3) does not count as passed.
- **Recorded before reading**, in `<data>/holdout_looks/<name>.json` (atomic create, shared by every
  checkout) and in the trial ledger (checked again under its lock). A crash after that spends the
  look. Everything that can fail earlier does: a full rehearsal on the research data runs first.
- **Research loaders** stop before `holdout.start`. **Uncapped loaders**, which the daily run needs,
  refuse any calling file not listed in `qp.validation.guard.OPERATIONAL`.

## How the owner opens it

Irreversible. From the repo folder, with `QP_DATA_DIR` set and the passing run in the ledger:

    uv run python -c "from qp.validation.holdout import open_once; print(open_once('<name>'))"

Then commit `docs/research/trial_ledger.csv`.

## Before the first look: corporate actions

**A split with no row in either action file distorts the result, and the look cannot be repeated.**
Before opening, import NSE corporate-action files up to the newest price date and record by hand,
from exchange notices, every ETF split or bonus on or after `holdout.start` that NSE does not file.
`qp data actions` will list such recorded rows as rejected: it sees research prices only. That is
expected; `open_once` rebuilds the table inside the look.

- Refused unspent: action files or the Nifty 50 TRI ending more than 10 days before the newest
  stored session (dates are read for this; no price is).
- Spent, with no result: a recorded row in the holdout that the prices do not show, or an ETF move
  that looks like a split with no action. Single stocks are not checked for unfiled splits.

## Limits

Python cannot stop code that patches the guard or reads the Parquet, DuckDB or raw files by path.
A new name with changed parameters gets a new look, as does deleting both records.

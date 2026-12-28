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

## Limits

Python cannot stop code that patches the guard or reads the Parquet, DuckDB or raw files by path.
A new name with changed parameters gets a new look, as does deleting both records.

# Proposal: a holdout-capped price loader for research

- Date: 2026-12-11
- From: P0-12 review (quant-reviewer)
- Touches: `src/qp/validation/` (protected), so the owner applies it
- Status: applied 2026-12-13 (`research_prices` in `qp.validation.holdout`; the import check also covers `decision` and `validation`, bans the whole `qp.data.store` module and `allow_holdout`); verified 2026-12-28: `research_prices` and both `leakage` tests (the cap, and the import check over `research/`, `src/qp/` and `pipelines/`) are present

## Why

After P0-12, `prices_daily` holds 1.23 M rows on or after `holdout.start` (2025-01-01):
1,230,476 from TejHQ and 3,763 from the official file of 2026-12-07. Before P0-12 it held one
day. `qp.data.store.read_prices` and `scan_prices` have no date limit: they exist for ingestion
and data checks (the daily run needs the latest sessions). A notebook or strategy that calls
them would load the whole holdout, against CLAUDE.md rule 5.

## Change

Add to `src/qp/validation/holdout.py`:

```python
def research_prices(data_dir: Path) -> pl.LazyFrame:
    """Prices strictly before holdout.start. The only loader research code may use."""
    start = load_holdout_start()  # from config/validation.yaml
    return scan_prices(data_dir).filter(pl.col("date") < start)
```

and a test in `tests/` (marked `leakage`) that it never returns a row on or after
`holdout.start`, plus a test that `src/qp/strategies`, `src/qp/features` and `research/` do not
import `read_prices` or `scan_prices` (an import-graph check, like the one for `src/qp/llm`).

## Risk

None to the daily run: it keeps using `scan_prices`. Research code that already reads
`read_prices` (none today) would need to switch.

## Test

`uv run pytest -q -m leakage` passes with the two new tests.

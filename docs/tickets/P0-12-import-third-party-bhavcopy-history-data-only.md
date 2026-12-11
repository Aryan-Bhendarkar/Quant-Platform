# P0-12: Import third-party bhavcopy history (data only)

- Phase: 0
- Status: review
- Depends on: P0-04
- protected: no
- Spec: ADR 0014 §1, §4

## Goal

Load 2005–today raw daily bars, delisted stocks included, without using third-party code.

## Acceptance criteria

- [x] Download the TejHQ dataset from Hugging Face (`tejhq/indian-markets`, raw NSE tree) with `huggingface_hub`, and the NSEDATA4ME snapshot from its GitHub `data` branch as files; never run either project's code or sync
  (Plain HTTPS GETs pinned to the revision instead of `huggingface_hub`: no new dependency, and each file's SHA-256 is checked against the one Hugging Face publishes. `qp data history download`.)
- [x] Keep downloads unchanged under `raw/third_party/<source>/<version>/` with a manifest (URL, commit or revision, SHA-256, retrieved_at)
- [x] Normalise into `prices_daily` raw columns per ADR 0012 with `source` = `tejhq` (2010-01-04 onward) or `nsedata4me` (2005-01-03 to 2009-12-31)
- [x] Only `EQ` and approved ETF series; BE/BZ kept but flagged
  (ETFs trade in series EQ. BE/BZ are flagged by their `series` value and counted in the report; SME series SM/ST are dropped.)
- [x] Rows from both sources for overlapping dates are compared and differences reported (they are not merged silently)

## Real-data check

- [x] Row counts per year are within 2% of the bhavcopy EQ counts for the two files we already hold.

## Result

See `docs/research/p0-12-history-import-2026-12-11.md`: 751/751 and 2,803/2,803 EQ rows equal the
two official files; TejHQ and NSEDATA4ME agree on every shared row from 2010.

# P0-12: Import third-party bhavcopy history (data only)

- Phase: 0
- Status: todo
- Depends on: P0-04
- protected: no
- Spec: ADR 0014 §1, §4

## Goal

Load 2005–today raw daily bars, delisted stocks included, without using third-party code.

## Acceptance criteria

- [ ] Download the TejHQ dataset from Hugging Face (`tejhq/indian-markets`, raw NSE tree) with `huggingface_hub`, and the NSEDATA4ME snapshot from its GitHub `data` branch as files; never run either project's code or sync
- [ ] Keep downloads unchanged under `raw/third_party/<source>/<version>/` with a manifest (URL, commit or revision, SHA-256, retrieved_at)
- [ ] Normalise into `prices_daily` raw columns per ADR 0012 with `source` = `tejhq` (2010-01-04 onward) or `nsedata4me` (2005-01-03 to 2009-12-31)
- [ ] Only `EQ` and approved ETF series; BE/BZ kept but flagged
- [ ] Rows from both sources for overlapping dates are compared and differences reported (they are not merged silently)

## Real-data check

- [ ] Row counts per year are within 2% of the bhavcopy EQ counts for the two files we already hold.

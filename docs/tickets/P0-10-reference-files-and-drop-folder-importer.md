# P0-10: Reference files and drop-folder importer

- Phase: 0
- Status: todo
- Depends on: P0-09
- protected: no
- Spec: ADR 0014; docs/research/nse-website-features.md

## Goal

Get NSE's small official reference files in by hand once, and make every manual download painless: save to one inbox, the importer sorts and checks it.

## Acceptance criteria

- [ ] `qp data inbox` scans `QP_DATA_DIR/inbox/`, recognises each file by name and content, validates it, moves it to `raw/<kind>/<year>/` unchanged, and logs `source`, `retrieved_at`, SHA-256 in a manifest
- [ ] Recognised kinds: CM bhavcopy (old and UDiFF), delisted list (.xlsx), symbol-change list, EQUITY_L.csv, ETF list, corporate actions CSV, niftyindices index history CSV (price and TRI), holiday list, REG_IND surveillance CSV
- [ ] Unknown or broken files go to `inbox/rejected/` with a reason; nothing is deleted
- [ ] `qp data todo` prints the owner's outstanding manual downloads (from `docs/owner-downloads.md`) with exact page paths
- [ ] `docs/owner-downloads.md` lists every reference file with its NSE / niftyindices page path

## Real-data check

- [ ] Owner drops the reference files into the inbox; `qp data inbox` files all of them and the manifest shows each with a checksum.

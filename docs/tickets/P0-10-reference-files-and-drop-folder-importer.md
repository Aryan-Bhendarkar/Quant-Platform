# P0-10: Reference files and drop-folder importer

- Phase: 0
- Status: in review
- Depends on: P0-09
- protected: no
- Spec: ADR 0014; docs/research/nse-website-features.md

## Goal

Get NSE's small official reference files in by hand once, and make every manual download painless: save to one inbox, the importer sorts and checks it.

## Acceptance criteria

- [x] `qp data inbox` scans `QP_DATA_DIR/inbox/`, recognises each file by name and content, validates it, moves it to `raw/<kind>/<year>/` unchanged, and logs `source`, `retrieved_at`, SHA-256 in a manifest
- [x] Recognised kinds: CM bhavcopy (old and UDiFF), delisted list (.xlsx), symbol-change list, EQUITY_L.csv, ETF list, corporate actions CSV, niftyindices index history CSV (price and TRI), holiday list, REG_IND surveillance CSV
- [x] Unknown or broken files go to `inbox/rejected/` with a reason; nothing is deleted
- [x] `qp data todo` prints the owner's outstanding manual downloads (from `docs/owner-downloads.md`) with exact page paths
- [x] `docs/owner-downloads.md` lists every reference file with its NSE / niftyindices page path

## Real-data check

- [ ] Owner drops the reference files into the inbox; `qp data inbox` files all of them and the manifest shows each with a checksum.

## Evidence (2026-12-12)

- Layout: files are filed in the layout the 222 hand-filed files already use (per kind, no year
  folder for index/corporate-action files), not a new `raw/<kind>/<year>/` scheme; bhavcopy keeps
  `raw/bhavcopy/<year>/`. Manifest is `raw/manifest_manual.csv` (rows appended only).
- 325 tests pass (59 new in `tests/test_inbox.py`), `check.ps1` green.
- Real-data check: `A:\qp-data\inbox\` held no reference files, so none was fabricated. Instead
  copies of all 222 filed files plus the two sample bhavcopies went through a temp inbox: 224 filed,
  0 rejected, resulting layout identical to the hand-filed one, checksums equal to the existing
  manifest; a second run found the inbox empty. The owner's real drop is still to do.

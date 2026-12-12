# P0-12 history import: real-data results (2026-12-11)

Commands: `uv run qp data history download`, then `uv run qp data history import`.
Report: `A:\qp-data\checks\third_party\import-20261211T103805Z.json`.

## Downloads (pinned)

| Source | Revision | Content | Check |
| --- | --- | --- | --- |
| TejHQ (`tejhq/indian-markets`, `nse/`) | `7127fed5248ff68c6169b9e2165492df88665f6b` | 17 yearly Parquet files, 2010-01-04 to 2026-12-10 | SHA-256 of each file equals the one Hugging Face publishes |
| NSEDATA4ME (`data` branch) | `fcb37141b8296f3b4b6dcac129064884ecb4ae1d` | one zip, 4,583 per-stock Parquet files, 2005-01-03 to 2026-10-26 | GitHub publishes no hash; ours is in the manifest |

Download: 1 min 42 s. Import: 31 s. Kept unchanged under `A:\qp-data\raw\third_party\`.
Neither project's code was run.

## Results

- **Against the official files we hold:** 2005-01-03, 751 of 751 EQ rows equal NSEDATA4ME
  (0 price, 0 volume differences); 2026-12-07, 2,803 of 2,803 EQ rows equal TejHQ. Row counts
  are within 0% of the official EQ counts (the ticket asks for 2%).
- **TejHQ against NSEDATA4ME, 2010-01-04 to 2026-10-26:** 0 price and 0 volume differences on
  every matched row. Rows only in TejHQ: about 8,400 in 2019–2025 and 98,221 in 2026 (NSEDATA4ME
  ends 2026-10-26). The 2019–2025 ones are mostly rights entitlements (`-RE` symbols, series BE),
  which NSEDATA4ME leaves out. No rows are only in NSEDATA4ME.
- **Stored now:** 8.74 M rows, 252 MB. `nse_manual` 4,579 rows (the two official days),
  `nsedata4me` 1.32 M (2005–2009), `tejhq` 7.41 M (2010-01-04 to 2026-12-10).
- **Daily run reads on the full store:** choosing the daily symbols 0.29 s; one session 0.02 s.
- **SmartAPI evening candles against official data:** the 233 candles stored for 2026-12-09 and
  123 for 2026-12-10 equal TejHQ's bhavcopy rows exactly (close and volume). Two sessions of
  evidence that candles fetched after 18:00 IST are final (open question in ADR 0013).

## Limits

- Two official days are not a verification. P0-13 (about 60 official files across all years,
  plus NSE MCP samples) decides whether each year is accepted.
- The two sources agree perfectly, which is what two faithful copies of the bhavcopy would show,
  but it does not prove they are independent of each other. The official files in P0-13 are the
  independent check.
- `retrieved_at` is recorded per download in the manifest, not on every row; rows carry `source`,
  which identifies the download.

## Seen in the daily run (not P0-12)

The run of 2026-12-11 10:09 IST for session 2026-12-10 failed: SmartAPI answered many requests
with 403 "exceeding access rate", and the 15-minute budget ran out at 123 of 250 symbols, below
the 90% floor. The failure was loud, as designed. TejHQ now supplies that session from the
official bhavcopy, so the next run finds it stored. TejHQ updates every trading day; using it
as the primary daily source (SmartAPI as fallback) is worth an ADR.

## Review (quant-reviewer) and what changed

Confirmed: no look-ahead (every `as_of` is 16:30 IST of its session, latest row 2026-12-10),
prices as traded (INFY 4,349.85 → 2,126.60 on the 2014-12-02 bonus), symbols as traded
(INFOSYSTCH until 2011-06-28, then INFY), the six delisted names run to their last day.

Fixed after review:
- An official bhavcopy can again be imported for a day held from a third-party copy. It replaces
  that day (all series, `source` = `nse_manual`, raw file kept) only if every stored row is in it
  with equal prices and volume; otherwise it is refused. Checked on the real 2026-12-07 file:
  3,013 TejHQ rows replaced by 3,763 official rows (55 series).
- A newer download adds rows whose key is missing on third-party days; official days are never
  extended. A re-import of the same revision adds 0 rows.
- `qp data history import` exits 1 when new rows differ from stored rows.

Left for later tickets:
- **Holdout:** the store now holds 1.23 M rows on or after 2025-01-01. A holdout-capped research
  loader needs a protected change: `docs/proposals/2026-12-11-holdout-capped-price-loader.md`.
- **Unverified rows in use:** the daily run already uses TejHQ rows (daily symbols, anchors, the
  NSE check). Two official days and the SmartAPI match support them; P0-13 is the gate for
  research use.
- **Data quality (P0-05):** TejHQ has two Sunday sessions with few rows, 2010-05-16 (7 EQ rows)
  and 2012-11-11 (14 EQ rows). Confirm against NSE circulars, then flag or drop. The holiday
  calendar covers only 2026, so missing sessions before it cannot be checked yet.
- **Universe (P0-15):** rights entitlements (`-RE` symbols, 1,341 TejHQ rows, series BE) are not
  shares; exclude them. Official days hold every series while third-party days hold only
  EQ/BE/BZ, so readers must filter on series.

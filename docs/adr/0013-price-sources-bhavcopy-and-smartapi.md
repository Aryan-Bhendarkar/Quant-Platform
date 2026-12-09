# ADR 0013: Price sources: owner-downloaded bhavcopy history, SmartAPI daily candles

- Status: accepted
- Date: 2026-12-09

## Context
ADR 0012 fixed the `prices_daily` schema but not where files come from. NSE's Terms of Use forbid
automated collection from its website, so code must not download bhavcopy files. Angel One
SmartAPI allows API access to daily candles, but only for instruments in today's scrip master:
delisted stocks are missing, so it cannot supply survivorship-free history. Its candle endpoint is
limited to 2 requests/s, 40/min and 2,000/h, one symbol per request, up to 2,000 days per request
(official docs, read 2026-12-09).

The official SDK (`smartapi-python` 1.5.5) writes request headers and bodies, including the API
key, PIN and TOTP, to `logs/<date>/app.log` on errors, calls a third-party IP service at import and
sends a hard-coded public IP. That conflicts with CLAUDE.md rule 7.

## Decision
- **History:** the owner downloads bhavcopy files by hand and drops them in
  `QP_DATA_DIR/inbox/`; `qp data import` / `qp data update --date` load them into `prices_daily`
  (ADR 0012 rules unchanged). This is the only source of survivorship-free history.
- **Daily updates:** SmartAPI ONE_DAY candles, stored in a separate `prices_broker` Parquet store
  (one file per year; `date, symbol, series, token, OHLC, volume, source, as_of, fetched_at`).
  Rows are never replaced; a later different value is ignored, so the first revision is kept.
- **Precedence:** where both exist for a day, the bhavcopy is the record. Every overlap is a
  cross-check (`qp data broker` prints close and volume differences).
- **Client:** a small client of our own on `urllib` (no new dependency) for login, candles and
  logout. Errors carry only the API's message and error code. TOTP is computed in code (RFC 6238)
  from `SMARTAPI_TOTP_SECRET`.
- **Secrets** come from the environment: `SMARTAPI_API_KEY`, `SMARTAPI_CLIENT_CODE`,
  `SMARTAPI_PIN`, `SMARTAPI_TOTP_SECRET`; optional `SMARTAPI_PUBLIC_IP`.

## Consequences
- At 40 candle requests a minute, each evening costs about 1.5 s per symbol: Nifty 200 plus ETFs
  takes about 5 minutes, beyond the 2-minute daily-run target. The symbol set for the daily
  SmartAPI step is an open owner decision.
- SmartAPI rows lack ISIN, last price, previous close, turnover and trade count; code that needs
  them must use bhavcopy days.
- Whether SmartAPI daily closes equal NSE's official close (and whether history is adjusted for
  corporate actions) is unverified until the first real cross-check.
- If Angel One changes the API, only `qp.data.smartapi` changes.

## Alternatives considered
- Scraping NSE: forbidden by its terms.
- SmartAPI for history too: free, but biased by survivorship (rule 2).
- A licensed vendor: cleanest, but costs money; can replace either source later.
- The official SDK: logs secrets.

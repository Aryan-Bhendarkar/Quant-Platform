# ADR 0013: Price sources: bhavcopy for history, SmartAPI for recent sessions only

- Status: accepted
- Date: 2026-12-09
- Amended by: ADR 0017 (the Context's "code must not download bhavcopy files" rested on an
  absolute ban on automated NSE requests; low-rate requests are now allowed, but ADR 0017
  clause 7 keeps **bulk** price history off NSE, so this ADR's decision is unchanged)

## Context
ADR 0012 fixed the `prices_daily` schema but not where files come from. NSE's Terms of Use forbid
automated collection from its website, so code must not download bhavcopy files. Angel One
SmartAPI allows API access to daily candles for instruments in today's scrip master. Its candle
endpoint is limited to 2 requests/s, 40/min and 2,000/h, one symbol per request, up to 2,000 days
per request (official docs, read 2026-12-09). Static IP is enforced only for order and GTT calls.

Checks on real data, 2026-12-09:
- SmartAPI closes and volumes for 2026-12-07 (NIFTYBEES, RELIANCE, TCS) equal the bhavcopy exactly.
- SmartAPI candles for 2005-01-03 are **split- and bonus-adjusted**: against the bhavcopy, TCS is
  8.0x lower, NIFTYBEES 10.0x, HDFCBANK 20.0x, and volumes are scaled up; MARUTI (no splits or
  bonuses since) matches exactly, so dividends are not adjusted. Old SmartAPI prices therefore
  contain later information and are not as traded.
- The documented host `apiconnect.angelone.in` answered every candle request with HTTP 403
  "exceeding access rate", a fault widely reported on the SmartAPI forum since September 2026;
  `apiconnect-v2.angelone.in` worked.

The official SDK (`smartapi-python` 1.5.5) writes request headers and bodies, including the API
key, PIN and TOTP, to `logs/<date>/app.log` on errors, calls a third-party IP service at import and
sends a hard-coded public IP. That conflicts with CLAUDE.md rule 7.

## Decision
- **History:** NSE bhavcopy files only, downloaded by the owner into `QP_DATA_DIR/inbox/` and
  loaded by `qp data import` / `qp data update --date` (ADR 0012 rules). It is the only source
  that is as traded and includes delisted stocks.
- **Recent sessions:** SmartAPI ONE_DAY candles in a separate `prices_broker` store (one file per
  year; `date, symbol, series, token, OHLC, volume, source, as_of, fetched_at`). Rows are never
  replaced. Guards (after the P0-04 quant review):
  - **Anchor check.** Each request also covers the symbol's last stored session (broker or
    bhavcopy, at most 15 days old). If SmartAPI's value for it is unchanged (₹0.01, 1 share), no
    split, bonus or correction took effect since, and the new candles are as traded. If it
    changed, or there is no recent anchor, nothing is stored for that symbol: brokers may apply
    an adjustment overnight, so even the newest candle cannot be trusted. Those sessions wait for
    the bhavcopy; the restatement is logged.
  - Before 18:00 IST on a session day, that session is not fetched and the step ends as
    "deferred" (no alert); the 19:30 run takes it. The store also refuses candles fetched before
    18:00 IST on their day (the official close may not be final; unproven for SmartAPI), more
    than 10 days after it, or that differ from a stored candle ("restated").
  - One symbol's request error is recorded and only costs coverage.
  - Requests stop after 15 minutes (the scheduled run times out at 30) or after 10 failures in
    a row; ETFs and the most traded stocks go first, and later runs fetch what is missing.
  - Daily symbols come from the latest bhavcopy on or before the session, never a later one.
  - `qp data broker` compares only; it stores nothing.
- **Daily run:** `market_data` imports the inbox bhavcopy when present; otherwise it fetches
  SmartAPI candles for the allowed ETFs and the 250 EQ stocks with the highest traded value on the
  latest stored bhavcopy day, one request per symbol covering every pending session. Under 90%
  coverage fails the session.
- **Precedence:** where both exist for a day, the bhavcopy is the record; every overlap is a
  cross-check (`qp data broker`, which also compares older candles without storing them).
- **Client:** our own `urllib` client (no new dependency) for login, candles and logout, on the v2
  host by default (`SMARTAPI_HOST` may name the other documented host; anything else is refused).
  Errors carry only the API's message and error code, with credentials and tokens masked.
  Rate-limited candle requests (403/429) are retried after 5, 15 and 30 s. TOTP is computed in code
  (RFC 6238).
- **Secrets** come from the environment: `SMARTAPI_API_KEY`, `SMARTAPI_CLIENT_CODE`,
  `SMARTAPI_PIN`, `SMARTAPI_TOTP_SECRET`; optional `SMARTAPI_PUBLIC_IP`, `SMARTAPI_HOST`. A
  pre-commit hook refuses any staged file containing a value from the local settings file.

## Consequences
- History needs about 5,000 bhavcopy files from 2005, collected by hand or bought from a licensed
  vendor; there is no automated, permitted, as-traded source.
- Requests are spaced 1.8 s apart (2,000/h is the tightest limit): the SmartAPI fallback takes
  about 7.5 minutes, beyond the 2-minute daily-run target. A bhavcopy in the inbox avoids it.
- A split inside a catch-up window is caught by the anchor check; the sessions it drops stay
  missing until their bhavcopy is imported, and a session under 90% coverage fails the run.
- Runbook, "N stored candles restated by SmartAPI": the run stops for that session. Put the
  session's bhavcopy in the inbox (it becomes the record and the next run passes), then compare
  the stored broker row with it; a real correction by NSE is noted in `docs/journal/`.
- Whether a SmartAPI candle fetched on the evening of its session already equals the bhavcopy is
  still to be shown on real data (first evening runs, compared with NSE's MCP server).
- A reader that merges `prices_daily` and `prices_broker` (P0-05 or later) must prefer the
  bhavcopy row and keep `source`. Never build a universe from the symbols in `prices_broker`.
- SmartAPI rows lack ISIN, last price, previous close, turnover and trade count.
- If Angel One changes the API, only `qp.data.smartapi` changes.

## Alternatives considered
- Scraping NSE, including by driving a browser: forbidden by its terms. (ADR 0017 later allowed
  low-rate automated requests for small files; browser automation of NSE is still forbidden, and
  bulk price history is still out, so this line stands for the purpose it was written for.)
- SmartAPI for history: adjusted for later splits and bonuses, and missing delisted stocks.
- A licensed vendor: cleanest, but costs money; can replace either source later.
- The official SDK: logs secrets.

# ADR 0020: The daily run fetches the official bhavcopy, one or two files a night

- Status: accepted
- Date: 2026-12-17
- Decided by: the owner (asked in session; ADR 0017 already allows low-rate NSE requests)
- Amends: ADR 0013 (history by hand), within ADR 0017's limits

## Context

ADR 0013 made the owner download bhavcopy files by hand and used SmartAPI candles for recent
sessions. On 2026-12-17 that failed the nightly check: for about 4 stocks in 250 a day, the SmartAPI
candle holds the last traded price while the official close is NSE's closing price, so
`nse_check` (rightly) refused the day. ADR 0017 later allowed paced automated requests.

## Decision

The daily run downloads the official bhavcopy for the session it processes and the one before it,
unless held, through `qp.data.nse_web` (4 a minute, one at a time, 60 per run). It imports them
through the existing `update_day`. Today's file is not asked for before 18:00 IST. A 404 (what NSE
answers, measured 2026-12-17) is "not yet published". A refusal is a stop that is
remembered (`nse_blocked.txt`) and not retried around. SmartAPI stays as the fallback, so a
refusal or an outage costs accuracy of a few closes, not the day.

## Consequences

- Stored closes are official within a day, and `nse_check` compares official to official.
- Bulk history stays an owner download (ADR 0017 clause 7); this is one or two files a night.
- A night with a refusal falls back to SmartAPI and the check may fail again, which is correct.

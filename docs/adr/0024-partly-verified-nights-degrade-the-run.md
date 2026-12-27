# ADR 0024: A night on which NSE had moved on is partly verified, not a failure

- Status: proposed (the owner approved the rule; this records it)
- Date: 2026-12-27
- Changes: the three-sessions rule of P0-14. Keeps ADR 0020 and 0023.

## Context

On a session's own evening `nse_check` checks the previous session, and expects NSE's bulk quotes
to still be for it. In real runs they are already past it. The check then re-checks a fixed sample
of 30 of 250 closes on `EQ` history and reports `incomplete` (`lag_problem`). Three non-passing
sessions in a row fail the run, so evening runs failed about every third night. A failed night
stores no risk flags and stops at that session until a later run retries it. 6 of the 12 reports
up to 2026-12-23 are of this kind; each had 30 confirmed, none unverified, none different.

## Decision

1. A report is `lag_only` when all of these hold: status `incomplete` (so no mismatch and no
   refusal); `lag_problem`; some bulk quote was dated after the session; no symbol left unverified;
   closes are held for at least 90 % of the daily symbols a full day should hold; and at least a
   whole sample (30) is confirmed, or as many as that day should hold if it is under 30. The
   expected number is the larger of the daily-symbol counts of the session and of the stored
   bhavcopy day before it. With no bhavcopy on or before the session it is unknown, and nothing is
   exempt.
2. Such a night does not fail the run. The `nse_check` step is recorded as `degraded`, and the run's
   result and alert say which session was only partly verified, how many of the daily symbols in
   scope were confirmed, and how many such sessions there have been since the last passing check.
   From the fifth on, they add that it needs a look and for how many sessions the cross-check has
   not fully passed. The run still does not fail.
3. It is not a pass. In the three-sessions count it is passed over: it neither counts nor resets.
4. Unchanged: every other `incomplete` and every `skipped` counts; `suspect` fails the run;
   `blocked` is as in ADR 0023. Reports written before this rule carry no `lag_only` and still
   count. Tightened: a session once suspect stays so until a passing check has confirmed every
   symbol that differed, or the owner has accepted it in `accepted.json`. Before, a pass with that
   symbol unverified or missing from the store cleared it. Those symbols are re-checked even if
   they have left the daily list, and a further mismatch is added to them, not put in their place.
5. `qp.data.nse_mcp.close_verification(data_dir, session, symbols)` says which stored closes may be
   used. A close is verified if it is the official bhavcopy's row (`source` `nse_manual`, written
   only by the bhavcopy import), or a check confirmed that very close. Nothing is verified on a
   suspect session or with an unreadable report. A `sampled` status alone verifies nothing.
6. A close that is not a finite number (NSE's or ours) is unverified, never confirmed and never a
   mismatch. Before this, a NaN passed the check as confirmed.
7. On a sampled check the broker rows, checked first, are also taken in the session's sample order,
   so a broker-fallback night does not check the same 30 symbols every time.

## Consequences

- The evening run completes and keeps storing prices and risk flags.
- A suspect symbol that can no longer be checked (no stored close, no `EQ` history) keeps the run
  failing until the owner accepts it.
- Remaining limit: the 90 % rule only decides the exemption. A day with most rows missing can still
  pass an ordinary check (a later run's sample) as before. An exempt night may lack up to 10 % of
  the daily closes. Only one earlier day is looked at, so two short days in a row are not seen.
- The run's overall status stays `success` (exit 0, healthcheck ping "ok"); `degraded` is the
  step's status, as for a blocked check. The alert is sent only if Telegram is configured.
- Remaining limit: on normal evenings about 220 of the 250 closes are not compared, for as long as
  NSE behaves this way. A wrong close outside the sample is not seen by the check. The other
  assurance is that stored closes are the official bhavcopy's (ADR 0020).
- Remaining limit: the alert needs Telegram, and the run status stays `success`. Without Telegram a
  long partly verified stretch shows only in the log and `state.duckdb`.
- Remaining limit: `close_verification` has no as-of. It reads the store and the report as they are
  now, including what was learned after the session, so it is for live gating only, never for a
  backtest or a replay of past decisions.
- Remaining limit: if a `suspect` report becomes unreadable, the step no longer knows the session
  was suspect. The next check of that session writes over it without re-checking the mismatched
  symbols first. `close_verification` refuses the session only while the file stays unreadable.
- A non-finite close counts within the check's 10 % unverified tolerance, so on a later-day run a
  single one no longer stops a pass (an infinite one used to read as a mismatch). It is listed as
  `unverified`, a non-finite stored close is refused by `close_verification`, and on a normal night
  it stops the exemption.
- The check runs on the previous session. The closes a decision would use (the session just ended)
  are not compared with NSE MCP that evening; only their provenance can verify them.
- Nothing calls `close_verification` yet: no daily step computes signals, orders or P&L. P1-09 and
  P1-10 must.

## Alternatives considered

- **Count lag nights as a pass.** A sample of 30 would look like a checked session.
- **Let lag nights reset the count.** Alternating lag and unreachable nights would never fail.
- **Check the whole list on `EQ` history.** 250 calls a night on a service that has a refusal stop.
- **Check the session two back, or run the check next morning.** A larger change to when the check
  runs; worth revisiting if NSE's timing stays like this.

## If a suspect session stays stuck

Owner acceptance (`checks/nse_mcp/accepted.json`) clears it only on a run whose check also passes. A
re-run the same evening is usually a lag night and still fails; the next day's run clears it. A session
with no stored closes needs its closes restored first.

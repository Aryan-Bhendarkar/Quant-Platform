# ADR 0017: Low-rate automated access to NSE and NSE Indices websites

- Status: accepted
- Date: 2026-12-12
- Decided by: the owner (Aryan), 2026-12-12
- Amends: ADR 0013 (Context, "code must not download bhavcopy files"), ADR 0014 (Context, "NSE
  forbids automated downloads from its website"), `docs/research/price-history-source-problem.md`
  section 2.1, `docs/research/nse-website-features.md`
- Evidence: `docs/research/nse-web-access-probe-2026-12-12.md`

## Context

Until today the project rule was absolute: *never automate downloads from nseindia.com or
niftyindices.com, by script or browser agent*. It came from NSE's Terms of Use, which prohibit
"systematic or automated data collection (including scraping, data mining, data extraction and
data harvesting)" without NSE's "express written consent". The rule was cheap to keep while the
only thing we wanted from NSE was bulk price history, where ADR 0014 found a licensed-free
third-party route (TejHQ, NSEDATA4ME) that needs no NSE requests at all.

It has since become expensive. Everything NSE publishes that has **no** third-party copy is now
an owner download: 22 years of corporate actions, the delisted-company list, symbol and name
changes, surveillance flags, and — the one that blocks money work — the circular archive that
holds the history of the exchange transaction charge. P0-03 can price no trade before
**2023-07-01** because that history is missing, which makes all three `must_include_periods` in
`config/validation.yaml` (2008, 2020, 2022) unpriceable and blocks P1-03's walk-forward against
about 22 years of available prices. Under the old rule the only way out was a human opening a
browser dozens of times.

The owner's position, recorded here as the decision-maker: this is one person's personal research
account on one residential connection, and a handful of requests a minute for files a person is
plainly allowed to download by hand is not the "systematic data harvesting" the terms are aimed
at. The owner accepts the residual risk, which is theirs to accept — the IP, the account and any
consequence of a block are the owner's.

**The terms have not changed, and this ADR does not claim they permit what follows.** It records
that the owner has weighed a rule written for bulk scraping against a use that is indistinguishable
from careful manual use, and chosen to allow the latter under hard limits. That is a risk
acceptance, not a reinterpretation.

Measured today, 2026-12-12, with one honest request per URL and 16–20 s between them:

| Request | Result |
|---|---|
| `GET nsearchives.nseindia.com/content/circulars/CMTR71775.pdf` | HTTP 200, `application/pdf`, 176,256 bytes |
| `GET www.nseindia.com/api/circulars` | HTTP 200, `application/json`, 178 rows |

No cookie handshake, no browser impersonation and no `Referer` were needed. The circular index is
machine-readable and takes `fromDate`/`toDate`, and each row carries `cirDate`, `circDepartment`,
`sub` (the subject line) and `circFilelink` (a direct archive URL). So the transaction-charge
history can be found by reading subject lines over a date range and downloading only the few
circulars that match — tens of files, not thousands.

## Decision

1. **Automated requests to NSE and NSE Indices websites are allowed**, for files and endpoints a
   person could reasonably fetch by hand, at a rate that stays below any plausible nuisance
   threshold.
2. **The budget is at most 4 requests per minute** — one request, then wait at least 15 s — made
   **one at a time**, never concurrently, from a single process. At most 60 NSE requests in one
   command run.
3. **Every NSE request goes through `qp.data.nse_web.ThrottledTransport`.** No module may call
   `urllib`, `httpx` or a browser tool against an NSE host directly, and the Playwright tools are
   not a way around the budget. A leakage-style test enforces the first half of this.
4. **Cache and never re-fetch.** Downloads are stored under `QP_DATA_DIR/raw/nse/` with a
   manifest, and a file we already hold is never requested again.
5. **Identify honestly.** One stable `User-Agent` (`qp-data/<version>`), no browser
   impersonation, no User-Agent rotation, no proxy, no IP rotation, no cookie replay harvested
   from a real browser session.
6. **A block is a stop, not an obstacle.** On HTTP 401, 403, 429, a captcha or an empty body where
   content is expected, the run raises `NseBlockedError`, stops immediately, and the session writes
   the refusal under "Blocked" in `docs/HANDOFF.md`. Nothing retries, backs off and tries again,
   or changes headers to get a different answer.
7. **Bulk backfills stay owner downloads.** Anything in the hundreds or thousands of files — the
   ~5,450 historical bhavcopy files above all — is still out of bounds for code. ADR 0014's
   third-party history route is unchanged: we do not start downloading price history from NSE.
8. **No account, no login, no paid-only content.** Only what NSE serves anonymously.

Unchanged by this ADR: the NSE **MCP** limit of ≤ 1 call per second with caching, and the rule
that we never run a third party's downloader (NSEDATA4ME's `sync`).

## Consequences

Easier:

- **P0-16 stops being an owner download.** The circular index is searchable by date range, so a
  session can find the transaction-charge circulars itself, download the few that matter, cite
  each one, and leave only the protected `config/costs.yaml` edit for owner mode. That is the
  shortest path to unblocking P1-03.
- The P0-13 reference files (delisted list, symbol and name changes, `EQUITY_L.csv`, corporate
  actions by year, trading holidays, `REG_IND`) become refreshable by the daily run instead of
  going stale between owner sessions.
Explicitly **not** easier, to settle a question this ADR could otherwise be read as reopening:
P0-13's ~60 dated verification bhavcopy files stay owner downloads. The request count is inside
clause 2, but those files are the one category that would put NSE-sourced rows into
`prices_daily`, and ADR 0014 keeps price history on the third-party route. `docs/owner-downloads.md`
and `docs/HANDOFF.md` say the same.

Harder, and what to watch:

- **One careless loop is a ban**, and a ban is not a build failure we can fix: it takes out the
  owner's residential IP for an unknown period and for every other use of the site. Clause 3
  exists so there is exactly one place where the rate lives, and clause 6 so a refusal is never
  argued with. Any change to the budget needs a new ADR.
- The friction that used to stop a bad idea is gone. "Fetch it from NSE" is now the lazy answer to
  every missing-data problem, and it is still the wrong answer for anything bulk, anything a
  third-party copy already covers, and anything where a licensed source exists.
- NSE can change its mind without notice, by terms or by technical block, and the endpoints used
  here are undocumented internal APIs with no stability promise. Code must treat a shape change as
  a refusal, not parse defensively around it.
- Headers that work today may stop working. If NSE begins refusing an honest `User-Agent`, clause 5
  makes that a refusal: the affected downloads go back to being owner downloads, and we do not
  dress the client up as Chrome to get in.
- **A block must not be retried by the scheduler.** `NseBlockedError` stops the run it happens in,
  but `qp run daily` is started by Task Scheduler and re-processes pending sessions, so an NSE
  step wired into the daily run would re-send a refused request on the next firing — an automated
  retry loop against a host that just said no, which clause 6 forbids. Nothing in the daily run
  makes NSE website requests today, so this is prospective. The first ticket that adds one must
  also persist an "NSE refused us" flag that short-circuits NSE steps until the owner clears it;
  that is an acceptance criterion on P0-16.
- Clause 3 is enforced by a test that greps `src/`, `pipelines/`, `scripts/` and `research/` for
  NSE host names. It catches an honest second route, not a determined one: a split string, an
  f-string or a host read from configuration would pass. It is a tripwire, not a guarantee.
- Clause 4's cache is keyed on the file name under `raw/nse/`, not on the URL. Two different URLs
  ending in the same file name would collide; callers that fetch from more than one archive path
  must pass an explicit `name`.

## Amendment 2026-12-13: the P0-13 verification files

The owner asked for the missing files to be downloaded slowly, one at a time. That includes P0-13's
69 dated bhavcopy files, which the Consequences above had kept as owner downloads. They may now be
fetched with `qp data fetch`, under every limit in this ADR.

This does not move price history onto NSE. The files go to `inbox/verification/`, are used to check
the third-party rows, and the history in `prices_daily` still comes from ADR 0014's route. Anything
in the hundreds of files is still an owner download.

The pace and the one-request slot are also held on disk now, so they apply across commands and not
only within one.

## Alternatives considered

- **Keep the absolute ban.** Honest and zero-risk, but it leaves P1-03 blocked behind a human
  clicking through a circular archive, and leaves every NSE-only reference file stale.
- **Ask NSE for written consent.** The correct route and still worth doing (it is already an open
  question in `price-history-source-problem.md` section 5). Rejected as the *only* route because
  an unanswered email blocks the build indefinitely; it stays open in parallel.
- **Buy an NSE Data & Analytics licence.** Priced for institutions; personal-research coverage is
  unclear. Out of proportion for a handful of circulars.
- **A higher rate (1–2 requests/second, as the MCP allows).** Fast enough to matter only for bulk
  work, which clause 7 forbids anyway, and it is the rate at which polite access becomes
  scraping. Rejected.
- **Drive a real browser with Playwright instead.** Heavier, slower, harder to rate-limit, and it
  works by looking like a human rather than by being modest — which is the thing the terms object
  to. Rejected; clause 3 forbids it for NSE hosts.

## Amendment 2026-12-22: the refusal is remembered across runs

Clause 6 now has a mechanism: `state/nse_refusal.json` under `QP_DATA_DIR` (host, status, time, run
id; written atomically), checked by every NSE website caller (not the MCP server, see P0-25). It does not expire: the owner clears it with
`qp data nse-clear` (ADR 0021, proposed). The budget in clause 2 is unchanged.

# P0-16: Backfill the dated cost table toward 2005

- Phase: 0
- Status: done (rates applied 2026-12-13, PR #18; open items moved to P0-18, P0-19, P0-20)
- Depends on: P0-03
- protected: owner-mode
- Spec: docs/architecture/system-spec.md §6, §15; ADR 0015; ADR 0017; config/validation.yaml

## Goal

`charges()` prices a trade on any session the price history covers, using the rate that was
actually in force, so the §15 backtest gate can run over its full window.

## Why this exists

P0-03 built the cost model against Angel One's calculator, which has **no date input**: only the
regime in force on 2026-12-12 could be verified. The dated table therefore starts late, and
`charges()` raises `CostsError` for every date before **2023-07-01** — the earliest `exchange_fee`
block, which is the binding constraint.

Earliest block per component today:

| Component | Earliest block | Verified |
|---|---|---|
| `exchange_fee` | 2023-07-01 | 2024-10-01 block only |
| `stamp_duty` | 2020-07-01 | current regime |
| `brokerage`, `depository.dp_charge` | 2019-10-01 | current regime |
| `gst` | 2017-07-01 | current regime |
| `stt` | 2013-06-01 | current regime |
| `sebi_fee`, `ipft_fee` | 2013-04-01 | current regime |

Consequences: P0-12 gives roughly 22 years of prices against 3.4 years of cost coverage; all three
`must_include_periods` in `config/validation.yaml` (2008-09, 2020, 2022) are unpriceable; the
12-year minimum history cannot be met. **P1-03 is blocked on this ticket.**

## The hard rule

**Never invent or interpolate a rate.** Every block added must cite a specific NSE circular, SEBI
notification or Finance Act in a comment beside it — circular number and date, not "around 2014".
Mark every backfilled block `UNVERIFIED` in the config: the calculator cannot check history, so a
circular citation is the only evidence available short of a contract note from that year.

Where a rate cannot be sourced, **leave the gap** and let `CostsError` fire. A wrong historical
rate silently misprices a backtest and is strictly worse than a refusal. Partial backfill is a
valid outcome: moving the earliest priceable date from 2023-07-01 to 2013 is worth having even if
2005-2012 stays unpriceable.

## Where the sources come from (changed by ADR 0017, 2026-12-12)

This ticket used to be blocked on owner downloads, because the project forbade any automated
request to nseindia.com. **ADR 0017 lifted that**: a session may now fetch NSE's circular archive
itself at 4 requests a minute through `qp.data.nse_web.nse_transport()`.

Verified on 2026-12-12 (`docs/research/nse-web-access-probe-2026-12-12.md`):

- `GET https://www.nseindia.com/api/circulars` returns JSON, takes `fromDate`/`toDate`, and each
  row carries `cirDate`, `circDepartment`, `sub` (the subject line) and `circFilelink` (a direct
  archive URL). So the right circulars can be **found** by reading subject lines over a date
  range, not guessed by number.
- `GET https://nsearchives.nseindia.com/content/circulars/<name>.pdf` serves the PDF directly,
  HTTP 200, no cookie handshake, honest `User-Agent` accepted.

Budget for the whole search: roughly 88 quarterly index calls from 2005 plus the matching PDFs.
Split it across runs — ADR 0017 caps one run at 60 NSE requests. **A 403 or 429 is a stop:** write
it under "Blocked" and fall back to owner downloads for the rest; do not retry or change headers.

Secondary sources (broker blogs, comparison sites) remain **not** acceptable evidence: they are
undated, frequently wrong about old slabs, and cannot be cited as a circular.

The owner is still needed twice: to **approve the candidate list** before any block is written
(automating the download removed the check that used to come from a human fetching each PDF), and
for the `config/costs.yaml` edit itself, which is protected (`protected: owner-mode`). So the work
splits: any session can do the search, the download and the evidence note; the owner approves which
circulars count; owner mode writes the blocks.

## Acceptance criteria

- [x] **First item: source the 2023-07-01 `exchange_fee` boundary itself.** The ₹325-per-crore
      rate is right for that era, but no circular is cited for the start date, and 0.00325% long
      predates 2023 — so the "earliest priceable date" the repo now advertises rests on an
      invented boundary. Sourced coverage really begins at the 2024-10-01 block. The one circular
      that fixes this probably pushes coverage back several years at once, so it is the cheapest
      win in this ticket.
- [x] Search the circular index over 2005-01-01 to today in quarterly windows, keep rows whose
      subject names transaction charges (and the capital-market or membership departments), and
      write the candidate list — circular number, date, subject, link — into
      `docs/research/` before downloading anything.
- [x] **Prove the index windows were complete.** *Moved to P0-18.* The endpoint caps a response (178 rows for an
      unparameterised call) and echoes `fromDate` / `toDate`. For every window, assert the echoed
      range is the one asked for and that the row count is below the cap; if a window might have
      been truncated, split it and retry. A silently short window drops a boundary, the earlier
      block gets extended across it, and the result is a wrong rate with a correct-looking
      citation — the worst failure available here. Treat an unexpected response shape as a refusal
      (ADR 0017), not something to parse around.
- [x] Download only the matching PDFs through `nse_transport()` / `qp.data.nse_web.fetch()`, which
      caches under `QP_DATA_DIR/raw/nse/` and appends a manifest row per file.
- [x] Read the **effective date out of the PDF body**, not `cirDate`: a circular is usually dated
      weeks before the rate changes. A block whose `effective_from` came from the index row is a
      bug.
- [x] **Check for supersession before writing a block.** NSE routinely defers or revises a charge
      before its stated start date, so one PDF's "with effect from" can be a boundary that never
      happened. For each candidate, scan forward to the next transaction-charge circular and
      confirm nothing withdrew, deferred or replaced it. Record what you checked.
- [x] **Capture enough to re-check the citation without re-downloading:** per block, the circular
      number and date, the **segment** (capital market, not F&O) and the **unit** the rate is
      quoted in (per crore of turnover, and any slab), the verbatim sentence with its page number,
      and the PDF's SHA-256 from the manifest. A rate without its unit and segment is a guess
      with a reference attached.
- [x] **Make `UNVERIFIED` machine-readable**, not only a YAML comment: a backfilled block carries
      a field the code can read, so a tear sheet can say which part of a backtest was priced from
      an unverified historical rate, and a future gate can refuse to lean on one. Today it is a
      comment, so nothing downstream can tell.
- [x] **The owner signs off the candidate list before any block is written.** Under the old rule
      the owner physically fetched each PDF, which was the check on *which* circular got used;
      automating the download removes that check, so it is replaced explicitly rather than
      dropped. Write the list, stop, ask.
      (Sign-off: the owner delegated the list to the supervising session, recorded in
      `p0-16-circular-search-2026-12-13.md`, and approved applying these blocks on 2026-12-13.)
- [x] For each approved circular, add a dated block to `config/costs.yaml` with the citation above,
      marked `UNVERIFIED`.
- [x] **A block is a stop that survives the next scheduled run.** *Moved to P0-19.* If an NSE request is refused,
      persist the refusal in `state.duckdb` so NSE steps short-circuit until the owner clears it.
      Without this, Task Scheduler re-fires `qp run daily`, the pending session is re-processed,
      and we re-send a request to a host that just returned 403 — an automated retry loop, which
      ADR 0017 clause 6 forbids.
- [x] `EARLIEST_PRICEABLE_DATE` in `tests/test_costs.py` is updated to whatever the backfill
      achieves, and `test_earliest_priceable_date_is_pinned` still passes.
- [x] `test_validation_gate_periods_are_not_yet_priceable` is inverted (gate periods now price) or
      narrowed to the periods still uncovered — never deleted while a gap remains.
- [x] A test per backfilled regime boundary: the rate on the day before and the day of each
      `effective_from` differ as the circular says.
- [x] ADR 0015's Consequences bullet is updated with the new earliest priceable date, or a short
      follow-up ADR records what could not be sourced and why.
- [x] `scripts\windows\check.ps1` passes.

Progress 2026-12-13: exchange fee from 2005-09-20, IPFT from 2006-12-01, STT from 2005-06-01,
stamp duty (Karnataka) from 2005-01-01. What has no source is marked `assumed` under ADR 0019.
Earliest priceable date 2005-09-20.

ADR 0019 (owner delegated the choice, 2026-12-13) supersedes "The hard rule" above: a gap may be
filled by a value marked `assumed`.

Moved to follow-up tickets: P0-18 (index windows complete), P0-19 (NSE refusal across runs),
P0-20 (hand reconciliation per gate window, contract note). The 2005-01-03 to 2005-09-19 window
stays unpriced (owner decision, 2026-12-17).

Still open, no ticket yet:
- capital-gains tax before 2008-04-01 (short-term) and 2018-04-01 (long-term), now needed by
  backtests of those years.

## Real-data check

- [x] *Moved to P0-20.* Price one trade in each `must_include_periods` window and reconcile the breakdown by hand
      against the cited circulars. Paste the arithmetic in the PR.
- [x] *Moved to P0-20.* If the owner has a contract note from any backfilled year, reconcile against it and upgrade
      that block from `UNVERIFIED` to contract-note-verified.

## Out of scope

- Capital-gains tax history before 2008-04-01 (STCG) and 2018-04-01 (LTCG): the current blocks
  already cover every FY the owner can have traded, and `tax()` is bucketed by `sell_date`.
- Brokerage before 2019-10-01: the owner's Angel One account did not exist. If a backtest needs
  pre-2019 brokerage, use the 2019-10-01 block's rates and say so in the tear sheet, or add a
  block citing Angel One's own historical pricing page — not a guess.

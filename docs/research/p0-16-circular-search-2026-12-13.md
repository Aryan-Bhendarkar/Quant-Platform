# Searching NSE's circular archive for cost rates (2026-12-13)

How the candidate list in `p0-16-circular-candidates-2026-12-13.md` was produced, what the index
turned out to be like, and what it still cannot tell us. About 115 NSE requests in all, including calibration and re-runs, paced at 4 a
minute under ADR 0017.

## The headline for P0-16

**The rates exist and are findable.** The archive goes back to 2005-01-03, and the search turned up
circulars that set cash-equity charges directly, including:

| Circular | Date | Subject |
|---|---|---|
| NSE/faac/6665 | 2005-09-20 | Reduction in Transaction charges payable in respect of Capital Market Segment |
| NSE/faac/13028 | 2009-09-07 | Reduction in Transaction charges payable in respect of Capital Market Segment |
| NSE/faac/13286 | 2009-10-20 | SEBI Circular on Revision of transaction charges by the stock exchanges |
| NSE/faac/6164 | 2005-05-20 | Change of rates of Securities Transaction Tax - CM Segment |
| NSE/faac/7526 | 2006-05-26 | Change of rates of Securities Transaction Tax - Capital Market Segment |
| NSE/memb/8728 | 2007-03-28 | SEBI Turnover Fee |
| NSE/faac/8337 | 2007-01-05 | Revision in Contribution towards NSE Investor Protection Fund Trust |

Those are the same components `config/costs.yaml` holds: `exchange_fee`, `stt`, `sebi_fee`,
`ipft_fee`, `stamp_duty`. So the 2023-07-01 wall in the cost model is a research task now, not a
blocked one. **No rate has been read yet** — these are subject lines.

## Method

- `qp data circulars search --from-year 2005`, one year per window, each year read twice and
  unioned, windows overlapping by 3 days.
- 131 candidates out of **76,924 circulars** across 22 years.
- Filter: keep any subject naming a charge, levy, duty or fee; drop subjects naming a segment we
  do not trade, and drop desks that only serve such segments. Both filters are **denylists**, so
  anything unrecognised is kept for a human to read.

| Year | Circulars | Year | Circulars | Year | Circulars |
|---|---|---|---|---|---|
| 2005 | 1,295 | 2013 | 2,987 | 2021 | 3,995 |
| 2006 | 1,297 | 2014 | 3,082 | 2022 | 4,205 |
| 2007 | 1,689 | 2015 | 2,965 | 2023 | 4,937 |
| 2008 | 1,832 | 2016 | 2,443 | 2024 | 5,826 |
| 2009 | 1,974 | 2017 | 2,695 | 2025 | 6,109 |
| 2010 | 2,870 | 2018 | 3,179 | 2026 | 5,822 |
| 2011 | 3,032 | 2019 | 3,222 | | |
| 2012 | 2,737 | 2020 | 3,733 | | |

## What the endpoint is actually like

Five things had to be measured rather than assumed. Each one would have produced a wrong or short
list if guessed.

### 1. A misspelled parameter is answered, not rejected

`?fromDate=01-01-2008&toDate=31-03-2008` returns 516 rows spanning Q1 2008. `?from_date=...&
to_date=...` returns **178 rows spanning the last seven days** — HTTP 200, no error, and the
response echoes its own substituted window.

A session using the snake_case spelling would have searched nothing, found no transaction-charge
circular, and reported with a straight face that none exists. `index()` therefore asserts the
echoed range equals the requested one and refuses the whole result otherwise.

### 2. No row cap near a year's worth

6,788 rows came back for 2026, 1,832 for 2008, 1,295 for 2005. An earlier guess of a 500-row cap
would have split every window needlessly. The splitter is kept as a safety net, set above the
largest response seen.

### 3. `nseindia.com` now 301-redirects to `nseindia.in`

On 2026-12-12 the `.com` URL answered 200 directly. On 2026-12-13 it returned HTTP 301 to
`www.nseindia.in`. The no-redirect rule caught it on the first real request.

A permanent redirect to another NSE host over HTTPS is a **moved resource**, not a block, and the
two need opposite responses — update a constant, or stop and tell the owner. They are separate
exceptions now (`NseMovedError`, `NseBlockedError`). Still never followed: following a redirect
leaves the host check behind.

### 4. Duplicate rows, and the same circular with a `null` link

2026 Q1 returned 1,644 rows for 1,441 distinct circulars. All 191 repeated display numbers pointed
at the **same URL**, so deduplication loses nothing.

But circulars 75950 and 77812 each came back twice in one search — once as `NMF75950.zip` /
`CML77812.pdf`, and once as `null75950.null` / `null77812.null`. Keying on the URL counted one
circular as two and would have tried to download a URL that cannot resolve. Identity is the
**display number**; a `null` link means the circular exists but this row cannot address its PDF.

### 5. One read can silently omit a circular

This is the one that cannot be fixed, only mitigated. `NSE/CML/72481` (late January 2026) came back
in a full-year read and **not** in the half-year read covering January — and on a later attempt the
reverse. It is one circular in ~5,821, and nothing in a single response reveals it.

Repeated whole-year reads gave 6,788 / 6,787 / 6,787 raw rows with the distinct set identical at
5,821 every time, so the unique set is stable within a read; the flapping is at the margin.

Mitigation: each year is read twice and unioned, and windows overlap by 3 days. **Consequence: this
list cannot be certified complete from this endpoint alone.** Reading twice makes a miss unlikely,
not impossible. For a table that prices every backtest, that limitation belongs in the record.

## What this does not establish

- **No rate has been read.** Every row is a subject-line match. Some will be F&O after all, some
  clarifications, some later deferred or withdrawn.
- **`cirDate` is not the effective date.** It is the publication date, typically weeks earlier.
- **Supersession is unchecked.** NSE routinely defers or revises a charge before its stated start,
  so a "with effect from" can name a boundary that never happened.
- **Segment and unit are unrecorded.** The charge is quoted per crore of turnover and differs by
  segment and historically by slab. A rate without its unit is a guess with a reference attached.
- 41 of the original 172 were dropped as non-cash. That filter is a denylist and will need
  revisiting if a dropped circular turns out to have covered the cash market too.

## Next, in order

1. **The owner approves the candidate list.** Under the old rule the owner fetched each PDF by
   hand, which was the check on *which* circular got used; automating the download removed that
   check, so it is replaced explicitly (P0-16 acceptance criteria).
2. Download the approved PDFs through `qp.data.nse_web.fetch()` — cached, manifested, hashed.
3. Read each one: effective date from the body, segment, unit, the verbatim sentence with its page
   number, and the PDF's SHA-256.
4. Check forward for supersession before writing any block.
5. Owner mode writes the blocks into `config/costs.yaml`, marked machine-readably as unverified.

Step 1 is the gate. Nothing after it should start until it is done.

## Approval (2026-12-13, under the owner's delegation)

The owner asked the supervising session to decide. 56 of the 131 candidates are approved for
download: those whose subject sets or changes a transaction charge, STT, SEBI turnover fee,
investor-protection contribution or stamp duty rate. Dropped: file formats, reports, statements,
refunds of excess tax, co-location, penalties, waivers and clarifications. The other 75 stay in the
candidate list and can be added if a rate cannot be explained without them.

No block goes into the cost table until each PDF has been read and checked for supersession.

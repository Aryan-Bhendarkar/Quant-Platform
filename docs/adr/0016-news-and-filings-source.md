# ADR 0016: News and filings source: hand-dropped exchange files now, licensed feed if it earns it

- Status: accepted (2026-12-13, decided under the owner's delegation)
- Date: 2026-12-12
- Evidence: `docs/research/p0-07-news-source-evaluation-2026-12-12.md`
- Unblocks: P0-07. Related: ADR 0014 (sourcing style), spec sections 8 and 10.

## Context

P0-07 needs a daily stream of announcements, filings and results for the Nifty 200, with a real
timestamp, to build a point-in-time dataset for Phase 4. The intended source (NSE's Companies ->
Announcements page, `nse-website-features.md`) cannot be automated: CLAUDE.md forbids scripted or
browser-agent downloads from nseindia.com, and NSE's Terms of Use prohibit automated collection.

Findings:
- NSE's official MCP servers have no announcement, filing or results tool (only `get_corporate_actions`,
  an ex-date calendar). Not a source for P0-07.
- BSE terms are **unverified**: its site returned 403 to our fetcher and I did not work around that.
  BSE sells a corporate-data licence; pricing is unconfirmed (about ₹75,000 per year per a pricing
  sheet seen only in search results; forum claims run higher).
- TrueData lists a real-time NSE and BSE Corporate Announcements API, licensed for personal use of
  a single subscriber, price unpublished, replay and storage terms unstated.
- The remaining aggregators either scrape the exchange (passing the breach on to us) or show no
  licence.
- The whole news dataset falls after `holdout.start` (2025-01-01); see the proposal
  `docs/proposals/2026-12-12-news-data-and-holdout.md`.

Every option has a material problem: the free sanctioned route costs owner time and may leave holes;
the automated routes cost money or have unread terms.

## Decision

1. **Primary: hand-downloaded exchange announcement files through the P0-10 inbox.** The owner
   downloads the announcements file (by hand, which CLAUDE.md allows), drops it in
   `A:\qp-data\inbox\`; `qp data inbox` files it unchanged and logs its SHA-256. The news job
   parses the file, keeps Nifty 200 rows, and stores them. A weekly drop is enough if the page's
   date-range download covers seven days (to be tested by the owner).
2. **Fallback and upgrade: a licensed vendor feed (TrueData Corporate Announcements API first),
   adopted only after** a written price, and written confirmation that an individual may store
   the data for personal research and replay past days with original timestamps. If it is adopted, it
   is a new ADR, not an edit of this one.
3. **Not used:** any script, browser agent or reseller that scrapes nseindia.com; any BSE automation
   until the owner has read BSE's terms and recorded the result in the evaluation note. A free,
   sanctioned NSE MCP announcements tool replaces (1) the day it exists.

### Stored schema (rule: prompt change = new feature version)

`raw_announcements`: `source`, `source_id`, `symbol`, `isin`, `category`, `subject`, `text`,
`attachment_url`, `published_at` (source-assigned, IST, never edited), `published_at_precision`
(`second`/`minute`/`date`), `ingested_at` (our clock, set once), `file_sha256`, `content_sha256`.
Insert-only. A re-upload is a new row linked by `source_id`.

`news_features`: key (`source_id`, `prompt_version`); `schema_version`, `model_id`, `computed_at`,
features JSON validated by Pydantic. A new prompt adds rows; old rows stay.

### `received_at` integrity

- Two clocks, never merged: `published_at` from the source and `ingested_at` from us. Never "now" in
  place of `published_at`; never a back-dated `ingested_at`.
- A row with no source timestamp is rejected. A date-only source is stored with precision `date`
  and treated as known at the end of that date.
- `ingested_at - published_at` under about 1 day is "captured live". Larger is "backfilled". Gates and
  point-in-time claims use captured-live rows, or state the dependence on source timestamps.
- A source that cannot show the original time after a late fetch is rejected for that reason.
- Features computed by a later model over old text are retro-computed (`computed_at` far after
  `published_at`). They need a leakage test and are kept out of gates unless tested.

### Batching and plan limits

Rule-based removal of routine subjects, then subject plus short text (PDF text only for results,
board outcomes, M&A, ratings, litigation, regulatory). About 300 tokens per item, at most about
100 items per call: one call on a normal day, two or three on results days. Calls, tokens and
duration are logged per run. Volume (estimated 50 to 150 per day) and Pro limits are unverified
and are measured in week one. Local FinBERT stays the fallback (spec section 10).

### Failure behaviour

Ingest and enrichment are separate. Ingest never calls Claude. Enrichment works on rows lacking a
`news_features` row for the current `prompt_version`, retries them next run, bisects a failing batch,
and swallows its own exceptions so the other daily steps run. The decision engine left-joins
`news_features`; missing means no news feature.

## Consequences

- Easier: starts this week at no cost; stays inside CLAUDE.md and NSE's terms; the inbox code already
  exists; raw files with hashes give an audit trail; prompts can be re-run over history.
- Harder: depends on a person with a day job. A skipped day with no weekly catch-up is a permanent
  hole. The P0-07 seven-day real-data check needs the owner's drops; the acceptance wording
  "fetches the gap" becomes "ingests the files dropped, and reports the days with no data".
- Not delivered by this route: a same-evening feed for the P2-12 pre-open veto. That needs the
  licensed route by Phase 2; budget for it if the veto earns its place.
- The collected rows lie inside the locked holdout window. Until the owner decides the proposal,
  the data is logged but treated as unavailable to research.
- Watch: file layout changes on the exchange page; cost per day of owner effort (log the days
  dropped); whether the first manual file carries a broadcast time.
- Ticket P0-07 acceptance text should change (fetch becomes ingest from inbox); the owner edits it
  after accepting this ADR.

## Alternatives considered

- Script or browser agent on nseindia.com: forbidden by CLAUDE.md and NSE Terms of Use.
- NSE MCP: sanctioned but has no announcements tool; revisit if NSE adds one.
- BSE page or unofficial BSE API by script: terms unread; held, not rejected.
- BSE corporate-data licence: price (about ₹75,000 per year at best, unverified) is far above the
  budget of a ₹25k account.
- TrueData as primary: best automated lead, but price, replay and storage terms are unknown; it is the
  fallback pending a quote.
- Resellers (Zyla, RapidAPI, MarketMaker, Tapetide) and the Apify actor: no licence shown, or they
  scrape NSE; the breach is inherited.
- SEBI portals: do not host listed-company announcements.
- Company IR pages and RSS: 200 layouts, delayed, weak timestamps.
- News sites and Google News RSS or GDELT: not the filing record; possible later add-on.
- No news job (drop P0-07): the spec makes news optional for the decision engine, so this is a
  real option if the owner will not do drops and will not pay.

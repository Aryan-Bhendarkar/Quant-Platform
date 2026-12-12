# Research: where P0-07 can get Indian corporate announcements and filings

- Date: 2026-12-12
- Blocks: P0-07 (news and filings logger); through it the Phase 4 news features and P2-12
- Related: ADR 0016 (draft), ADR 0014, `docs/research/nse-mcp-evaluation.md`
- Method: public terms pages and vendor pages read where the host allowed it; nothing fetched from
  nseindia.com or niftyindices.com. Anything not read is marked **unverified**, with what would settle it.

## 1. The conflict

`docs/research/nse-website-features.md` names Companies -> Announcements (nseindia.com) as the
source. CLAUDE.md forbids automating downloads from nseindia.com. The NSE Terms of Use prohibit
"systematic or automated data collection (including scraping, data mining, data extraction and data
harvesting)" (quoted from `price-history-source-problem.md` section 2.1; the live page did not answer
when I tried to re-read it on 2026-12-12, so the wording is second-hand). So the ticket cannot be built as
written, and no ADR records an alternative.

## 2. What we need from a source

| # | Requirement | Why |
| --- | --- | --- |
| N1 | Covers every Nifty 200 stock (by symbol or ISIN), announcements, results, filings | The universe is point-in-time Nifty 200 |
| N2 | A timestamp assigned by the exchange or source, not by us, at second or minute precision | Rule 1: when it became knowable |
| N3 | Past days can be fetched later with the original timestamp intact | Missed day must not be back-dated or "now" |
| N4 | Terms permit this use (personal, automated or manual, stored) | Rule 7 spirit; owner must not be in breach |
| N5 | Low cost, low daily owner effort | ₹25k starting capital; owner has a day job |
| N6 | Raw text or PDF link we can store with a hash | Reproducibility; `prompt_version` re-runs |

## 3. Candidates

| Candidate | Coverage | Timeliness | Timestamp integrity | Terms | Cost | Verdict |
| --- | --- | --- | --- | --- | --- | --- |
| **NSE MCP servers** (`nse-bhavcopy`, `nse-cm-market`) | Tool lists (25 + 18) contain **no announcement, filing or results tool**. Closest is `get_corporate_actions` | n/a | `get_corporate_actions` gives ex-date and raw "purpose" text, not a disclosure time | Sanctioned (official, free, "educational and research") | Free | **Not viable for P0-07.** Useful only as a corporate-action cross-check, already planned |
| **NSE website, by script or browser agent** | Full | Real time | Good (exchange time) | **Forbidden** (CLAUDE.md; NSE Terms of Use) | Free | **Rejected, not negotiable** |
| **NSE website, by hand** | Full (filter to Nifty 200 on our side) | Same day | Exchange time on the page. Whether a CSV export includes a time column: **unverified** (settle by the owner downloading one) | Manual download allowed per CLAUDE.md and `owner-downloads.md` | Free | **Viable. Costs owner effort.** See 3.1 |
| **BSE announcements page / unofficial BSE API** (`bseindia.com`) | Most Nifty 200 companies file to both exchanges (same filing as NSE) | Real time | Exchange time | **Unverified.** Our fetcher got HTTP 403 on `bseindia.com/static/about/Terms_condition.htm` and `.../market_data_products.html`; I did not work around the block. A web search surfaced no explicit anti-scraping clause but that is not a reading of the terms. BSE sells a corporate-data feed separately, which implies bulk use is meant to be licensed | Free (page) | **Hold. Owner must read the terms.** Do not script until read |
| **BSE corporate data licence** (via BSE or Deutsche Boerse; vendors) | All BSE-listed | Real time | Exchange time | Licence agreement, XML/XBRL delivery (Deutsche Boerse page, per search snippet) | A BSE pricing sheet surfaced by search lists about ₹75,000/yr for "open-user websites and apps" (page not readable, **unverified**); forum posts claim ₹2.5 to 9 lakh/yr (anecdotal) | **Rejected on cost** against ₹25k capital |
| **TrueData Corporate Announcements API** | "Real-time exchange filings from NSE & BSE" | WebSocket under 200 ms, REST polling | Not stated. Replay of past days not stated | Page says licensed for "Personal / Proprietary Algo Trading, Charting, and Analysis use of a single Subscriber", elsewhere "Personal Charting Use of a Single Subscriber only" (inconsistent). Subscriber data must "remain strictly confined to the Subscriber's own use". Storage not addressed | **Not published** for this API. Plans from ₹1,699/month are for the market-data product. Sandbox via request form | **Best automated lead.** Needs a written quote and written confirmation that storing for personal research is allowed. Source: https://www.truedata.in/products/marketdataapi |
| **Other resellers** (Zyla, RapidAPI "India Corporate Announcements NSE", MarketMaker.in, Tapetide) | Claimed NSE and/or BSE | Varies | Unknown | Not stated on the pages read. Whether the reseller holds an exchange licence is unknown. Tapetide's free tier excludes announcements | Free trials to low | **Rejected until a licence is shown.** A reseller that scrapes the exchange passes its terms breach on to us |
| **Apify "NSE/BSE announcements" actor** (nexgendata) | NSE feed only (despite the name) | Scheduled | Has `announcement_date`, `announcement_time` (IST) and `scraped_at` | Page says it "reads NSE's corporate-announcements feed only", "not affiliated with or endorsed by NSE or SEBI". That is scraping NSE | $0.05 per record | **Rejected.** It is the forbidden route with a middleman |
| **SEBI** (`sebi.gov.in`) | Does not host listed-company announcements. Reg 30 disclosures go to the exchanges; SEBI hosts its own orders and circulars | n/a | n/a | Website Policy read: no automated-access clause; material may be reproduced "after taking proper permission by sending a mail" (https://www.sebi.gov.in/website-policy.html) | Free | **Not a source for P0-07.** SEBI orders against listed companies are a possible later add-on |
| **Company IR pages and RSS** | One page per company; 200 different layouts. LODR Reg 46 requires a website section but not a feed | Delayed, often after the exchange | The company's own page time, unauditable | Per-company, 200 terms to read | Free | **Rejected.** Cost of maintenance, weak timestamps |
| **News sites, Google News RSS, GDELT** | Press coverage, not filings | Minutes to hours | Publisher time | Per publisher; unread | Free | **Out of scope.** Could be a Phase 4 add-on; not the filing record |

### 3.1 The manual route, realistically

The inbox from P0-10 already exists to take hand-downloaded files, so the code path is cheap. The
issue is the person.

- **Daily:** log in nowhere, open the exchange's announcements page, set the date, press download,
  drop the file in `A:\qp-data\inbox\`. About 2 to 5 minutes once practised. On a bad day (travel,
  work deadline, illness) it does not happen. Expect one to three missed days a week to start.
- **Weekly batch:** if the page's date-range download covers 7 days (**unverified**; one test download
  settles it), one 10-minute session on Sunday gives the whole week. Then a missed weekday costs
  nothing in coverage, only in latency, and the data is not used live until Phase 2 anyway.
- **What a late drop does to honesty:** nothing, provided the file carries the exchange timestamp
  and we store our own fetch time separately (section 5). A file dropped on Sunday for Monday's
  announcements is stored with its Monday `published_at` and a Sunday `ingested_at`.
- **What a never-dropped day does:** it is a permanent hole in the dataset. The 7-day real-data check
  in P0-07 fails if the owner skips. This is the main risk of the route.
- Ceiling: it works for building the Phase 4 dataset. It cannot feed a pre-open veto (P2-12), which
  needs same-evening or next-morning data. That need comes later and can switch to a licensed
  feed then, funded by what the strategy has earned.

## 4. NSE MCP: the full finding

The project's two MCP servers expose these tools (names as loaded in this session; see
`nse-mcp-evaluation.md` for arguments):

- `nse-bhavcopy`: stock history, bulk quote, LTP by date, **corporate actions**, index history and
  valuation, market breadth and mood, movers, 52-week high/low, volatility, moving average, volume,
  price performance, compare, symbol search, cache status, `force_gc`.
- `nse-cm-market`: live quotes, gainers and losers, indices, SME, bonds, call auction, open and closing
  bell, market wrap, data status.

None returns announcements, board-meeting outcomes, results or filings. `get_corporate_actions` returns
`exDate`, `purpose` (raw NSE text), `actionType`, `adjustmentFactor`, only for events with an ex-date
in the range, so it is a calendar of splits, bonuses and dividends, not a disclosure stream. It
cannot give "company announced X at 17:42". I did not call either server for this note; the
conclusion rests on the tool schemas. **Open question for NSE:** whether an announcements tool is
planned. If one appears it becomes the primary source, because it is the one sanctioned,
free, official route.

## 5. Honest `received_at`: what each route allows

Two clocks must be stored, never merged:

| Column | Meaning | Who assigns it |
| --- | --- | --- |
| `published_at` | When the exchange or source released it (IST, with offset) | The source. We copy it and never alter it |
| `ingested_at` | When our code first saw it | Our clock, once, at insert; never updated |

Rules:
1. A row with no source-assigned timestamp is **rejected**, not given `ingested_at` as a stand-in.
   (A source that gives only a date is accepted with `published_at_precision = 'date'`, and treated as
   known from the end of that date.)
2. `lag = ingested_at - published_at`. Rows with lag under about 1 day are "captured live". Larger lag is
   "backfilled". Validation gates and any backtest that claims point-in-time must use captured-live
   rows only, or label the result as relying on source timestamps.
3. Source timestamps can be wrong or edited (exchanges sometimes re-upload a corrected PDF). Store the
   raw file hash and keep the first-seen version; a re-upload is a new row linked by `source_id`.
4. A source passes N3 only if the original time survives a late fetch. The manual route and the
   licensed feeds do if they show exchange time. A scraped page that shows "last updated" does not.

## 6. Volume and plan limits

- **Announcements per day:** I did not measure this (no fetch from NSE). Order-of-magnitude estimate,
  **unverified**: about 50 to 150 filings on a normal day for 200 large companies, 300 or more in
  results season, many of them routine (trading-window notices, newspaper publication, certificates).
  The first week of real files settles it.
- **Batching shape:** filter routine subjects by rule first (a small versioned list). Send subject plus
  the exchange's short description, and the first N characters of the PDF text only for results,
  board outcomes, M&A, rating, litigation and regulatory categories. About 300 tokens per item
  gives about 15k to 45k tokens a normal day. Cap each call at about 100 items. A normal day is one call;
  a results day is two or three, run in sequence. This is "one batch a day" in effect, with a split
  guard.
- **Pro plan limits:** Anthropic does not publish a fixed per-day message count, and I did not verify
  current limits. The design makes the cost measurable: log tokens and calls per run in the manifest
  and review after week one. If limits bite, the local FinBERT fallback in spec section 10 takes over.

## 7. Failure behaviour (spec section 10)

Supported by splitting ingest from enrichment:
- Ingest only writes raw rows. It cannot fail because of Claude.
- Enrichment selects rows with no `news_features` row for the current `prompt_version`. Any failure
  (timeout, CLI missing, schema invalid) leaves those rows pending, logs, and the next run retries
  them with the next day's. A bad batch is bisected so one poisoned item cannot block the rest.
- The step is wrapped so no exception reaches `qp run daily`; the decision engine reads
  `news_features` left-joined, so missing rows mean "no news feature", not an error.

## 8. Prompt versioning and the stored schema

`prompt_version` on every feature row, plus `schema_version`, `model_id` and `computed_at`. Key is
(`source_id`, `prompt_version`), so a new prompt adds rows and never overwrites. Raw text is kept
(not only the features) so a new prompt can be run over history.

Leakage warning: re-running a **later** model over **old** text gives it hindsight (the model has
read what happened to the company afterwards). Features with `computed_at` far after `published_at`
are retro-computed. They need their own leakage test and must not be mixed with live-computed rows
in a gate.

## 9. A second conflict found: the holdout

`config/validation.yaml` locks data from 2025-01-01. Every news row collected from now on is dated
after that, so under rule 5 the whole news dataset is inside the locked holdout and research may not
load it. Written up as `docs/proposals/2026-12-12-news-data-and-holdout.md`. This does not block
logging; it decides whether the logged data can ever be used for research.

## 10. Verdict

Every route has a material problem. See ADR 0016 for the recommendation: the manual drop through
the inbox as primary (zero cost, sanctioned, works this week, costs owner effort and may leave
holes), with a licensed TrueData feed as the upgrade path if a written quote and written
permission come back acceptable. BSE is held pending the owner reading its terms.

## 11. Open questions for the owner

1. Read BSE's website terms (https://www.bseindia.com/static/about/Terms_condition.htm) and
   `robots.txt` by hand and say whether automated, low-rate, personal fetching is allowed. Until then
   no BSE code.
2. Do one manual test download of the announcements page and report: columns present, whether there is a
   time-of-broadcast column, maximum date range, PDF link per row.
3. Email TrueData for a price for the Corporate Announcements API and written confirmation that
   an individual may store the data for personal research. Ask whether past days can be replayed with
   original timestamps.
4. Ask NSE (marketdata@nse.co.in, already in the owner-downloads email list) whether an announcements
   tool is planned for NSE MCP, and whether low-rate personal automated fetching of announcements
   can be permitted in writing.
5. Will you do a weekly drop, daily drop, or neither? If neither, say so now and the ADR should
   recommend a paid feed instead.
6. The holdout question in section 9.
7. Verify Claude Pro limits for `claude -p` on your plan after one week of token logs.

## 12. Process note

While researching, one request to a nseindia.com page was attempted by mistake (a subscription
product page, not a terms page) and was blocked by the auto-mode check before any request left. Nothing
from nseindia.com or niftyindices.com was fetched. An earlier attempt to read NSE's Terms of Use
(allowed) failed on timeout.

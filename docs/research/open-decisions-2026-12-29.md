# Open decisions: research and recommendations (2026-12-29)

For discussion. Nothing here is decided except sector data. Research only: no code or config changed,
not committed, not independently reviewed. "Pro practice" without a link is general practice as the
author understands it, not a checked source.

**Later corrections** are in `rules-rewrite-2026-12-29.md`, which wins where they differ: item 2
(cap NIFTYBEES only), item 3 (Rs 25,000 is the live ceiling, not paper), item 6 (do not move the
gate to excess returns with 0.6 unchanged).

## The short list, most blocking first

| # | Decision | My pick | Blocks |
|---|---|---|---|
| 1 | Sector data (decided) | Confirm; add a coverage check | Every share buy; a fair momentum test |
| 2 | Risk engine vs the ETF sleeve | Exempt the two ETFs from the 10% and sector caps | The trend filter can never be bought |
| 3 | Small account can never start | Let the first build ignore the 25% turnover limit | Paper trading |
| 4 | Unpriced or unverified holding | Sell BE; mark down only what cannot trade | Wiring orders |
| 5 | Stock splits missed | Refuse to open the holdout; no orders on ex-dates | Holdout; wiring orders |
| 6 | Sharpe without a risk-free rate | Add the 91-day T-bill; gate on excess return | Any honest pass or fail |
| 7 | Deflated Sharpe floor | Keep the house rule | Promotion |
| 8 | Holdout rules | One look; pass is a disaster check | The first look |
| 9 | Trend filter failed | Record it as failed; do not tune to pass | Next research step |
| 10 | Other risk rules | See below | Paper trading |
| 11 | Portfolio choices (P1-07) | Mostly keep; two changes | Paper trading |
| 12 | Demerger momentum rule | Accept as built | Nothing |
| 13 | NSE refusals (ADR 0021, 0023) | Accept both | Nothing |
| 14 | News call usage | Measure 5 nights, then cap | Nothing |
| 15 | Small items | See below | Little |

---

## 1. Sector data (decided): confirm the plan and the risk

**Plan:** NSE industry labels (four levels, use "Sector") plus a dated override list: symbol, sector,
from, to.

**Risk:** today's labels exist only for companies listed today. A 2008 company that later failed may
have no label, and unlabelled names are pooled against every sector cap. That quietly changes which
stocks a backtest can hold.

**Recommendation**
- Report label coverage of the universe for every month. Below 95% in any month, the momentum result
  is marked unreliable.
- Fill gaps from the old index constituent files where they carry an industry column (to be checked).
- Every override row has a source. `from` is the date the change was public, never earlier.

**Trade-off:** labels for old years stay partly hindsight. Paid point-in-time data would fix it.

[NSE industry classification](https://www.nseindia.com/static/products-services/industry-classification)

## 2. The risk engine blocks the ETF sleeve

**Decision:** should NIFTYBEES obey the per-stock cap? In the code, every buy except LIQUIDBEES is
capped at 10% and needs a sector. The trend filter holds one ETF and has a 40% capital share, so it
can never be bought as configured.

| Option | Safety | Honesty | Practice |
|---|---|---|---|
| Keep the cap | Safe but the sleeve is dead | Backtest holds 100%, live 0% | - |
| Exempt the two allowed ETFs from stock and sector caps | An index ETF is already diversified | Matches the backtest | Usual: limits are per asset type |
| A separate ETF cap | Tightest | Matches if the backtest uses it | Common |

**Recommendation:** exempt NIFTYBEES and LIQUIDBEES from the stock cap, sector cap and sector
requirement; give each its sleeve's capital share as its own cap. Volatility, turnover, cash and
kill-switch rules still apply.

**Trade-off:** one more rule to test; a wrong entry in the allowed list would be uncapped, so the
list stays protected.

## 3. A small account may never start

**Decision:** at most 25% of equity trades per day, and share buys are dropped unless 15 names would
be held. With Rs 25,000, day one allows Rs 6,250 across 15 names, about Rs 416 each. Any share
priced above that rounds to zero, the count falls below 15, and every share buy is dropped. It
repeats every day. This is read from the code, not run.

**Options:** exempt the first build from the turnover limit; start with more capital; lower the 15
names; build the sleeve in slices while counting the planned book.

**Recommendation:** when building from cash after a restart or first start, do not apply the turnover
limit to buys. Keep 15 names. Also warn when any target weight buys less than 1 share.

**Trade-off:** one day of large buying at one price. With Rs 25,000 the market impact is nil. At
Rs 25,000 some expensive shares still cannot be held at all; a minimum of about Rs 1 lakh is a more
realistic start for 15 names (judgement, not tested).

## 4. A holding that cannot be priced, or whose close is unverified

Full research: `A:\Quant Space\owner-lift-2026-12-28\unpriced-research\report.md`.

**Recommendation:** BE/BZ stocks are priced and sold in BE. Unverified close: no new buy, forced
exits still go. Merger or demerger: keep last price. Unknown cause: last price less 35%, zero after
21 sessions, others keep trading unless more than one name or over 20% of the book.

**Trade-off:** selling early gives up recoveries (114 of 119 BE moves returned to normal trading).

## 5. Two ways a split can be missed

**(a)** A split in a single stock with no row in either action file passes silently in the holdout.
**(b)** A missing stretch in the middle of the action files is not noticed.

**Recommendation**
- Before a look is claimed, run an integrity check on holdout prices that returns only pass or refuse
  with symbol and date, never returns: any one-day move that matches a clean split or bonus ratio
  (within 3%) with no action row refuses.
- Each action file records the dates it covers. Any uncovered day refuses.
- Orders: never place or keep an order whose trade date is that symbol's ex-date; decide again the
  next evening. This removes the "up to 10 times the value" buy and the half sale on a 2:1 day, in
  paper and backtest alike.

**Trade-off:** the integrity check reads holdout prices before the look. It leaks that a name moved
sharply on a date. That is far cheaper than spending the only look on wrong data. A ratio test also
raises false alarms on real crashes; each needs a manual, sourced answer.

## 6. Sharpe uses a risk-free rate of zero

**Decision:** Indian cash has earned several percent a year. With zero, any low-volatility asset
looks skilled.

| Option | Honesty | Work |
|---|---|---|
| Keep zero | Flatters every strategy and the benchmark | None |
| Fixed 6% | Better, wrong in low-rate years | Tiny |
| Daily 91-day T-bill series | Correct; standard practice | You download it once from RBI, then yearly |

**Recommendation:** the RBI 91-day T-bill yield, converted to daily. Use excess returns for Sharpe
and deflated Sharpe, for the benchmark too. Keep the zero-rate figure on the tear sheet for
comparison. Leave the 0.6 gate unchanged.

**Trade-off:** the gate gets much harder. The trend filter (4.9% a year) would likely score near zero
or below (not computed). The older RBI years may need a second table.

[RBI auction tables](https://rbi.org.in/ScriptS/PublicationsView.aspx?id=23391)

## 7. Deflated Sharpe variance floor

**Decision:** the score discounts for how many ideas were tried. The paper uses the spread of the
trials' results; ours also sets a minimum spread, so near-identical reruns cannot make the discount
vanish. First run: 0.27 with the floor, about 0.86 without; 0.95 is needed.

**Recommendation:** keep the floor, show both numbers. Later, count clusters of similar trials as one
(the method López de Prado proposes), decided before looking at any result it would change.

**Trade-off:** stricter than the paper; a real but modest edge may be rejected.

[Deflated Sharpe ratio](https://papers.ssrn.com/abstract=2460551)

## 8. Holdout rules

**Decision:** how often the locked 2025+ data may be looked at, and what counts as a pass.

**Key fact:** the holdout is about two years. A yearly Sharpe measured over two years is uncertain by
roughly 0.7 either way. It cannot prove a strategy works; it can only catch one that breaks.

**Recommendation**

| Question | Rule |
|---|---|
| Looks | One per strategy name, as built |
| New version | Only with a written reason before looking; at most two looks per strategy idea, ever; the second needs 12 months of data the first did not see |
| Qualified pass (exit 3) | May not be opened |
| Pass | Max drawdown 35% or less, and Sharpe above zero after cost, tax and the T-bill |
| Minimum length | 24 months |
| When | Only after items 1, 5 and 6, and a gate pass |

**Trade-off:** a weak strategy can pass by luck. The protection is the 6-month paper gate afterwards,
which is real forward evidence.

[Harvey and Liu, backtesting protocol](https://people.duke.edu/~charvey/Research/Published_Papers/P138_A_backtesting_protocol.pdf)

## 9. The trend filter failed

**Fact:** 2006-2024 Sharpe 0.36 (index 0.69), 4.9% a year (13.0%), worst fall 52.4% (limit 35%).

**Recommendation:** read the tear sheet once (your open box), record it as failed, and do not adjust
its settings until it passes. Every retry raises the bar. Keep it, if at all, as a switch that
reduces risk, and only after that use is tested as its own idea. Next: momentum on real data, after
item 1. Check the NIFTYBEES data around the worst fall first, so the failure is not a data fault.

**Trade-off:** you may be left with nothing to paper trade for a while. That is the gate working.

## 10. Other risk-engine rules

| Question | Recommendation | Trade-off |
|---|---|---|
| "Halve exposure" at a 15% fall | 50% of equity in risky assets, and sell down to it at the next open. As far as I found, today it only limits new buys | Sells near a low |
| Which surveillance flags block buys | Keep all now listed (GSM, ASM, ESM, IRP, pledge over 50%, BZ/SZ) | Skips some winners |
| Exits frozen on a reconciliation mismatch or stale data | Keep frozen, alert loudly; broker stop orders stay resting | A real fall waits for you |
| Equity peak after a restart | Reset to equity at restart, written in the post-mortem; keep the lifetime peak for reports. Otherwise it can halt again at once | Total loss can exceed 20% across restarts, so add: a second kill within 12 months needs a strategy review |

## 11. Portfolio choices (P1-07)

| Question | Recommendation | Trade-off |
|---|---|---|
| Defensive mode overrides the 30-day tax hold | Yes | Some gains taxed at 20% |
| Defensive exit under 25% turnover takes four sessions each way | Exempt defensive and forced sells, and the matching safe-ETF buy | One bad price day |
| LIQUIDBEES exemptions | Keep | None material |
| No averaging down stalls a build | Keep the rule for established positions; allow completing the planned weight within 5 sessions of the first buy | Adds to a falling name during entry |
| 20% unpriced-book threshold | Keep | Judgement, not tested |
| Settings hard-coded | Move into `risk_limits.yaml`; add `decision/limits.py` and `stops.py` to the protected list | Changes wait 24 hours |

## 12. Demerger momentum rule (ADR 0022, built)

A listed demerger blanks that share's 12-month features for a year. Data providers usually adjust the
price instead, which needs the value of the new company.

**Recommendation:** accept. **Trade-off:** 83 cases lose a year of signal even when small (9 moved
under 3%); unlisted demergers and rights issues are still missed.

## 13. NSE refusals (ADR 0021 and 0023)

After a refusal, requests stop until you clear it. **Recommendation:** accept both as written,
including the separate records. It respects NSE's answer and costs one command. **Trade-off:** a
passing rate limit leaves data unchecked until you notice the alert.

## 14. News call usage (P0-17)

The nightly job reads filings with up to 80 Claude calls a day, one company each, from your Pro plan.
**Recommendation:** run five sessions and record usage (I did not check the logs). Then cap at 40 and
read held and candidate names first, since news may only cancel or shrink an order. **Trade-off:**
less history for names you do not hold. News cannot be backtested, so little is lost today.

## 15. Small items

| Item | Recommendation |
|---|---|
| ASAHIINDIA / JTEKTINDIA index date (2020-09-14 or 09-25) | Leave the table; mark unverified. Two names, 9 sessions |
| P1-02 chart | Look once at `research/p1-02-index-trend-signals.ipynb`; it shows signals only, no returns |
| 31 January 2018 price for grandfathered tax | Keep the close (your earlier choice); the Act says the day's high, so tax is slightly overstated |
| Trading charge concession 2020-2023; GST and stamp documents | No change; a contract note would settle more |

## Waiting on data from you, not on a decision

| Data | Unblocks |
|---|---|
| T-bill series (item 6) | Honest gate figures |
| Nifty 200 membership history | Momentum against the real index (P0-08) |
| A contract note | Cost model confirmation |
| Official files for six stop-day ETF prints | Backtest accuracy |
| About 39 merger rows; 1,616 unexplained moves; 548 inferred rows | Price quality |
| Holiday lists 2005-2025 | Missing-day check |
| Price bands, board meetings, REG_IND history | Risk flags |

## Suggested order for our discussion

2, 3, 6, 8, then 5 and 10. Items 2 and 3 are the cheapest to decide and block the most. Building any
of 2 to 8 or 10 touches protected files and needs a new owner-mode session.

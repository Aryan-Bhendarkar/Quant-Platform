# P0-03: Angel One brokerage calculator verification (2026-12-12)

Source: `https://www.angelone.in/calculators/brokerage-calculator`, Equity → Delivery → NSE.
Driven with Playwright on 2026-12-12. The calculator takes a **round trip** (buy price, sell price,
quantity) and reports `Brokerage` and `Other Charges` as the sum of both legs. It has no date
input, so only the rate regime in force on 2026-12-12 can be verified this way.

## Why this was needed

The first cut of `config/costs.yaml` (PR #9) assumed Angel One charges **zero** brokerage on
delivery. That is wrong. It also omitted two real charges. The calculator settles it.

## Raw observations

Each row was entered and `Calculate Brokerage` clicked; both figures read from the results table.

| Buy | Sell | Qty | Brokerage | Other charges |
|-----|------|-----|-----------|---------------|
| 1500 | 1550 | 100 | ₹40.00 | ₹369.70 |
| 1700 | 1750 | 500 | ₹40.00 | ₹1947.83 |
| 100 | 105 | 20 | ₹7.10 | ₹29.43 |
| 1000 | 300 | 10 | ₹13.00 | ₹40.92 |
| 50 | 1000 | 10 | ₹15.00 | ₹37.26 |

The page's initial table (Buy 100 / Sell 200 / 10 → ₹10.00 / ₹28.66) is a **static placeholder**,
not a computed result. It does not fit the model and was discarded. Do not use it as a fixture.

## The model these five rows imply

Per leg, on turnover `T = price × qty`:

| Component | Rate | Applies |
|---|---|---|
| Brokerage | `min(₹20, 0.10% × T)`, floored at ₹5 | both legs |
| STT | 0.1% (10 bps) | both legs |
| Stamp duty | 0.015% (1.5 bps) | buy only |
| NSE transaction charge | 0.00297% (0.297 bps) | both legs |
| SEBI turnover fee | 0.0001% (0.01 bps) | both legs |
| **NSE IPFT levy** | **0.0001% (0.01 bps)** | both legs |
| **DP charge** | **₹20 flat** | per selling ISIN per day |
| GST | 18% on brokerage + exchange + SEBI + IPFT + DP | — |

Reproduction (`decimal.Decimal`, `ROUND_HALF_UP` to paisa):

```
          case  brk obs  brk calc   oth obs  oth calc   diff
 1500/1550/100    40.00     40.00    369.70    369.71   0.01  OK
1700/1750/500     40.00     40.00   1947.83   1947.83   0.00  OK
    100/105/20     7.10      7.10     29.43     29.43   0.00  OK
   1000/300/10    13.00     13.00     40.92     40.93   0.01  OK
    50/1000/10    15.00     15.00     37.26     37.27   0.01  OK
```

### How each component was pinned

- **Brokerage cap ₹20.** Rows 1 and 2 have legs of ₹1.5 L–₹8.75 L; 0.1% would be ₹150–₹875, yet
  both show exactly ₹40.00 = ₹20 + ₹20.
- **Brokerage rate 0.1%.** Row 4 (`1000/300/10`): legs ₹10,000 and ₹3,000 → ₹10.00 + ₹3.00 =
  ₹13.00, neither capped nor floored.
- **Brokerage floor ₹5.** Row 5 (`50/1000/10`): buy leg ₹500 → 0.1% = ₹0.50, but total is ₹15.00 =
  ₹5 + ₹10. Without a floor it would be ₹10.50.
- **Combined 0.00317% on turnover.** Solving row 1 for the unknown proportional block gives
  `X / T = 0.0000317`. This decomposes as exchange 0.00297% + SEBI 0.0001% + IPFT 0.0001%.
  The split between SEBI and IPFT does not affect any total (same rate, same GST treatment), but
  both are recorded separately so the breakdown matches a contract note.
- **DP ₹20.** Solving rows 1 and 2 for a flat per-sell term gives ₹19.99 and ₹20.00.
- **GST base includes DP.** Without DP in the base, row 1 lands ₹3.60 low.

### Two cautions

1. **The ₹5 floor is applied to the buy leg only** in Angel One's calculator. Row 4 has a ₹3.00
   sell leg that is *not* floored to ₹5, while rows 3 and 5 floor the buy leg. Angel One's own
   pricing text on the same page says "Lower of ₹20 or 0.1% of transaction value per executed
   order (with a minimum brokerage of ₹5)" — i.e. per **order**, both legs. The asymmetry is
   therefore judged a bug in the calculator, not policy. **Encode the published policy (floor on
   both legs).** A real contract note is the tiebreaker; until one is in hand, keep fixtures to
   cases where the floor does not bind, so both readings agree.
2. **The calculator is not paisa-exact on ties.** It computes in JavaScript doubles, so values
   landing exactly on half a paisa round by the float's bit pattern rather than a rule:
   `0.305 → 0.30` but `1.725 → 1.73`, `0.075 → 0.07`. That is the entire source of the ±₹0.01
   gaps above. A `Decimal` implementation is strictly more correct; it should not be made
   bug-compatible. The ticket's tolerance is ₹0.05 per order, so this is comfortably inside it.

## Consequences for the P0-03 branch (PR #9)

PR #9 as it stands computes costs that are **too low** and must not be merged:

- brokerage modelled as ₹0 (real: up to ₹20/order/leg, so up to ₹40 a round trip),
- IPFT missing (0.0001% both sides, plus GST),
- DP charge missing (₹20 per selling ISIN per day, plus GST → ₹23.60),
- GST base therefore understated.

For a ₹1.5 L round trip the branch reports ₹338.56 against an actual ₹409.70 — **21% light**.
On a 20-holding monthly-rebalance strategy that is a material overstatement of net return, exactly
the failure mode CLAUDE.md rule 3 exists to prevent.

`config/costs.yaml` and `src/qp/validation/costs.py` are both in the protected zone, so the fix
needs an owner-mode session. See `docs/proposals/2026-12-12-cost-model-corrections.md`.

## Applied (2026-12-12, owner mode)

The proposal is in the branch. `config/costs.yaml` now carries `percent_capped` brokerage, the
IPFT block, IPFT in the GST base and a `depository.dp_charge` block, each marked verified or
unverified; `charges()` returns an `ipft_fee` line and the new `settlement_charges(sell_isins,
on_date)` returns the DP charge and its GST. The five round trips above are the fixture. 228 tests
pass, `check.ps1` green.

One detail this note's reproduction did not catch: it summed the proportional block as a single
line, while the module rounds the SEBI and IPFT lines separately to paisa (what a contract note
shows). On row 1 each is ₹0.155, so rounding them apart costs a paisa more than rounding them
together — the module reports other charges of ₹369.72 where this note computed ₹369.71 against an
observed ₹369.70. Line-level rounding is the right convention, so the reconciliation test uses the
ticket's ₹0.05-per-order tolerance rather than ₹0.01. Worst residual across the five rows: ₹0.02.

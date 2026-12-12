# Proposal: correct the P0-03 cost model against Angel One's calculator

- Date: 2026-12-12
- Zone: protected (`config/costs.yaml`, `src/qp/validation/costs.py`)
- Needs: an owner-mode session (`$env:QP_OWNER_MODE=1; claude`)
- Evidence: `docs/research/p0-03-angel-one-calculator-verification-2026-12-12.md`
- Affects: PR #9 (`ticket/P0-03-cost-model`)
- **Status: APPLIED 2026-12-12** in an owner-mode session (`QP_OWNER_MODE=1`). Every change below
  is in the branch; `scripts\windows\check.ps1` green, 228 tests pass (was 203). Two deviations
  from the plan, both noted in place: the round-trip reconciliation tolerance is the ticket's
  ₹0.05, not ₹0.01 (line-level paisa rounding of the SEBI and IPFT lines leaves up to ₹0.02), and
  the fixture keeps all five rows including the two the calculator's floor bug touches, storing
  that gap per row so the test still reconciles. The open item below stands.

## Why

PR #9 models Angel One delivery brokerage as ₹0 and omits the IPFT levy and the DP charge.
Verified against Angel One's own calculator across five round trips, the branch understates a
₹1.5 lakh round trip by ₹71.14 (₹338.56 modelled vs ₹409.70 actual, 21% light). Understated costs
inflate every backtest's net return, which CLAUDE.md rule 3 exists to prevent.

## Changes to `config/costs.yaml`

1. **Replace the brokerage block.** Drop `model: zero` and the `flat_or_percent_min` row. Use one
   block, `effective_from: 2019-10-01`:
   ```yaml
   brokerage:
     - effective_from: 2019-10-01
       model: percent_capped
       percent_of_turnover: 0.10        # 0.10% of turnover
       cap_per_order_inr: 20.00
       min_per_order_inr: 5.00
   ```
   The ₹5 minimum goes on **both** legs, per Angel One's published pricing text. Their calculator
   applies it to the buy leg only; that is treated as a calculator bug (research note, caution 1).

2. **Add `ipft_fee`** alongside `sebi_fee`, same rate, both sides:
   ```yaml
   ipft_fee:
     - effective_from: 2013-04-01
       buy_bps: 0.01                    # Rs 10 per crore, NSE Investor Protection Fund Trust
       sell_bps: 0.01
   ```

3. **Add `ipft_fee` to the GST base:**
   `applies_to: [brokerage, exchange_fee, sebi_fee, ipft_fee]`

4. **Add a `depository` section** (top level, outside `segments`):
   ```yaml
   depository:
     dp_charge:
       - effective_from: 2019-10-01
         per_sell_isin_inr: 20.00
         gst_applies: true
   ```

5. **Mark verification status in comments.** The `2024-10-01` exchange-fee block and the brokerage,
   SEBI, IPFT and DP blocks are calculator-verified as of 2026-12-12. The `2023-07-01` exchange-fee
   block and all pre-2020 rates are from circulars and unverified — say so in the file.

## Changes to `src/qp/validation/costs.py`

1. **`Charges`** gains an `ipft_fee: Decimal` field, between `sebi_fee` and `gst`.

2. **`_brokerage`** replaces the `flat_or_percent_min` / `zero` models with `percent_capped`:
   ```python
   raw = turnover * Decimal(str(block["percent_of_turnover"])) / HUNDRED
   capped = min(Decimal(str(block["cap_per_order_inr"])), raw)
   return max(Decimal(str(block["min_per_order_inr"])), capped)
   ```
   Keep the `CostsError` on an unknown model name.

3. **`charges()`** computes `ipft_fee` via the existing `_side_bps(blocks, "ipft_fee", ...)` and
   includes it in the GST base through the existing `applies_to` lookup (add it to the
   `components` dict). No change to the rounding convention.

4. **New `settlement_charges(sell_isins: int, on_date: date, config=None) -> SettlementCharges`**
   returning `dp_charge`, `gst`, `total`. It must stay separate from `charges()` so two sells of
   the same scrip on one day are not double-charged (ADR 0015 §5 already says this; the ADR text
   stands, only the implementation is new).

5. **Docstring**: note that a full round-trip cost is
   `charges(buy) + charges(sell) + settlement_charges(1)`, and that this is what reconciles against
   Angel One's calculator.

## Changes outside the protected zone (I can do these in the same session)

- `tests/fixtures/angel_one_charges.json`: replace the three invented cases with the five verified
  round trips from the research note, each storing the observed `brokerage` and `other_charges`
  plus the expected per-leg breakdown.
- `tests/test_costs.py`: assert each per-leg line exactly, and assert the round-trip total matches
  the calculator within ₹0.01. Add a test that the ₹20 cap binds, one that the ₹5 floor binds, and
  one that the proportional band applies between them. Add an `ipft_fee` rule test.
- `docs/adr/0015-cost-and-tax-model.md`: correct the brokerage description, add IPFT and DP, record
  the calculator-verification date and the float-tie caveat.
- `docs/HANDOFF.md`: status.

## Alternatives considered

- **Keep ₹0 brokerage and add a margin of safety elsewhere.** Rejected: hides a known, exact cost
  behind a fudge factor and breaks contract-note reconciliation in Phase 3.
- **Make the code bug-compatible with the calculator's buy-only ₹5 floor.** Rejected: it
  contradicts Angel One's published pricing and would undercharge real sell orders below ₹5,000.
- **Fold DP into `charges()`.** Rejected for the reason already in ADR 0015 §5 — it is per ISIN per
  day, so a second sell of the same scrip would be charged twice.

## Open item for the owner

A real Angel One contract note would settle (a) whether the ₹5 minimum truly applies to sell legs
and (b) whether DP is ₹20 flat or ₹20 + CDSL's own component shown separately. Neither blocks this
proposal; both would upgrade the fixtures from "calculator-verified" to "contract-note-verified".

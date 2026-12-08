# ADR 0003: Laptop for everything; a static-IP server only for live orders

- Status: deferred to Phase 3 by ADR 0006 (laptop-only until results justify a server)
- Date: 2026-12-08

## Context
Broker order APIs accept orders only from a whitelisted static IP (Angel One: from 1 April 2026).
The owner lives in a hostel, so the laptop has no static IP. Data, research and paper trading do
not need one.

## Decision
Phases 0–2 run fully on the laptop in WSL2. From Phase 3, a small Mumbai VM with a static IP runs
only the execution gateway (OpenAlgo), a risk re-check and a watchdog. The laptop sends the day's
target orders over Tailscale.

## Consequences
Live trading survives laptop sleep only in the sense that nothing trades; the server alerts. Adds
about ₹500/month in Phase 3. Two places hold risk limits: the server re-check must load the same
`config/risk_limits.yaml`.

## Alternatives considered
- ISP static IP at home: not available in the hostel.
- Running everything on the VM: costs more and loses the GPU.

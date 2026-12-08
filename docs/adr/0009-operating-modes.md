# ADR 0009: Three operating modes, switched automatically, with an Eco switch

- Status: accepted
- Date: 2026-12-08

## Context
The laptop is on roughly 10:30–22:30 with breaks, sometimes asleep, sometimes needed fully for
other work. The core strategies are daily, so they do not need the laptop in market hours. When the
laptop is on during market hours, it can still add value: watching risk, reacting to news against
open orders, and alerting. When the owner needs all resources, the system must step aside at once.
SEBI found 71% of individual intraday cash traders lost money in FY23 (80% among very frequent
traders), so being online must not turn into intraday trading without evidence.

## Decision
A small mode agent (tray icon + `qp mode` CLI + Telegram commands) runs at log-on and picks the mode:

| Mode | When | What runs | Resources |
| --- | --- | --- | --- |
| **Away** | Laptop off/asleep, or outside market hours | Nothing on the laptop. Broker holds next-open orders (AMO) and GTT disaster stops. The evening run happens at the next chance. | 0 |
| **Present** | Laptop on, market open (09:15–15:30 IST), not Eco | Live quotes for held and pending stocks via websocket; risk watch every minute; news watch on held stocks; alerts. It can **reduce or cancel**, never add risk. | ~200–300 MB RAM, < 2% CPU |
| **Eco** | Owner turns it on (tray, `qp mode eco`, Telegram `/eco`) | Present-mode watcher stops; research jobs are suspended; the daily run is deferred until Eco ends or its deadline (08:30 next trading day, then it runs once at low priority). Broker-side protection is unaffected. | ~0 |

**News and pre-open.** The evening run decides with everything known by then: price and volume
features (the "charts"), market regime, and the day's news. A pre-open check at about 08:30 (if
the laptop is on, or woken by a wake timer when plugged in) re-reads overnight news for stocks with
pending orders, and can cancel or shrink an order before the pre-open auction (order entry 09:00
until a random close between 09:08 and 09:10). The rule is asymmetric on purpose: news can veto,
never add a trade, because a fast-news edge belongs to firms reacting in milliseconds.

**Intraday strategies** are allowed only as research. One that passes all gates would run only in
Present mode, with a smaller capital share, because the laptop is not on every market day.

## Consequences
- The daily run must be deferrable with a deadline, and resumable.
- The mode agent must start in under a second and use almost no memory; it does no trading itself.
- Paper trading simulates the pre-open veto and Present-mode exits exactly as live would, only for
  days when the laptop was actually present (logged), so results stay honest.

## Alternatives considered
- Always schedule-only: misses cheap risk protection when the owner is online anyway.
- Full intraday trading when online: evidence says most retail intraday trading loses money.

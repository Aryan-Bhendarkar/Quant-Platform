# Build tickets

Work them in order with `/next-ticket`. Status: `todo` → `in-progress` → `review` → `done`.
Tickets marked **protected** build a protected module: run them only in owner mode
(PowerShell: `$env:QP_OWNER_MODE=1; claude`) and review every line yourself.

| ID | Title | Depends on | Protected | Status |
| --- | --- | --- | --- | --- |
| [P0-01](P0-01-repo-bootstrap-and-toolchain.md) | Repo bootstrap and toolchain | – | – | done |
| [P0-02](P0-02-laptop-environment-native-windows-gpu-scheduler.md) | Laptop environment: native Windows, GPU, scheduler | P0-01 | – | done |
| [P0-09](P0-09-daily-run-command-with-catch-up.md) | Daily run command with catch-up | P0-01 | – | done |
| [P0-03](P0-03-indian-cost-and-tax-model.md) | Indian cost and tax model | P0-01 | yes | done |
| [P0-16](P0-16-backfill-the-cost-table-to-2005.md) | Backfill the dated cost table toward 2005 (blocks P1-03) | P0-03 | yes | done |
| [P0-04](P0-04-daily-price-ingestion-to-parquet.md) | Daily price ingestion to Parquet (history check moved to P0-13) | P0-02, P0-09 | – | done |
| [P0-14](P0-14-nse-mcp-client-and-nightly-cross-check.md) | NSE MCP client and nightly cross-check | P0-01 | – | done |
| [P0-10](P0-10-reference-files-and-drop-folder-importer.md) | Reference files and drop-folder importer | P0-09 | – | review |
| [P0-12](P0-12-import-third-party-bhavcopy-history-data-only.md) | Import third-party bhavcopy history (data only) | P0-04 | – | done |
| [P0-11](P0-11-security-master-permanent-ids-across-renames-and.md) | Security master: permanent IDs across renames and delistings | P0-10 | – | review (partial) |
| [P0-13](P0-13-verification-against-official-files-and-nse-mcp.md) | Verification against official files and NSE MCP | P0-12, P0-14 | – | review (partial) |
| [P0-15](P0-15-liquidity-universe-and-the-survivor-only-stamp.md) | Liquidity universe and the SURVIVOR_ONLY stamp | P0-11, P0-13 | – | review (partial) |
| [P0-05](P0-05-corporate-actions-adjusted-prices-data-quality.md) | Corporate actions, adjusted prices, data quality | P0-04, P0-11 | – | review (partial) |
| [P0-06](P0-06-point-in-time-index-membership.md) | Point-in-time index membership (reduced: cross-check for P0-15) | P0-04 | – | review |
| [P0-07](P0-07-news-and-filings-logger-start-early.md) | News and filings logger (start early) | P0-09 | – | review (ADR 0016 proposed) |
| [P0-17](P0-17-automated-news-and-market-research.md) | Automated news collection and Claude research | P0-09 | – | review |
| [P0-18](P0-18-prove-the-circular-index-windows-were-complete.md) | Prove the circular index windows were complete | P0-16 | – | review |
| [P0-19](P0-19-keep-an-nse-refusal-across-scheduled-runs.md) | Keep an NSE refusal across scheduled runs | P0-17 | – | todo |
| [P0-20](P0-20-reconcile-the-cost-model-by-hand-and-against-a-contract-note.md) | Reconcile the cost model by hand and against a contract note | P0-16 | yes | review |
| [P0-21](P0-21-capital-gains-tax-history-before-2008-and-2018.md) | Capital-gains tax history before 2008 and 2018 | P0-16 | yes | done |
| [P0-22](P0-22-daily-run-fetches-the-official-bhavcopy.md) | The daily run fetches the official bhavcopy itself | P0-04, P0-14 | – | review |
| [P0-23](P0-23-tax-2024-rates-exemption-and-cess-checks.md) | Tax: check the 2024 rates and the exemption, add the 4% cess | P0-21 | yes | review |
| [P0-24](P0-24-nightly-incomplete-check-is-not-a-failure.md) | A late run is not a lag problem | P0-14, P0-22 | – | review |
| [P0-25](P0-25-nse-mcp-stops-on-a-refusal.md) | The NSE MCP client stops on a refusal | P0-14, P0-19 | – | review |
| [P0-08](P0-08-reproduce-the-nifty-200-momentum-30-index.md) | Reproduce the Nifty 200 Momentum 30 index | P0-03, P0-05, P0-06, P0-15 | – | todo |
| [P1-01](P1-01-feature-store-with-as-of-and-leakage-tests.md) | Feature store with as_of and leakage tests | P0-05, P0-06 | – | todo |
| [P1-02](P1-02-strategy-interface-and-index-trend-filter.md) | Strategy interface and index trend filter | P1-01 | – | review |
| [P1-03](P1-03-validation-harness-walk-forward-and-tear-sheet.md) | Validation harness: walk-forward and tear sheet | P0-03, P0-16, P1-02 | yes | review |
| [P1-04](P1-04-trial-ledger-mlflow-deflated-sharpe-cpcv.md) | Trial ledger, MLflow, deflated Sharpe, CPCV | P1-03 | yes | review |
| [P1-05](P1-05-locked-holdout.md) | Locked holdout | P1-04 | yes | review |
| [P1-06](P1-06-nifty-200-momentum-volatility-scaled.md) | Nifty 200 momentum, volatility-scaled | P1-03, P0-08 | – | todo |
| [P1-07](P1-07-portfolio-construction.md) | Portfolio construction | P1-06 | – | todo |
| [P1-11](P1-11-risk-flag-data-surveillance-pledges-price-bands.md) | Risk-flag data: surveillance, pledges, price bands, results blackout | P0-10, P0-11 | – | todo |
| [P1-08](P1-08-risk-engine-and-kill-switch.md) | Risk engine and kill switch | P1-07, P1-11 | yes | review |
| [P1-09](P1-09-oms-and-openalgo-adapter-paper-mode.md) | OMS and OpenAlgo adapter (paper mode) | P1-08 | – | review |
| [P1-10](P1-10-qp-command-line-tool.md) | `qp` command-line tool | P1-03 | – | review |
| [P1-12](P1-12-rules-rewrite-fixes.md) | Build the rules rewrite (fixes 1 to 15) | P1-08, P1-09 | yes | review |
| [P1-13](P1-13-practice-stage.md) | Practice stage | P1-12 | – | in-progress |

## Later phases (expanded into tickets when the phase starts)

### P2: Paper trading and UI (Jun–Nov 2027)

- P2-01 State schema in DuckDB (signals, decisions, orders, fills, audit) + migrations
- P2-02 Paper engine as steps of `qp run daily` (fills at next open + slippage)
- P2-03 FastAPI service, started on demand, reading state.duckdb read-only
- P2-04 Web app: Command Center, Signals & Decisions, Risk Console, Tear Sheet first; then the other 9 screens
- P2-05 Telegram: daily summary and alerts pushed by the run (a /kill listener comes with the server)
- P2-06 Drift monitor: paper vs backtest re-run, implementation shortfall, cost drift, prediction drift. Must also enforce `paper_gate` (`config/validation.yaml`): the 2% tracking test before tax with after-tax beside it (rules rewrite, fix 15), and the override count in which a logged restart and the kill-switch drill are exempt but any other manual halt is not (that exemption list is our reading, not yet confirmed by the owner)
- P2-07 healthchecks.io missed-run alert and weekly backup of data and state to Windows
- P2-08 Weekly research loop running headless (scripts/research/weekly_research.sh)
- P2-09 Mode agent: tray icon + `qp mode` + Telegram /eco /normal; detects Away/Present/Eco (power, session, market hours); starts in < 1 s, ~0 RAM
- P2-10 Present-mode watcher: websocket quotes for held and pending stocks, risk and news watch every minute, alerts; may reduce or cancel, never add; logs Present days for honest paper results
- P2-11 Eco mode: suspend research jobs and the watcher, defer the daily run to its deadline, resume cleanly
- P2-12 Pre-open check at ~08:30 (wake timer only on AC power): overnight news can cancel or shrink pending orders before 08:55, never add; simulated the same way in paper

### P3: Live money (from Dec 2027, after the paper gate)

- P3-00 Static-IP egress: small VPS as a private exit node for broker API traffic only (confirm with Angel One first); fall back to running the evening job on that VPS
- P3-01 Live adapter: next-open orders sent as AMO in the evening; DDPI/POA in place for GTT sells
- P3-02 Daily GTT disaster-stop sync (create, update after corporate actions, verify) with alerts on any mismatch
- P3-03 Final risk re-check immediately before any live order leaves the laptop
- P3-04 Go-live checklist, kill-switch drill, small start (amount open: see docs/research/rules-rewrite-2026-12-29.md)

### P4: ML and news layer (2028)

- P4-01 Triple-barrier labels and XGBoost meta-model with purged CV
- P4-02 Calibration, shadow mode, promotion via Approvals inbox
- P4-03 Evaluate forward-collected news features
- P4-04 Paper write-up and arXiv preprint

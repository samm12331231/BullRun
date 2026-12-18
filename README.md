# Deterministic Pre-Trade Risk-Gate & Audit Layer for Multi-Asset AI Trading

![Next.js 16](https://img.shields.io/badge/Next.js-16-black) ![React 19](https://img.shields.io/badge/React-19-2563eb) ![Paper only](https://img.shields.io/badge/execution-paper_only-047857)

BullRun separates a trade suggestion from permission to place a paper order. Inspect a SPY vertical, compare all 12 checks with their limits, and trace the decision to its SHA-256 record. The dashboard replays historical sessions without a broker account. BTC candles are a separate market context view.

![Desk, audit drawer and backtest](docs/demo.gif)

[Execution desk](docs/terminal.png) · [Decision evidence](docs/audit.png) · [Backtest and proof](docs/proof.png)

## What the simulation found

The strategy underperformed both comparisons. The drawdown difference partly reflects how little capital the spread strategy deployed. This run provides no evidence of a profitable edge.

| May 12, 2021 to Dec 14, 2026 | Trades | Return | Sharpe | Sortino | Max drawdown | Profit factor |
|---|---:|---:|---:|---:|---:|---:|
| SPY spreads | 73 | -0.332% | -0.0804 | -0.1124 | -1.772% | 0.9528 |
| SPY buy and hold | 1 purchase | 72.031% | 0.6559 | 0.9436 | -25.361% | n/a |
| Random entry | 69 | -0.189% | -0.0470 | -0.0646 | -1.854% | 0.9713 |

[Machine-readable results](results/backtest_results.json) · [Console summary](results/backtest-output.txt) · [Test transcript](results/pytest.txt)

Of 73 exits, 44 hit stops, 22 hit targets, four reached the calendar hold limit and three reached the DTE cutoff. The 80 to 89 bucket won 25 of 63 trades. The 90+ bucket won 3 of 10. Scores below 80 cannot open trades. There were 64 bull calls and nine bear puts. Credit spreads are tested separately and did not qualify in this run.

### Reproduce locally

Use Python 3.12 on macOS or Linux and Node 22. Run from this directory.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python backtest.py
pytest -v
cd dashboard
npm ci
npm run lint && npm run build
npm run start -- -H 127.0.0.1 -p 8799
```

Open [the terminal](http://127.0.0.1:8799). With Chrome installed, run the following in another terminal inside dashboard.

```sh
node terminal-check.mjs
node redesign-check.mjs
node replay-check.mjs
```

The static session includes entry and exit events, past SPY and BTC candles, synthetic option quotes, decision inputs, modeled fills and precomputed payoff curves. Step advances one event. The playback kill switch affects only the browser. The optional broker strip uses NEXT_PUBLIC_BULLRUN_API for the public service origin. Broker writes require a protected server-side gateway or an authenticated API client. Never bundle credentials. To host a read-only replay on Vercel, use dashboard as the project root. The bundled files must be available on first load.

### Simulation assumptions

- Daily OHLC files come from Yahoo Finance via yfinance for SPY and BTC-USD. SPY prices are unadjusted. SPY buy and hold excludes dividends. [Cboe VIX history](https://www.cboe.com/tradable_products/vix/vix_historical_data/) supplies an index volatility proxy. The first 90 SPY rows warm up the indicators. No future bars enter the scout signal.
- The scout uses the prior completed session. At the next open the simulator constructs a modeled Friday chain with 7 to 21 calendar days remaining. Both legs use zero-carry European Black-Scholes with the same volatility. VIX opens price entries and intraday ranges, closes price end-of-day marks. The model omits strike skew, term structure, early assignment, dividends, actual contract availability and queue depth.
- The historical engine explicitly permits opening-auction entries. Paper entries retain the 30-minute opening and closing buffers. Both research portfolios start at $100,000, hold at most one spread of up to two contracts, and receive no interest. Random entry draws bullish, bearish or flat with seed 731 and uses the same scoring, sizing and exits. One seed is a limited comparison.
- Each leg crosses $0.02 from mid and pays $0.65 per contract per side. The ledger reserves maximum loss, releases collateral plus realized P&L, and marks open positions daily. Stop precedes target if both are reachable. Daily extrema cannot recover the intraday path. Replay uses stop, target, DTE, long delta and calendar exits. The paper monitor also has trailing and late-stage stops.
- Annualized Sharpe and Sortino use 252 sessions, a zero hurdle and daily marked equity. Sortino uses the root mean square of negative deviations across all days. Profit factor divides gross winning P&L by absolute losing P&L after modeled costs. Drawdown uses the daily running peak.

## Decision boundary

1. Scout rejects missing, incomplete or stale data. Quant filters nonpositive, crossed and old quotes, then pairs same-expiry legs. Paper IV rank and percentile require 20 daily near-ATM observations and retain a rolling 252-observation window. Above rank 50 the selector looks for a credit vertical.
2. The rules check maximum loss, conviction sizing, aggregate exposure, position count, correlation, session, earnings, daily loss, drawdown, liquidity, width and expiry. The Alpaca spot adapter treats the entire BTC or ETH purchase as loss at risk. Width and expiry are zero for spot. Crypto is an adapter-level integration with an injected feed. Only options are staged by the standard scanner.
3. CLI, web and MCP use the same scan path. MCP can stage a proposal but cannot approve it. The CIO explanation tool has no execution authority. Playback uses deterministic thesis text. No generative model decides direction, sizing, approval or exits.
4. A human decision starts a SQLite transaction. The service checks expiry, account, inventory, two new quotes, current risk, buying power and time before claiming approval. Only a confirmed fill opens a position. A dry run does not count as a fill.
5. Options enter and exit through one [Alpaca multi-leg order](https://docs.alpaca.markets/us/docs/options-level-3-trading) per attempt. Timeouts use the same client order ID. Unconfirmed fills require reconciliation. On a mismatch, inspect broker inventory, orders and the local ledger manually before resuming. Never infer a flat position from a missing file. The hash chain detects edits against a trusted head. An attacker able to rewrite the entire history could recompute it.

### Optional API

Run `uvicorn api:app --host 127.0.0.1 --port 8000 --workers 1` from the project root. Use a single writer with persistent storage. Supply broker configuration through server process environment variables. Dry run is the default. All POST endpoints fail closed without BULLRUN_API_TOKEN. Restrict BULLRUN_ORIGINS to the frontend and put account reads behind a private authenticated gateway. CORS alone does not authenticate clients.

GET /api/health, /api/portfolio, /api/risk-limits, /api/proof, /api/replay and /api/backtest expose health and evidence. POST /api/scan stages a candidate. POST /api/consent accepts a trade number and explicit APPROVE or REJECT. POST /api/kill?paused=true suspends entries without disabling protective exits. Unresolved submissions intentionally block further approvals. The session evidence is simulated. No live broker result is claimed.

The historical [submission](docs/SUBMISSION.md) and [demo script](docs/DEMO_SCRIPT.md) describe the hackathon version.

## Signal research

Run `python signal_research.py` to generate `results/signal_research.json`.
The report compares measured win rates with cost-inclusive break-even rates,
uses prior closed outcomes with a ten-calendar-day embargo, and estimates
drawdown dispersion with a seeded moving-block bootstrap. The simple
underlying-price rule comparison is a separate research experiment with different
instruments and exposure from the options replay. Historical trade filtering is
a retrospective diagnostic, not a new executable backtest.

The text-score schema records a pinned model version, prompt hash, exact evidence
quote, publication, observation and scoring timestamps. It flags documents
published before the declared model cutoff. Duplicate detection and age weighting
are proxies for novelty. The evidence check establishes that a quote occurs in
the source; it does not establish semantic correctness. News claims require a
timestamped news dataset and prospective validation. No such dataset or model
scores are included. The report is read-only and has no authority to submit
orders or increase sizing. The existing risk and consent boundaries continue
to govern paper orders. Read the report through GET /api/signal-research.

### Historical news experiment

The News research tab compares three variants over Jan 3, 2022 to Dec 22, 2023.
The source is the public [stock-news-headlines archive](https://github.com/jeffmeredith/stock-news-headlines), containing calendar dates only. Headlines are eligible at least two calendar days after their listed date. A TF-IDF logistic regression is refit monthly on earlier sessions, using a five-session forward open-to-open label and ten-session embargo. The learned score and a fixed word-count rule independently filter the same existing options strategy. All three use the same simulated option marks, risk checks and costs.

Run `python news_research.py data/spy-headlines.csv.gz` with the locally downloaded archive. The archive is not bundled in the public UI. See `results/news_research.json` for scores, returns and parameter details. Balanced accuracy is measured on the scored dates and five-session outcomes may overlap. Results remain retrospective, with a small trade sample and possible archive selection bias. No model or risk limits are promoted to paper execution from this experiment.

# Insider Monitor

Watches SEC EDGAR for **Form 4** insider filings and sends a Telegram alert when
**several different insiders buy the same company's stock on the open market** (a "cluster buy"),
or when one insider makes a very large purchase.

Rebuilt from the idea in `vcsniper7/sec_bot`, with real cluster detection, no repeat alerts,
and tests. Not financial advice; insider buying is a signal, not a guarantee.

## How it works

Every run (about every 10 minutes during filing hours):

1. Read EDGAR's "latest Form 4 filings" feed (up to 3 pages), skipping filings already handled.
2. Download each new filing's raw XML and keep only open-market purchases (code `P`).
3. Look back `WINDOW_DAYS` and flag companies with `MIN_INSIDERS`+ *distinct* insiders and at
   least `MIN_CLUSTER_VALUE` combined. Jointly filed forms count as one insider.
4. Alert once per cluster. If another insider joins later, you get an updated alert.
5. Save state to a `monitor-state` branch (single force-pushed commit) so nothing repeats.

The first run only builds a baseline and sends "monitor started"; alerts begin on run two.

## Setup (about 10 minutes)

1. **Telegram bot:** message `@BotFather` -> `/newbot` -> copy the token. Message your new bot
   `/start`. Get your chat ID from `@userinfobot`.
2. **Create a GitHub repo** and push this folder to it.
3. **Add secrets** (Settings > Secrets and variables > Actions > *Secrets*):
   `SEC_NAME`, `SEC_EMAIL` (SEC requires an identifying User-Agent),
   `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`.
4. **Test:** Actions tab > *Insider monitor* > *Run workflow* with **dry run** ticked, and read the log.
5. Run it once without dry run (baseline), then let the schedule take over.

## Tuning (optional repository *variables*)

| Variable | Default | Meaning |
|---|---|---|
| `WINDOW_DAYS` | 7 | Look-back for a cluster |
| `MIN_INSIDERS` | 2 | Distinct insiders required |
| `MIN_CLUSTER_VALUE` | 25000 | Combined purchase value in USD |
| `MIN_PRICE` | 1.0 | Ignore stocks priced below this |
| `LARGE_BUY_USD` | 250000 | Alert on any single purchase this large |

## Schedule and cost

GitHub's minimum schedule interval is 5 minutes and runs can be delayed by minutes under load.
Public repos get unlimited Actions minutes; private repos on the free plan get a monthly
allowance, so use the 15-minute minutes noted in `monitor.yml` for a private repo.
GitHub also disables scheduled workflows after 60 days with no repo activity; re-enable in the
Actions tab (or push any commit).

## Run locally

```
pip install -r requirements-dev.txt
cp .env.example .env      # fill in, never commit
python -m pytest          # tests use synthetic filings, no network
python -m insider_monitor --dry-run
```

## Known limits

* Written and unit-tested against synthetic Form 4 files; **not yet run against live EDGAR**.
  Do a dry run first and check the log.
* Form 4s are filed up to two business days after the trade, so the edge is processing speed.
* Only common-stock open-market purchases are counted (no options, grants or sales).

## Stock analysis (optional follow-up to each alert)

After an insider alert is sent, the bot can send a second message: `📊 INSIDER ANALYSIS · TICKER`.
It uses **free data only**: SEC EDGAR (filings, financials, Form 4 history) and free price feeds
(Stooq, with Yahoo as a fallback). It ships **switched off**.

What the report contains
0. **Checklist** (at the top): one line, `CLEAN`, `MIXED` or `RED FLAGS`, plus six checks marked
   ✅ / ⚠️ / ⛔: insider buy strength, company risk, today's price vs what the insiders paid, trend
   (vs the 50-day average), liquidity (dollars traded a day) and volatility (does a normal stop fit
   `MAX_LOSS_PCT`). `RED FLAGS` = a red-flag filing, a fund/trust, no price, or a price more than 50%
   from the insiders' (likely a split or bad data). `CLEAN` = buy Moderate/High, risk Low/Moderate, and
   at most one other warning. `MIXED` = everything else. An extra ℹ️ **Sector** line compares the
   stock's 1-month move with its sector ETF (KRE for regional banks, XBI biotech, SMH semiconductors,
   otherwise the matching sector SPDR fund), so you can see whether a drop is company-specific or
   sector-wide; it is shown and logged but not counted in the checklist yet. This is a summary, **not a buy signal**: on
   477 past alerts (Nov-Dec 2026) the labels did not separate better from worse 1-7 day trades.
1. **The buy**: who bought, role, dollars, price, share of their holdings, first buy in 12 months or not,
   open-market buys vs company grants, the company's insider buying/selling over 12 months, and a
   transparent 0-100 signal-strength score.
2. **Company**: revenue, profit, cash flow, cash vs debt, share count vs a year ago (catches mergers
   and offerings), recent 8-K events (deals,
   acquisitions, officer changes, delisting or "don't rely on prior financials" notices).
3. **Stock**: price, market cap, 52-week range, returns vs the market and vs its sector ETF (1m, 3m, 1y),
   trend, volume, valuation ratios. P/E uses the last 12 months' profit; when the share count changed a
   lot this year (a merger or offering), a latest-quarter x4 P/E is shown too.
4. **Risk**: a named list of flags (thin trading, leverage, cash burn, dilution, red-flag filings...)
   and a score. Funds and ETF trusts are detected and skipped.
5. **Levels**: a stop-loss and take-profit ladder computed from volatility (ATR) and recent support,
   plus a risk-budget multiplier. These are mechanical risk-management levels, **not forecasts or advice**.

Turn it on: repository variable `ANALYSIS_ENABLED` = `true`.
Optional variables: `ANALYSIS_MAX_PER_RUN` (default 3), `ACCOUNT_SIZE` (enables share counts),
`RISK_PER_TRADE_PCT` (default 1), `MAX_LOSS_PCT` (default 15), `ATR_STOP_MULT` (default 2.5).

Try it on any ticker first: Actions > **Analyze a stock** > Run workflow (leave Dry run ticked to
read the report in the log).

If a data source fails, the report says so ("Data gaps") and carries on; the analysis can never
delay or block the alerts themselves.

### Analysis log (for measuring the scores)

Every analysis is also saved, one line per alert, to `analysis_log.jsonl` on the `monitor-state`
branch: the alert time, ticker, buyers, checklist result and each check, signal score and reasons, risk
score and flags, the price used, stop and targets. Failed analyses are logged too, so the sample stays complete. Download it from
`https://github.com/<you>/insider-monitor/raw/monitor-state/analysis_log.jsonl`.

At most `ANALYSIS_MAX_PER_RUN` alerts are analysed per run (and only within the run's time budget);
the rest wait in `analysis_queue.json` and are analysed in the next runs, keeping their original
alert time. A waiting alert not analysed within 2 days is logged as `expired`. Dry runs write nothing.

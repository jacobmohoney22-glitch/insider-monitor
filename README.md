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
   least `MIN_CLUSTER_VALUE` combined. Jointly filed forms count as one insider. `MIN_PRICE` (default
   $1) is judged per company: a stock trading around $1 counts all its buys, including rows at $0.99.
4. Alert once per cluster. If another insider joins later, you get an updated alert. A cluster that
   only *shrinks* (an old buy ages out of the window) is not news and is not re-sent.
   Large buys add up each insider's rows in the window (a $300K buy split into two $150K rows is one
   large buy); a later alert for the same person needs another `LARGE_BUY_USD` of new buying.
   Alerts list every row and a combined line per insider.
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

With the analysis on, each company gets **one message**: the analysis replaces the plain alert and
lists the buys itself. It is analysed before sending (about 20-50 seconds), up to `ANALYSIS_MAX_PER_RUN`
companies per run; any company that can't be analysed in time gets its plain alert immediately and a
`📊 Analysis (alert sent earlier)` follow-up in a later run, so an alert is never held back.
It uses **free data only**: SEC EDGAR (filings, financials, Form 4 history) and free price feeds
(Stooq, with Yahoo as a fallback). It ships **switched off**.

**`DETAIL=compact` (default)** sends about 25-35 short lines for reading on a phone: a two-line header
(checklist result, buy score, risk score; ⛔ red-flag filings), then bold sections **THE BUY** (each insider
on two lines: name and role, then amount @ price, % added to holdings, 1st/Nth buy in 12 months, news
it followed; • new in this alert, ◦ earlier in the window; a news note shared by everyone is shown once),
**STOCK** (price vs today's buy, vs the 30-day average and vs the most senior buyer; 1m/3m/1y vs the
industry group and sector fund; yield stocks show yield, the payout trend, coverage and returns with
payouts), **COMPANY** (last 12 months), **RISKS** (one ⚠️ per line, no points) and **LEVELS**, then the
SEC-to-send time and Form 4 links. No disclaimers, score breakdowns or data-source notes (those go to the
analysis log). **`DETAIL=full`** sends the long report below (debugging).

Yield stocks (REITs, partnerships, BDCs, 5%+ yields): payout coverage = (operating cash flow - capex) /
distributions paid, over 12 months and the latest quarter; under 1.0x is a risk and a checklist warning.
Revenue with large hedge gains/losses inside it is shown excluding hedges, and a net loss that is mostly
unrealized hedge losses is labelled so. Insiders with 10+ buys in 12 months inside a +/-10% price band are
labelled "accumulation program" and the score is capped at Moderate. Related-party deals naming a buyer
or their family (recent 10-Q/10-K, press releases and the past year's deal 8-Ks) are flagged. The cash
runway counts undrawn credit lines when reported and is skipped above a $2B market cap.

What the report contains
0. **Checklist** (at the top): one line, `CLEAN`, `MIXED` or `RED FLAGS`, plus eight checks marked
   ✅ / ⚠️ / ⛔: insider buy strength, company risk, today's price vs what the insiders paid, trend
   (vs the 50-day average), liquidity (dollars traded a day), volatility (does a normal stop fit
   `MAX_LOSS_PCT`), **timing** (company 8-K news in the 10 days before the buy and the stock's move over
   the 5 trading days before it; earnings alone with a small move is a normal trading window) and
   **company changes** (acquisitions or new debt since the last balance sheet, a dividend cut in the
   past year, guidance withdrawn or lowered in a press release, a shelf filing plus new debt). `RED FLAGS` = a red-flag filing, a fund/trust, no price, or a price more than 50%
   from the insiders' (likely a split or bad data). `CLEAN` = buy Moderate/High, risk Low/Moderate, and
   at most one other warning. `MIXED` = everything else. An extra ℹ️ **Sector** line compares the
   stock's 1-month move with its closest benchmark: an industry ETF (KRE regional banks, XBI biotech,
   SMH chips, IGV software, XOP/OIH oil, KIE insurers, ...) or, for REITs, an equal-weighted group of
   peers of the same kind (healthcare, industrial, office, apartments, retail, net lease, storage, hotels,
   data centers; read from the latest 10-Q/10-K). The broad sector SPDR fund is shown as a second line in
   the Stock section. It is shown and logged but not counted in the checklist yet. This is a summary, **not a buy signal**: on
   477 past alerts (Nov-Dec 2026) the labels did not separate better from worse 1-7 day trades.
1. **The buy**: built from **every open-market buy at the company in the last `ANALYSIS_WINDOW_DAYS`
   (default 30)**, read from the company's Form 4 history, not only the filings that triggered the alert.
   Buyers are split into "New in this alert" and "Earlier in the last 30 days" (already reported, or
   outside the alert rules), each insider shows a running total across filings, and a Trend line counts
   the buys ("9 buys by 5 insiders in 27 days", "buying is speeding up", "started after a 12% drop").
   The score uses the whole window (number of buyers, total dollars, most senior role). The alert itself
   still only goes out for new buys. Who bought, role, dollars, price, share of their holdings, first buy in 12 months or not,
   open-market buys vs company grants, the company's insider buying/selling over 12 months, and a
   transparent 0-100 signal-strength score. Roles are weighted separately (CEO, CFO, chairman +20;
   COO/CIO/president +15; other officers and directors +10). Form 4s often call a chairman just
   "Director", so recent press releases (8-K exhibit 99) are read for "Chairman", and for board seats
   that came with an investment deal (shown as a note: that buyer may represent a major investor).
   **Routine buyers** (3+ earlier buys in 12 months, each adding under 1% to holdings) lose 10 points.
   The "several insiders" bonus only counts buyers who put in $25K+, added 10%+ to their holdings or
   took a new stake; buying by directors / outside holders only (no officers or chair) loses 5 points.
   Chairs are found from the Form 4 title/"other" text, recent press releases (nicknames like "Bill"
   included) and the latest proxy statement; committee chairs and other people's titles in tables are
   ignored. Holdings % counts every ownership line (direct, trusts, LLCs) from all of the person's filings.
   Timing is checked for every insider in the window: news (deals, a CEO/CFO exit) in the 10 days before
   their own first buy, and a 5-day run-up of 8%+.
   A 📰 line shows company news in the 10 days before the buy.
2. **Company**: revenue, profit, cash flow, cash vs debt, share count vs a year ago (catches mergers
   and offerings), profit over the last 12 months, recent 8-K events (deals, acquisitions, delisting or
   "don't rely on prior financials" notices). Officer-change 8-Ks (item 5.02) are read: only a CEO or
   CFO leaving is a red flag; appointments, role changes, retirements and board changes are labelled as
   such, and contract wording ("good reason" definitions) is ignored. An orderly exit ("left for another
   role", outlook reaffirmed) is a +4 flag; a removal or an unexplained resignation is a red flag. An
   auditor dismissal is a red flag when a late filing, restatement or going-concern doubt came in the year
   before it. Listing check: price under $1, Nasdaq equity under $2.5M, or a deficiency notice (8-K 3.01). When an acquisition or new debt
   was filed after the latest balance sheet, those figures are marked **STALE**. Dividend cuts and
   withdrawn guidance are shown.
3. **Stock**: price, market cap, 52-week range, returns vs the market and vs its sector ETF (1m, 3m, 1y),
   trend, volume, valuation ratios. P/E uses the last 12 months' profit; when the share count changed a
   lot this year (a merger or offering), the latest-quarter x4 P/E is shown first. **REITs** show
   P/FFO instead of P/E (FFO estimated from SEC data: profit + depreciation/amortization - property-sale
   gains + impairments), with a warning when profit is mostly property-sale gains.
4. **Risk**: a named list of flags (thin trading, leverage, cash burn, dilution, red-flag filings...)
   and a score. Funds and ETF trusts are detected and skipped.
5. **Levels**: a stop-loss and take-profit ladder computed from volatility (ATR) and recent support,
   plus a risk-budget multiplier. These are mechanical risk-management levels, **not forecasts or advice**.

Turn it on: repository variable `ANALYSIS_ENABLED` = `true`.
Optional variables: `DETAIL` (compact or full), `ANALYSIS_WINDOW_DAYS` (default 30), `ANALYSIS_MAX_PER_RUN` (default 3), `ACCOUNT_SIZE` (enables share counts),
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

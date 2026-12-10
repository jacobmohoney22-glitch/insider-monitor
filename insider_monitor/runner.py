from __future__ import annotations

from datetime import datetime, timedelta, timezone

import requests

from .clusters import cluster_insiders, find_clusters, find_large_groups
from .config import Config
from .form4 import parse_form4
from .issuers import check_issuer, filed_times, timing_line
from .notify import SEPARATOR, filing_links, format_cluster, format_large_group
from .state import State
from . import analysis_hook

PAGE_SIZE = 100


def run_once(cfg: Config, client, notifier, now: datetime | None = None,
             persist: bool = True, analyzer=None) -> dict:
    fixed_clock = now is not None                     # tests pass a fixed time; live runs use the real clock
    now = now or datetime.now(timezone.utc)
    clock = (lambda: now) if fixed_clock else (lambda: datetime.now(timezone.utc))
    state = State.load(cfg.state_path)
    first_run = state.is_new
    summary = {"first_run": first_run, "new_filings": 0, "new_purchases": 0,
               "cluster_alerts": 0, "large_alerts": 0, "fetch_errors": 0, "feed_error": None,
               "analyses_sent": 0, "fund_skipped": 0}

    # 1. collect filings we haven't processed (feed is newest-first)
    fresh, queued, pages_ok = [], set(), 0
    for page in range(cfg.max_pages):
        try:
            entries = client.feed_page(start=page * PAGE_SIZE, count=PAGE_SIZE)
        except requests.RequestException as e:
            summary["feed_error"] = type(e).__name__      # SEC slow/unreachable: not our bug
            break
        pages_ok += 1
        new = [e for e in entries if e.accession not in state.seen and e.accession not in queued]
        if not new:
            break          # reached filings we've already handled
        for e in new:
            queued.add(e.accession)
        fresh.extend(new)

    if pages_ok == 0:
        # Nothing was reachable this run. Skip it quietly (no red X); the next run re-reads the
        # same newest-300 window, so nothing is lost. Warn ONCE if it keeps happening.
        state.feed_failures += 1
        if state.feed_failures >= cfg.feed_alert_after and not state.feed_alerted:
            if notifier.send(f"\u26a0\ufe0f INSIDER MONITOR \u00b7 The SEC filing feed has been unreachable "
                             f"for {state.feed_failures} runs in a row. Alerts are delayed, not lost: "
                             f"it catches up automatically when the SEC responds."):
                state.feed_alerted = True
        summary["feed_failures"] = state.feed_failures
        if persist:
            state.save(cfg.state_path)
        return summary

    if state.feed_failures:                                # the feed is back
        if state.feed_alerted:
            notifier.send(f"\u2705 INSIDER MONITOR \u00b7 The SEC feed is back after "
                          f"{state.feed_failures} missed runs. Catching up now.")
        state.feed_failures, state.feed_alerted = 0, False
    fresh = fresh[:cfg.max_filings_per_run]

    # 2. parse each new filing
    for entry in fresh:
        try:
            xml = client.form4_xml(entry.index_url)
        except requests.RequestException:
            summary["fetch_errors"] += 1
            continue            # not marked seen -> retried next run
        if xml is not None:
            try:
                summary["new_purchases"] += state.add_purchases(
                    parse_form4(xml, entry.accession, entry.index_url, entry.updated))
            except Exception as e:      # malformed filing: log, don't loop on it forever
                print(f"could not parse {entry.accession}: {type(e).__name__}: {e}")
        state.mark_seen(entry.accession, now)
        summary["new_filings"] += 1

    # 3. alerts
    purchases = state.all_purchases()
    today = now.date()
    pending = []                                 # (keys to mark, text, counter, kind, object)
    # The first run on the v2 rules (added-up large buys, price floor judged per company) must not
    # alert on older rows those rules newly count: remember them quietly, once.
    upgrading = "v2_alerting" not in state.upgrades
    state.upgrades.setdefault("v2_alerting", now.isoformat())
    for c in find_clusters(purchases, cfg, today):
        key = f"cluster:{c.key}"
        if key in state.alerted:
            continue
        # The key changes whenever the set of insiders changes, including when an old buy ages out of
        # the window. Only a NEW insider joining is news: a smaller re-run of an alerted cluster is not.
        before = set().union(*(s for s in (cluster_insiders(k, c.issuer_cik) for k in state.alerted) if s))
        just_filed = any(now - ft <= timedelta(minutes=30) for ft in filed_times(c.purchases))
        if (upgrading and not first_run and not just_filed) or (before and not ({p.insider_key for p in c.purchases} - before)):
            state.mark_alerted(key, now)
            continue
        pending.append(([key], format_cluster(c), "cluster_alerts", "cluster", c))
    for g in find_large_groups(purchases, cfg, today):
        # each purchase row is remembered as single:<uid>; alert when the rows not alerted before
        # add up to a large buy on their own (or nothing was alerted yet and the total is large)
        fresh = [p for p in g.purchases if f"single:{p.uid}" not in state.alerted]
        if not fresh:
            continue
        # a stale filing (older than 2 days, e.g. history loaded before the upgrade) never triggers it
        times = filed_times(fresh)
        if (upgrading and not any(now - ft <= timedelta(minutes=30) for ft in times)) \
                or not any(now - ft <= timedelta(days=2) for ft in times):
            for p in fresh:
                state.mark_alerted(f"single:{p.uid}", now)
            continue
        if len(fresh) < len(g.purchases) and sum(p.value for p in fresh) < cfg.large_buy_usd:
            continue
        pending.append(([f"single:{p.uid}" for p in g.purchases], format_large_group(g),
                        "large_alerts", "large", g))

    ready = []                                   # alerts that will be sent this run
    for keys, text, counter, kind, obj in pending:
        if first_run:
            for key in keys:
                state.mark_alerted(key, now)   # baseline: don't blast old history
            continue
        fund, why = check_issuer(state, client, obj.issuer_cik, now)
        if fund:                               # ETF / fund / commodity trust: not an operating-company signal
            print(f"skipped fund alert {obj.ticker} ({obj.issuer_name}): {why}")
            for key in keys:
                state.mark_alerted(key, now)
            summary["fund_skipped"] += 1
            continue
        ready.append((keys, text, counter, kind, obj))

    # With the analysis on, each company gets ONE message: the analysis (which lists the buys) replaces
    # the plain alert. A company that can't be analysed in time still gets its plain alert right away
    # (and a follow-up analysis later), so an alert is never held back by the analysis.
    analysed: dict = {}                          # ticker -> (signal, text, record)
    if cfg.analysis_enabled and not first_run and analyzer is None:
        try:
            analyzer = analysis_hook.make_analyzer()     # one time budget shared by both analysis steps
        except Exception as e:
            print(f"analysis unavailable: {type(e).__name__}: {e}")
    if ready and cfg.analysis_enabled and analyzer is not None:
        try:
            analysed = analysis_hook.analyse_now(cfg, [(kind, obj) for _, _, _, kind, obj in ready], now, analyzer)
        except Exception as e:
            print(f"combined analysis failed, sending plain alerts: {type(e).__name__}: {e}")
            analysed = {}
    delivered, combined_log = [], []             # alerts actually sent; analyses sent inside them
    groups: dict[str, list] = {}
    for item in ready:
        groups.setdefault(item[4].ticker.upper(), []).append(item)
    for ticker, items in groups.items():
        purchases = [p for _, _, _, _, obj in items for p in obj.purchases]
        got = analysed.get(ticker)
        line, secs = timing_line(purchases, clock(), short=bool(got))
        if line:
            print(f"latency {ticker}: {secs:.0f}s from SEC acceptance to send")
        if got:
            text = got[1] + ("\n" + line if line else "") + filing_links(purchases)
        else:
            text = SEPARATOR.join(t for _, t, _, _, _ in items) + ("\n" + line if line else "")
        ok = notifier.send(text)
        if got:
            combined_log.append((got[0], got[2], ok))
        if ok:
            for keys, _, counter, kind, obj in items:
                for key in keys:
                    state.mark_alerted(key, now)   # only after a successful send
                summary[counter] += 1
                if not got:
                    delivered.append((kind, obj))   # still needs its analysis (sent as a follow-up)

    if first_run:
        state.started = now.isoformat()
        notifier.send(f"Insider monitor started. Baseline loaded from {summary['new_filings']} "
                      f"recent Form 4 filings; alerts begin with the next run.")

    # 4. save
    state.prune(now, cfg.window_days)
    if persist:
        state.save(cfg.state_path)

    # 5. optional follow-up analysis. Runs AFTER the alerts are sent and the state is saved, and
    # can never affect them: any failure here is logged and ignored. Live runs also work through
    # alerts left waiting by earlier runs, so it runs even when nothing new was delivered.
    if cfg.analysis_enabled and not first_run:
        try:
            summary["analyses_sent"] = len(combined_log) + analysis_hook.run_analysis(
                cfg, notifier, delivered, now, analyzer, persist=persist, done_now=combined_log)
        except Exception as e:
            print(f"analysis step failed: {type(e).__name__}: {e}")
    return summary

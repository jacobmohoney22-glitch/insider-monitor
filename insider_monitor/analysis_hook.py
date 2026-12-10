from __future__ import annotations

import json
import os
from dataclasses import asdict
from datetime import datetime, timedelta, timezone

QUEUE_MAX_AGE = timedelta(days=2)     # alerts not analysed within 2 days are logged as expired
LOG_TEXT_MAX = 160                    # keep each logged reason / flag short


def market_date(now: datetime):
    """Today's date in New York (an 8 PM ET run is still 'today' for prices, though UTC says tomorrow)."""
    try:
        from zoneinfo import ZoneInfo
        return now.astimezone(ZoneInfo("America/New_York")).date()
    except Exception:
        return now.date()


def signals_from_alerts(delivered):
    """Turn delivered alerts into one analysis Signal per company (cluster beats a lone large buy)."""
    from stock_analysis.models import Buyer, Signal
    best: dict[str, Signal] = {}
    for kind, obj in delivered:
        purchases = list(obj.purchases) if hasattr(obj, "purchases") else [obj]
        if not purchases:
            continue
        p0 = purchases[0]
        if p0.ticker.upper() in ("", "N/A", "NONE"):
            continue
        by_person: dict[str, list] = {}
        for p in purchases:
            by_person.setdefault(p.insider_key, []).append(p)
        buyers = []
        for key, ps in by_person.items():
            shares = sum(x.shares for x in ps)
            usd = sum(x.value for x in ps)
            buyers.append(Buyer(name=ps[0].insider, cik=key, role=ps[0].role, shares=shares,
                                price=(usd / shares if shares and usd else None), usd=usd,
                                date=max(x.tx_date for x in ps),
                                rows=tuple((x.tx_date, x.shares, x.price, getattr(x, "post_shares", None),
                                            getattr(x, "own_line", "")) for x in ps)))
        sig = Signal(ticker=p0.ticker.upper(), issuer_name=p0.issuer_name, cik=p0.issuer_cik,
                     kind=kind, buyers=buyers)
        cur = best.get(sig.ticker)
        if cur is None or (sig.kind == "cluster", sig.total_usd) > (cur.kind == "cluster", cur.total_usd):
            best[sig.ticker] = sig
    return sorted(best.values(), key=lambda s: s.total_usd, reverse=True)


def _short(items, n=8):
    return [str(x)[:LOG_TEXT_MAX] for x in list(items or [])[:n]]


def report_record(rep) -> dict:
    """The parts of an analysis worth keeping for later scoring against what the stock did."""
    from stock_analysis.verdict import decide
    conv, risk, lv, st = rep.conviction, rep.risk, rep.levels, rep.stats
    return {
        **decide(rep).record(),
        "issuer_type": rep.issuer_type, "financial": rep.financial, "market_cap": rep.market_cap,
        "conviction_score": conv[0] if conv else None, "conviction_band": conv[1] if conv else None,
        "conviction_reasons": _short(conv[2] if conv else [], 12),
        "risk_score": risk.score if risk else None, "risk_band": risk.band if risk else None,
        "risk_flags": _short([f[1] for f in risk.flags] if risk else []),
        "risk_overrides": _short(risk.overrides if risk else []),
        "price": st.price if st else None, "price_date": getattr(st, "price_date", None) if st else None,
        "price_provider": rep.price_provider, "price_notes": _short(rep.price_notes, 3),
        "stop": lv.stop if lv else None, "stop_pct": lv.stop_pct if lv else None,
        "targets": [list(t) for t in lv.targets] if lv else [],
        "size_mult": lv.size_mult if lv else None, "too_volatile": lv.too_volatile if lv else None,
        "time_exit": lv.time_exit if lv else "",
        "sector_etf": rep.sector[0] if getattr(rep, "sector", None) else None,
        "sector_ret_1m": rep.sector[2].ret_1m if getattr(rep, "sector", None) else None,
        "stock_ret_1m": st.ret_1m if st else None,
        "pe_ttm": (rep.valuation or {}).get("P/E"),
        "p_ffo": (rep.valuation or {}).get("P/FFO"),
        "window_days": rep.window.days if getattr(rep, "window", None) else None,
        "window_buyers": len(rep.window.signal.buyers) if getattr(rep, "window", None) else None,
        "window_usd": rep.window.signal.total_usd if getattr(rep, "window", None) else None,
        "alert_buyers": len(rep.window.alert.buyers) if getattr(rep, "window", None) else None,
        "alert_usd": rep.window.alert.total_usd if getattr(rep, "window", None) else None,
        "sector_broad_etf": rep.sector_broad[0] if getattr(rep, "sector_broad", None) else None,
        "news_before_buy": [w for _, w in rep.news.events] if getattr(rep, "news", None) else [],
        "ret_week_before_buy": rep.news.prior_ret if getattr(rep, "news", None) else None,
        "changes_since_bs": [w for _, w in getattr(rep, "changes", [])],
        "dividend_cut": bool(rep.fundamentals and rep.fundamentals.dividend_cut),
        "guidance_cut": bool(getattr(rep, "guidance", None)),
        "chair_buyers": [n for n, i in (getattr(rep, "roles", {}) or {}).items() if i.chair],
        "investor_buyers": [n for n, i in (getattr(rep, "roles", {}) or {}).items() if i.investor],
        "share_growth": rep.fundamentals.share_growth if rep.fundamentals else None,
        "gaps": _short(rep.gaps), "missing": _short(rep.missing),
    }


def make_analyzer():
    """Real analyzer: free SEC + price data. Imported lazily so a problem here can't stop the monitor.
    Returns (telegram text, record to log); `analyzer.out_of_time()` says when the run's budget is spent."""
    from stock_analysis.config import AnalysisConfig
    from stock_analysis.http import Deadline, Http
    from stock_analysis.report import analyze, render
    from stock_analysis.sources import Sources
    acfg = AnalysisConfig.from_env()
    deadline = Deadline(acfg.deadline_s)
    src = Sources(Http(acfg.user_agent, deadline))                       # one time budget for the run

    def analyzer(signal, today):
        rep = analyze(src, signal, acfg, today)
        return render(rep, acfg.detail), report_record(rep)
    analyzer.out_of_time = deadline.expired
    return analyzer


# ---------- queue and log files (next to state.json, saved to the monitor-state branch) ----------
def _paths(cfg):
    d = os.path.dirname(cfg.state_path) or "."
    return os.path.join(d, "analysis_queue.json"), os.path.join(d, "analysis_log.jsonl")


def _signal_to_dict(sig) -> dict:
    return {"ticker": sig.ticker, "issuer_name": sig.issuer_name, "cik": sig.cik, "kind": sig.kind,
            "buyers": [asdict(b) for b in sig.buyers]}


def _signal_from_dict(d):
    from stock_analysis.models import Buyer, Signal
    return Signal(ticker=d["ticker"], issuer_name=d.get("issuer_name", ""), cik=d.get("cik", ""),
                  kind=d.get("kind", "manual"),
                  buyers=[Buyer(**{**b, "rows": tuple(tuple(r) for r in b.get("rows", ()))}) for b in d.get("buyers", [])])


def _load_queue(path) -> list[dict]:
    try:
        with open(path, encoding="utf-8") as fh:
            q = json.load(fh)
        return q if isinstance(q, list) else []
    except (OSError, ValueError):
        return []


def _log_entry(sig, alert_at: str, now: datetime, status: str, sent: bool = False, record=None, error=""):
    return {"logged_at": now.astimezone(timezone.utc).isoformat(timespec="seconds"), "alert_at": alert_at,
            "status": status, "ticker": sig.ticker, "issuer": sig.issuer_name, "cik": sig.cik, "kind": sig.kind,
            "total_usd": round(sig.total_usd, 2), "buyers": len(sig.buyers),
            "roles": sorted({b.role for b in sig.buyers if b.role})[:6],
            "first_trade": sig.first_date, "last_trade": sig.last_date, "telegram_sent": sent,
            **({"analysis": record} if record else {}), **({"error": error[:300]} if error else {})}


def analyse_now(cfg, items, now: datetime, analyzer=None) -> dict:
    """Analyse this run's alerts before they are sent, so each company gets one combined message.
    Returns {ticker: (signal, text, record)} for the companies done (biggest first, at most
    analysis_max_per_run, within the time budget). Failures are simply left out: they get a plain alert."""
    analyzer = analyzer or make_analyzer()
    out_of_time = getattr(analyzer, "out_of_time", lambda: False)
    out = {}
    for sig in signals_from_alerts(items)[:cfg.analysis_max_per_run]:
        if out_of_time():
            break
        try:
            res = analyzer(sig, market_date(now))
        except Exception as ex:
            print(f"analysis failed for {sig.ticker}: {type(ex).__name__}: {ex}")
            continue
        text, record = res if isinstance(res, tuple) else (res, None)
        if text:
            out[sig.ticker] = (sig, text, record)
    return out


def run_analysis(cfg, notifier, delivered, now: datetime, analyzer=None, persist: bool = False,
                 done_now=()) -> int:
    """Analyse this run's alerts (at most `analysis_max_per_run`, biggest first).

    With persist=True (live runs), alerts beyond the cap or the time budget wait in a queue and are
    analysed in later runs, and every result is appended to analysis_log.jsonl so the scores can be
    compared with what each stock did afterwards. A queued alert still waiting after 2 days is logged
    as expired. With persist=False (dry runs, direct calls), nothing is written."""
    stamp = now.astimezone(timezone.utc).isoformat(timespec="seconds")
    qpath, lpath = _paths(cfg)
    queue = _load_queue(qpath) if persist else []
    # analyses already sent inside this run's alerts (one combined message per company)
    log: list[dict] = [_log_entry(sig, stamp, now, "analysed", sent=ok, record=record) for sig, record, ok in done_now]
    done_tickers = {sig.ticker for sig, _, _ in done_now}
    # oldest waiting alerts first, then this run's (biggest first); one entry per ticker
    fresh = [{"alert_at": stamp, "signal": _signal_to_dict(s)} for s in signals_from_alerts(delivered)]
    tickers_now = {e["signal"]["ticker"] for e in fresh} | done_tickers
    waiting = []
    for e in queue:
        if e["signal"]["ticker"] in tickers_now:
            continue                                    # a newer alert on the same company replaces it
        try:
            age = now - datetime.fromisoformat(e["alert_at"])
        except (KeyError, TypeError, ValueError):
            continue
        if age > QUEUE_MAX_AGE:
            log.append(_log_entry(_signal_from_dict(e["signal"]), e["alert_at"], now, "expired"))
            continue
        waiting.append(e)
    todo = waiting + fresh
    if not todo:
        if persist:
            _save(qpath, lpath, [], log)
        return 0
    analyzer = analyzer or make_analyzer()
    out_of_time = getattr(analyzer, "out_of_time", lambda: False)
    sent, done = 0, 0
    budget = max(0, cfg.analysis_max_per_run - len(done_now))
    for e in todo:
        if done >= budget or out_of_time():
            break
        done += 1
        sig = _signal_from_dict(e["signal"]) if persist else None
        if sig is None:                                 # direct calls keep the original Signal objects
            sig = next(s for s in signals_from_alerts(delivered) if s.ticker == e["signal"]["ticker"])
        try:
            res = analyzer(sig, market_date(now))
        except Exception as ex:                         # one bad company must not block the others
            print(f"analysis failed for {sig.ticker}: {type(ex).__name__}: {ex}")
            log.append(_log_entry(sig, e["alert_at"], now, "failed", error=f"{type(ex).__name__}: {ex}"))
            continue
        text, record = res if isinstance(res, tuple) else (res, None)
        if text:                                        # its plain alert already went out
            text = "📊 <b>Analysis</b> (alert sent earlier)\n" + text
        ok = bool(text) and notifier.send(text)
        sent += ok
        log.append(_log_entry(sig, e["alert_at"], now, "analysed", sent=ok, record=record))
    if persist:
        rest = todo[done:]
        _save(qpath, lpath, rest, log)
        if rest:
            print(f"analysis: {len(rest)} alert(s) waiting for the next run")
    return sent


def _save(qpath, lpath, queue, log):
    os.makedirs(os.path.dirname(qpath) or ".", exist_ok=True)
    with open(qpath + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(queue, fh)
    os.replace(qpath + ".tmp", qpath)
    if log:
        with open(lpath, "a", encoding="utf-8") as fh:
            for entry in log:
                fh.write(json.dumps(entry, default=str) + "\n")

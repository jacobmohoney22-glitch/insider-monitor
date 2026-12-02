from __future__ import annotations

from datetime import datetime


def signals_from_alerts(delivered):
    """Turn delivered alerts into one analysis Signal per company (cluster beats a lone large buy)."""
    from stock_analysis.models import Buyer, Signal
    best: dict[str, Signal] = {}
    for kind, obj in delivered:
        purchases = list(obj.purchases) if kind == "cluster" else [obj]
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
                                date=max(x.tx_date for x in ps)))
        sig = Signal(ticker=p0.ticker.upper(), issuer_name=p0.issuer_name, cik=p0.issuer_cik,
                     kind=kind, buyers=buyers)
        cur = best.get(sig.ticker)
        if cur is None or (sig.kind == "cluster", sig.total_usd) > (cur.kind == "cluster", cur.total_usd):
            best[sig.ticker] = sig
    return sorted(best.values(), key=lambda s: s.total_usd, reverse=True)


def make_analyzer():
    """Real analyzer: free SEC + price data. Imported lazily so a problem here can't stop the monitor."""
    from stock_analysis.config import AnalysisConfig
    from stock_analysis.http import Deadline, Http
    from stock_analysis.report import analyze, format_report
    from stock_analysis.sources import Sources
    acfg = AnalysisConfig.from_env()
    src = Sources(Http(acfg.user_agent, Deadline(acfg.deadline_s)))      # one time budget for the run

    def analyzer(signal, today):
        return format_report(analyze(src, signal, acfg, today), label="INSIDER ANALYSIS")
    return analyzer


def run_analysis(cfg, notifier, delivered, now: datetime, analyzer=None) -> int:
    signals = signals_from_alerts(delivered)[:cfg.analysis_max_per_run]
    if not signals:
        return 0
    analyzer = analyzer or make_analyzer()
    sent = 0
    for sig in signals:
        try:
            text = analyzer(sig, now.date())
        except Exception as e:                      # one bad company must not block the others
            print(f"analysis failed for {sig.ticker}: {type(e).__name__}: {e}")
            continue
        if text and notifier.send(text):
            sent += 1
    return sent

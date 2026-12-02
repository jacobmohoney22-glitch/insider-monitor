from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import date

from .config import AnalysisConfig
from .events import Event, recent_events
from .fundamentals import Fundamentals, extract_fundamentals
from .indicators import StockStats, compute_stats
from .insiders import (BuyerContext, HistoryStats, buyer_contexts, conviction_band, fetch_history,
                       score_signal, summarize)
from .levels import Levels, compute_levels
from .models import Signal
from .risk import RiskResult, assess

FUND_WORDS = re.compile(r"\b(ETF|FUND|PORTFOLIO|SERIES|TRUST)\b", re.I)


@dataclass
class Report:
    signal: Signal
    name: str = ""
    cik: str = ""
    sic: str = ""
    financial: bool = False               # banks, lenders, insurers, REITs (SIC 6000-6799)
    issuer_type: str = "unknown"          # "operating" | "fund_or_trust" | "unknown"
    fundamentals: Fundamentals | None = None
    stats: StockStats | None = None
    spy: StockStats | None = None
    price_provider: str = ""
    events: list[Event] = field(default_factory=list)
    history: HistoryStats | None = None
    contexts: list[BuyerContext] = field(default_factory=list)
    conviction: tuple[int, str, list[str]] | None = None     # (score, band, reasons)
    risk: RiskResult | None = None
    levels: Levels | None = None
    market_cap: float | None = None
    valuation: dict = field(default_factory=dict)
    gaps: list[str] = field(default_factory=list)


def analyze(src, signal: Signal, acfg: AnalysisConfig, today: date) -> Report:
    rep = Report(signal=signal, name=signal.issuer_name)

    def guard(stage, fn, default=None):
        try:
            return fn()
        except Exception as e:                       # one failed source must never sink the report
            rep.gaps.append(f"{stage}: {type(e).__name__}")
            return default

    cik = signal.cik or guard("ticker lookup", lambda: src.cik_for_ticker(signal.ticker))
    if not cik:
        rep.gaps.append("could not match the ticker to an SEC company")
        return rep
    rep.cik = str(cik)
    subs = guard("SEC filing list", lambda: src.submissions(cik)) or {}
    rep.name = subs.get("name") or signal.issuer_name or signal.ticker
    facts = guard("SEC financials", lambda: src.companyfacts(cik))
    rep.fundamentals = extract_fundamentals(facts)
    if rep.fundamentals:
        rep.issuer_type = "operating"
    elif FUND_WORDS.search(rep.name):
        rep.issuer_type = "fund_or_trust"
    rep.sic = str(subs.get("sic") or "")
    rep.financial = rep.sic.isdigit() and 6000 <= int(rep.sic) <= 6799 and int(rep.sic) != 6770
    rep.events = recent_events(subs, today)

    # --- stage 1: the buy ---------------------------------------------------------------
    trades, listed, failed = guard("Form 4 history", lambda: fetch_history(
        src, cik, subs, today, acfg.history_months, acfg.history_cap), ([], 0, 0))
    rep.history = summarize(trades, today, listed, failed)
    if signal.buyers:
        rep.contexts = buyer_contexts(signal, trades)
        score, why = score_signal(signal, rep.contexts, rep.history)
        if rep.issuer_type == "fund_or_trust":
            why.append("note: issuer looks like a fund/trust, not an operating company")
        rep.conviction = (score, conviction_band(score), why)
    if rep.issuer_type == "fund_or_trust":
        return rep                                  # no company analysis for funds

    # --- stage 3: the stock -------------------------------------------------------------
    got = guard("price history", lambda: src.prices(signal.ticker))
    if got:
        bars, provider, notes = got
        if bars:
            rep.stats, rep.price_provider = compute_stats(bars), provider
        else:
            rep.gaps.append("price history: " + ("; ".join(notes) or "no data"))
        if rep.stats:
            spy = guard("market comparison", lambda: src.prices("SPY"))
            if spy and spy[0]:
                rep.spy = compute_stats(spy[0])
    f, s = rep.fundamentals, rep.stats
    if f and s and f.shares:
        rep.market_cap = s.price * f.shares
        m = rep.market_cap
        v = {}
        if f.revenue and f.revenue > 0:
            v["P/S"] = m / f.revenue
        if f.net_income and f.net_income > 0:
            v["P/E"] = m / f.net_income
        if f.equity and f.equity > 0:
            v["P/B"] = m / f.equity
        if f.revenue and f.revenue > 0 and f.debt is not None and not rep.financial:
            v["EV/Revenue"] = (m + (f.net_debt or 0.0)) / f.revenue
        rep.valuation = v

    # --- stage 4 + 5: risk and levels --------------------------------------------------
    rep.risk = assess(f, s, rep.events, rep.history, rep.market_cap, financial=rep.financial)
    if s:
        band = rep.conviction[1] if rep.conviction else "Moderate"
        rep.levels = compute_levels(s, band, rep.risk.band, acfg)
    return rep


# ------------------------------------------------------------------------------------------
def usd(x: float | None) -> str:
    if x is None:
        return "n/a"
    a, sign = abs(x), "-" if x < 0 else ""
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if a >= div:
            return f"{sign}${a / div:,.1f}{suf}".replace(".0" + suf, suf)
    return f"{sign}${a:,.0f}"


def pct(x: float | None, plus: bool = True) -> str:
    return "n/a" if x is None else f"{x:+.0%}" if plus else f"{x:.0%}"


def _e(s: str) -> str:
    return html.escape(s or "", quote=False)


def format_report(rep: Report, label: str = "ANALYSIS", max_len: int = 3900) -> str:
    sig, f, s, L = rep.signal, rep.fundamentals, rep.stats, []
    L.append(f"\U0001F4CA <b>{_e(label)} \u00b7 {_e(sig.ticker)}</b> ({_e(rep.name)})")
    if sig.buyers:
        n = len({b.cik or b.name for b in sig.buyers})
        L.append(f"Trigger: {n} insider{'s' if n != 1 else ''} bought {usd(sig.total_usd)} "
                 f"({sig.first_date} to {sig.last_date})")
    if rep.issuer_type == "fund_or_trust":
        L.append("\nThis looks like a fund or trust, not an operating company, so company, valuation "
                 "and risk analysis are skipped. Treat the insider signal with caution.")
    # 1 - the buy
    L.append("\n<b>1 \u00b7 The buy</b>")
    for b, c in list(zip(sig.buyers, rep.contexts))[:4]:
        bits = []
        if c.pct_of_holdings is not None:
            bits.append(f"adds {c.pct_of_holdings:.0%} to holdings")
        elif c.new_position:
            bits.append("new position")
        bits.append("first buy in 12m" if c.prior_buys == 0 else f"{c.prior_buys} earlier buys")
        if c.sells_usd > 0:
            bits.append(f"sold {usd(c.sells_usd)} in 12m")
        if c.plan_10b5_1:
            bits.append("pre-set plan")
        price = f" @ ${b.price:,.2f}" if b.price else ""
        L.append(f"\u2022 {_e(b.name)} ({_e(b.role)}): {usd(b.usd)}{price} on {b.date} \u2014 {', '.join(bits)}")
        if c.granted_shares > 0 and b is sig.buyers[0]:
            L.append(f"   Received {c.granted_shares:,.0f} sh from the company vs {c.bought_shares:,.0f} bought on the open market (12m)")
    if rep.conviction:
        score, band, why = rep.conviction
        L.append(f"Signal strength: <b>{band}</b> ({score}/100): " + "; ".join(why[:3]))
    h = rep.history
    if h and (h.buys or h.sells):
        L.append(f"Company insiders, 12m: {h.buys} buys ({usd(h.buy_usd)}) vs {h.sells} sells ({usd(h.sell_usd)}). "
                 f"Last 90d: {h.buyers_90d} buyers vs {h.sellers_90d} sellers")
    if h and h.failed:
        L.append(f"(read {h.filings - h.failed} of {h.filings} Form 4 filings)")
    if s and sig.buyers:
        bp = sum(b.usd for b in sig.buyers) / max(sum(b.shares for b in sig.buyers), 1)
        L.append(f"Price now ${s.price:,.2f} ({s.price / bp - 1:+.1%} vs average insider price ${bp:,.2f})")
    if rep.issuer_type != "fund_or_trust":
        # 2 - the company
        L.append("\n<b>2 \u00b7 Company</b>" + (f" (FY ending {f.fy_end})" if f and f.fy_end else ""))
        if f:
            L.append(f"Revenue {usd(f.revenue)} ({pct(f.rev_growth)}), net income {usd(f.net_income)}"
                     + (f" ({pct(f.net_margin, False)} margin)" if f.net_margin is not None else ""))
            if rep.financial:
                L.append(f"Assets {usd(f.assets)}, liabilities {usd(f.liabilities)}, equity {usd(f.equity)}")
                L.append("(Lender / insurer / REIT: debt and free cash flow aren't comparable, so they're left out)")
            else:
                L.append(f"Operating cash flow {usd(f.ocf)}, free cash flow {usd(f.fcf)}")
                L.append(f"Cash {usd(f.cash)} vs debt {usd(f.debt)}; equity {usd(f.equity)}")
            extra = []
            if f.q_rev_yoy is not None:
                extra.append(f"latest quarter revenue {pct(f.q_rev_yoy)} YoY")
            if f.share_growth is not None:
                extra.append(f"share count {pct(f.share_growth)} YoY")
            if extra:
                L.append("; ".join(extra).capitalize())
        else:
            L.append("No financial statements found on file.")
        for e in rep.events[:5]:
            tag = "\u26a0\ufe0f " if e.severity == "red" else ""
            L.append(f"\u2022 {tag}{e.date} {_e(e.form)}: {_e(e.label)}")
        # 3 - the stock
        L.append("\n<b>3 \u00b7 Stock</b>")
        if s:
            cap = f", market cap {usd(rep.market_cap)}" if rep.market_cap else ""
            L.append(f"${s.price:,.2f}{cap}; 52-week ${s.lo52:,.2f} to ${s.hi52:,.2f} ({pct(s.from_high)} from high)")
            rr = f"1m {pct(s.ret_1m)}, 3m {pct(s.ret_3m)}, 1y {pct(s.ret_1y)}"
            if rep.spy and rep.spy.ret_1y is not None and s.ret_1y is not None:
                rr += f" (market 1y {pct(rep.spy.ret_1y)})"
            L.append("Returns: " + rr)
            trend = []
            if s.sma50 and s.sma200:
                trend.append("above 50-day avg" if s.price > s.sma50 else "below 50-day avg")
                trend.append("above 200-day avg" if s.price > s.sma200 else "below 200-day avg")
            if s.rsi14 is not None:
                trend.append(f"RSI {s.rsi14:.0f}")
            L.append("Trend: " + ", ".join(trend) + f"; trades about {usd(s.avg_dollar_vol)}/day")
            if rep.valuation:
                L.append("Valuation: " + ", ".join(f"{k} {v:.1f}" for k, v in rep.valuation.items()))
        else:
            L.append("Price data unavailable this time.")
        # 4 - risk
        if rep.risk:
            L.append(f"\n<b>4 \u00b7 Risk: {rep.risk.band}</b> ({rep.risk.score}/100)")
            for p, t in rep.risk.flags[:5]:
                L.append(f"\u2022 {_e(t)} (+{p})")
            if not rep.risk.flags:
                L.append("\u2022 No risk flags triggered by the data available")
        # 5 - levels
        lv = rep.levels
        if lv:
            L.append("\n<b>5 \u00b7 Levels</b> (mechanical, from volatility and support)")
            L.append(f"Reference ${lv.entry:,.2f}; stop ${lv.stop:,.2f} ({lv.stop_pct:+.1%}, {_e(lv.stop_basis)})")
            L.append("Targets: " + "; ".join(f"{m:g}R ${p:,.2f} ({g:+.0%})" for m, p, g in lv.targets))
            L.append(f"Risk-budget multiplier \u00d7{lv.size_mult:g} (signal strength and risk band)")
            if lv.shares is not None:
                L.append(f"For your account settings: {lv.shares:,} shares (about {usd(lv.position_usd)}), risking {usd(lv.risk_usd)}")
            L.extend(f"Note: {n}" for n in lv.notes[:2])
            L.append("Not a forecast or financial advice.")
    if rep.gaps:
        L.append("\nData gaps: " + "; ".join(rep.gaps[:4]))
    text = "\n".join(L)
    return text if len(text) <= max_len else text[:max_len - 20].rsplit("\n", 1)[0] + "\n(trimmed)"

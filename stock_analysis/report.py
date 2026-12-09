from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from .config import AnalysisConfig
from .events import READ_ITEMS, Event, going_concern_sentence, latest_report, recent_events, refine_event
from .fundamentals import Fundamentals, extract_fundamentals
from .indicators import StockStats, compute_stats
from .insiders import (BuyerContext, HistoryStats, buyer_contexts, conviction_band, fetch_history,
                       score_signal, summarize)
from .levels import Levels, compute_levels
from .models import Signal
from .risk import RiskResult, assess, volatility_band
from .sector import compare, sector_for
from .verdict import decide, format_verdict

FUND_WORDS = re.compile(r"\b(ETF|FUND|PORTFOLIO|SERIES|TRUST)\b", re.I)
MAX_8K_READS = 4                          # 8-K documents read per report (about half a second each)
STALE_DAYS = 7                            # price data older than this (calendar days) is not used


def is_financial(sic: str) -> bool:
    """Banks, lenders, brokers, insurers (SIC 6000-6411) and REITs (6798). Asset managers (6282),
    real-estate operators, royalty companies and blank-check SPACs (6770) keep the normal checks."""
    if not str(sic).isdigit():
        return False
    n = int(sic)
    return (6000 <= n <= 6411 and n != 6282) or n == 6798


@dataclass
class Report:
    signal: Signal
    name: str = ""
    cik: str = ""
    sic: str = ""
    financial: bool = False               # banks, lenders, insurers, REITs
    issuer_type: str = "unknown"          # "operating" | "fund_or_trust" | "unknown"
    fundamentals: Fundamentals | None = None
    stats: StockStats | None = None
    spy: StockStats | None = None
    sector: tuple[str, str, StockStats] | None = None    # (ETF, label, its stats)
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
    price_notes: list[str] = field(default_factory=list)  # first-choice price sources that failed
    missing: list[str] = field(default_factory=list)      # inputs the risk score could not use
    going_concern: str = ""                               # the sentence found, if any
    today: str = ""


def analyze(src, signal: Signal, acfg: AnalysisConfig, today: date) -> Report:
    rep = Report(signal=signal, name=signal.issuer_name, today=today.isoformat())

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
    rep.financial = is_financial(rep.sic)
    rep.events = recent_events(subs, today)
    if not subs:
        rep.missing.append("SEC filing list (recent events unknown)")

    # --- stage 1: the buy ---------------------------------------------------------------
    trades, listed, failed, covered = guard("Form 4 history", lambda: fetch_history(
        src, cik, subs, today, acfg.history_months, acfg.history_cap), ([], 0, 0, None))
    rep.history = summarize(trades, today, listed, failed, covered)
    if signal.buyers:
        rep.contexts = buyer_contexts(signal, trades)
        score, why = score_signal(signal, rep.contexts, rep.history, rep.events)
        if rep.issuer_type == "fund_or_trust":
            why.append("note: issuer looks like a fund/trust, not an operating company")
        rep.conviction = (score, conviction_band(score), why)
    if rep.issuer_type == "fund_or_trust":
        return rep                                  # no company analysis for funds

    # --- stage 2: going-concern check on the latest 10-K / 10-Q ------------------------
    if subs:
        lr = latest_report(subs, today)
        if lr is None:
            rep.missing.append("no 10-K or 10-Q in the last 15 months (going-concern check not possible)")
        else:
            doc = guard("going-concern check", lambda: src.filing_text(cik, lr[2], lr[3]))
            if doc is None:
                rep.missing.append("going-concern check (latest report could not be read)")
            else:
                sentence = going_concern_sentence(doc)
                if sentence:
                    rep.going_concern = sentence[:240]
                    rep.events.insert(0, Event(lr[0], "GOING CONCERN",
                                               f"Going-concern doubt stated in the {lr[1]} (check the wording)", "red"))
        # read the text of recent auditor-change (4.01) and officer-change (5.02) 8-Ks
        texts: dict[str, str | None] = {}
        refined = []
        for e in rep.events:
            if e.form in READ_ITEMS and e.accession and e.doc:
                if e.accession not in texts and len(texts) < MAX_8K_READS:
                    texts[e.accession] = guard("8-K text", lambda e=e: src.filing_text(cik, e.accession, e.doc))
                if texts.get(e.accession):
                    e = refine_event(e, texts[e.accession])
            refined.append(e)
        rep.events = refined
    if rep.fundamentals is None:
        rep.missing.append("financial statements")

    # --- stage 3: the stock -------------------------------------------------------------
    got = guard("price history", lambda: src.prices(signal.ticker))
    if got:
        bars, provider, notes = got
        if bars:
            rep.stats, rep.price_provider = compute_stats(bars), provider
            rep.price_notes = list(notes)
        else:
            rep.gaps.append("price history: " + ("; ".join(notes) or "no data"))
        if rep.stats and rep.stats.price_date < (today - timedelta(days=STALE_DAYS)).isoformat():
            rep.gaps.append(f"price data is stale (last bar {rep.stats.price_date}, {provider}): not used")
            rep.stats = None
        if rep.stats:
            spy = guard("market comparison", lambda: src.prices("SPY"))
            if spy and spy[0]:
                rep.spy = compute_stats(spy[0])
            sec = sector_for(rep.sic)
            if sec:
                got_s = guard("sector comparison", lambda: src.prices(sec[0]))
                st_s = compute_stats(got_s[0]) if got_s and got_s[0] else None
                if st_s:
                    rep.sector = (sec[0], sec[1], st_s)
    if rep.stats is None:
        rep.missing.append("price data")
    f, s = rep.fundamentals, rep.stats
    if f and s and f.shares:
        rep.market_cap = s.price * f.shares
        m = rep.market_cap
        v = {}
        if f.revenue and f.revenue > 0:
            v["P/S"] = m / f.revenue
        ni = f.ni_ttm if f.ni_ttm is not None else f.net_income
        if ni and ni > 0:
            v["P/E"] = m / ni
            if f.share_growth is not None and f.share_growth > 0.15 and f.ni_q and f.ni_q > 0:
                v["P/E latest qtr x4"] = m / (4 * f.ni_q)
        if f.equity and f.equity > 0:
            v["P/B"] = m / f.equity
        if f.revenue and f.revenue > 0 and f.debt is not None and not rep.financial:
            v["EV/Revenue"] = (m + (f.net_debt or 0.0)) / f.revenue
        rep.valuation = v

    # --- stage 4 + 5: risk and levels --------------------------------------------------
    rep.risk = assess(f, s, rep.events, rep.history, rep.market_cap, financial=rep.financial, missing=rep.missing)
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


def _small_pct(x: float) -> str:
    return f"{x:.2%}" if x >= 0.0001 else "under 0.01%"


def _heavy_selling(rep: Report) -> str:
    """A visible note when insiders sold much more than they bought. Not scored: research finds
    insider selling predicts little, but a reader should still see it."""
    h = rep.history
    if not h or h.sell_usd < 1_000_000 or h.sell_usd <= 2 * h.buy_usd:
        return ""
    share = f", about {h.sell_usd / rep.market_cap:.1%} of market value" if rep.market_cap else ""
    since = f" since {h.covered_from} (older filings not read)" if h.covered_from else " in 12m"
    return (f"Insiders sold {usd(h.sell_usd)} vs bought {usd(h.buy_usd)}{since}{share}. "
            "Shown for awareness, not scored (insider selling predicts little on its own)")


def sector_line(s: StockStats, sector: tuple[str, str, StockStats]) -> str:
    etf, label, e = sector
    parts = [f"{n} {pct(a)} vs {pct(b)}" for n, a, b in (("1m", s.ret_1m, e.ret_1m), ("3m", s.ret_3m, e.ret_3m),
                                                         ("1y", s.ret_1y, e.ret_1y)) if a is not None and b is not None]
    how = compare(s.ret_1m, e.ret_1m)
    note = {"with": "moving with its sector", "worse": "falling behind its sector (company-specific?)",
            "better": "beating its sector"}.get(how, "")
    return f"Sector ({_e(label)}, {etf}): " + ", ".join(parts) + (f": {note}" if note else "")


def format_report(rep: Report, label: str = "ANALYSIS", max_len: int = 3900) -> str:
    sig, f, s, L = rep.signal, rep.fundamentals, rep.stats, []
    L.append(f"\U0001F4CA <b>{_e(label)} · {_e(sig.ticker)}</b> ({_e(rep.name)})")
    if sig.buyers:
        n = len({b.cik or b.name for b in sig.buyers})
        L.append(f"Trigger: {n} insider{'s' if n != 1 else ''} bought {usd(sig.total_usd)} "
                 f"({sig.first_date} to {sig.last_date})")
    L.append("")
    L.extend(format_verdict(decide(rep), _e))
    if rep.issuer_type == "fund_or_trust":
        L.append("\nThis looks like a fund or trust, not an operating company, so company, valuation "
                 "and risk analysis are skipped. Treat the insider signal with caution.")
    # 1 - the buy
    L.append("\n<b>1 · The buy</b>")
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
        L.append(f"• {_e(b.name)} ({_e(b.role)}): {usd(b.usd)}{price} on {b.date} — {', '.join(bits)}")
        if c.granted_shares > 0 and b is sig.buyers[0]:
            L.append(f"   Received {c.granted_shares:,.0f} sh from the company vs {c.bought_shares:,.0f} bought on the open market (12m)")
    if rep.conviction:
        score, band, why = rep.conviction
        L.append(f"Signal strength: <b>{band}</b> ({score}/100): " + "; ".join(_e(w) for w in why))
    if sig.buyers and rep.market_cap:
        L.append(f"Buy size: {_small_pct(sig.total_usd / rep.market_cap)} of the company's market value")
    h = rep.history
    if h and (h.buys or h.sells):
        L.append(f"Company insiders, 12m: {h.buys} buy rows ({usd(h.buy_usd)}) vs {h.sells} sell rows ({usd(h.sell_usd)}). "
                 f"Last 90d: {h.buyers_90d} buyers vs {h.sellers_90d} sellers")
    if h and h.failed:
        L.append(f"(read {h.filings - h.failed} of {h.filings} Form 4 filings)")
    if h and h.covered_from:
        L.append(f"(Form 4 history read back to {h.covered_from} only: filing limit reached)")
    priced = [b for b in sig.buyers if b.price]
    if s and priced:
        bp = sum(b.usd for b in priced) / max(sum(b.shares for b in priced), 1)
        L.append(f"Price now ${s.price:,.2f} ({s.price / bp - 1:+.1%} vs average insider price ${bp:,.2f})")
        if abs(s.price / bp - 1) > 0.5:
            L.append("⚠️ Price differs from the insider purchase price by more than 50%: "
                     "possible split or data error. Check before using the levels.")
    if rep.issuer_type != "fund_or_trust":
        # 2 - the company
        L.append("\n<b>2 · Company</b>" + (f" (FY ending {f.fy_end})" if f and f.fy_end else ""))
        if f:
            L.append(f"Revenue {usd(f.revenue)} ({pct(f.rev_growth)}), net income {usd(f.net_income)}"
                     + (f" ({pct(f.net_margin, False)} margin)" if f.net_margin is not None else ""))
            if rep.financial:
                eta = f" (equity {f.equity_to_assets:.1%} of assets)" if f.equity_to_assets is not None else ""
                L.append(f"Assets {usd(f.assets)}, liabilities {usd(f.liabilities)}, equity {usd(f.equity)}{eta}")
                L.append("(Bank / lender / insurer / REIT: debt is judged by equity vs assets; "
                         "cash-flow and debt-to-equity checks aren't comparable, so they're left out)")
            else:
                L.append(f"Operating cash flow {usd(f.ocf)}, free cash flow {usd(f.fcf)}")
                inv = f" + {usd(f.short_inv)} short-term investments" if f.short_inv else ""
                L.append(f"Cash {usd(f.cash)}{inv} vs debt {usd(f.debt)}; equity {usd(f.equity)}")
            extra = []
            if f.q_rev_yoy is not None:
                extra.append(f"latest quarter revenue {pct(f.q_rev_yoy)} YoY")
            if f.share_growth is not None:
                extra.append(f"share count {pct(f.share_growth)} vs a year ago")
            if extra:
                L.append("; ".join(extra).capitalize())
        else:
            L.append("No financial statements found on file.")
        if rep.going_concern:
            L.append(f"⛔ Going-concern wording: “{_e(rep.going_concern)}”")
        for e in rep.events[:6]:
            tag = "⛔ " if e.override else ("⚠️ " if e.severity == "red" else "")
            L.append(f"• {tag}{e.date} {_e(e.form)}: {_e(e.label)}")
        # 3 - the stock
        L.append("\n<b>3 · Stock</b>")
        if s:
            when = f"close {s.price_date}" + (", may be intraday" if s.price_date == rep.today else "")
            src = f", {rep.price_provider}" if rep.price_provider else ""
            cap = f", market cap {usd(rep.market_cap)}" if rep.market_cap else ""
            L.append(f"${s.price:,.2f} ({when}{src}){cap}")
            if rep.price_notes:
                L.append(f"Note: using the backup price source ({_e(rep.price_provider)}); "
                         + "; ".join(_e(n[:80]) for n in rep.price_notes[:2]))
            L.append(f"52-week ${s.lo52:,.2f} to ${s.hi52:,.2f} ({pct(s.from_high)} from high)"
                     + (" [from closing prices: an intraday print looked like a bad tick]" if s.range_from_closes else ""))
            rr = f"1m {pct(s.ret_1m)}, 3m {pct(s.ret_3m)}, 1y {pct(s.ret_1y)}"
            if rep.spy and rep.spy.ret_1y is not None and s.ret_1y is not None:
                rr += f" (market 1y {pct(rep.spy.ret_1y)})"
            L.append("Returns: " + rr)
            if rep.sector:
                L.append(sector_line(s, rep.sector))
            if s.vol_ann is not None:
                L.append(f"Volatility: <b>{volatility_band(s.vol_ann)}</b> ({s.vol_ann:.0%} a year, "
                         f"about {s.daily_vol:.1%} on a typical day)")
            trend = []
            if s.sma50 and s.sma200:
                trend.append("above 50-day avg" if s.price > s.sma50 else "below 50-day avg")
                trend.append("above 200-day avg" if s.price > s.sma200 else "below 200-day avg")
            if s.rsi14 is not None:
                trend.append(f"RSI {s.rsi14:.0f}")
            L.append("Trend: " + ", ".join(trend) + f"; trades about {usd(s.avg_dollar_vol)}/day")
            if s.big_move > 0.40:
                L.append(f"⚠️ One-day move of {s.big_move:.0%} on {s.big_move_date}: check for a split, "
                         "bad data or major news")
            if rep.valuation:
                names = {"P/E": "P/E (last 12m)" if f and f.ni_ttm is not None else "P/E",
                         "P/E latest qtr x4": "P/E (latest quarter x4)"}
                L.append("Valuation: " + ", ".join(f"{names.get(k, k)} {v:.1f}" for k, v in rep.valuation.items()))
                if "P/E latest qtr x4" in rep.valuation:
                    L.append("Share count changed a lot this year (merger or offering?), so the 12-month P/E mixes "
                             "old and new share counts; the latest-quarter figure may be closer")
        else:
            L.append("Price data unavailable this time.")
        # 4 - risk
        r = rep.risk
        if r:
            vol = f" · <b>Volatility: {volatility_band(s.vol_ann)}</b>" if s and s.vol_ann is not None else ""
            if r.overrides:
                L.append(f"\n⛔ <b>4 · Risk: High (override)</b> ({r.score}/100 from flags){vol}")
                L.extend(f"⛔ {_e(o)}" for o in r.overrides)
            elif r.incomplete:
                L.append(f"\n<b>4 · Risk: Incomplete</b> (partial score {r.score}/100; missing: "
                         + "; ".join(_e(m) for m in r.missing) + f"){vol}")
            else:
                L.append(f"\n<b>4 · Risk: {r.band}</b> ({r.score}/100){vol}")
            for p, t in r.flags[:5]:
                L.append(f"• {_e(t)} (+{p})")
            if len(r.flags) > 5:
                rest = r.flags[5:]
                L.append(f"• +{len(rest)} smaller flag{'s' if len(rest) > 1 else ''} (+{sum(p for p, _ in rest)})")
            if not r.flags:
                L.append("• No risk flags triggered by the data available")
            sold = _heavy_selling(rep)
            if sold:
                L.append(f"ℹ️ {sold}")
        # 5 - levels
        lv = rep.levels
        if lv:
            L.append("\n<b>5 · Levels</b> (mechanical, from volatility)")
            L.append(f"Reference ${lv.entry:,.2f}; stop ${lv.stop:,.2f} ({lv.stop_pct:+.1%}, {_e(lv.stop_basis)})")
            if lv.too_volatile:
                L.append(f"⚠️ {_e(lv.notes[0])}")
            L.append("Reference targets (not predictions): "
                     + "; ".join(f"{m:g}R ${p:,.2f} ({g:+.0%})" for m, p, g in lv.targets))
            if lv.time_exit:
                L.append(f"Time limit: review or exit around {lv.time_exit} (about 6 months) if neither level is hit")
            if lv.size_mult != 1.0:
                L.append(f"Risk-budget multiplier ×{lv.size_mult:g} (signal strength and risk band)")
            if lv.shares is not None:
                L.append(f"For your account settings: {lv.shares:,} shares (about {usd(lv.position_usd)}), risking {usd(lv.risk_usd)}")
            L.extend(f"Note: {_e(n)}" for n in (lv.notes[1:] if lv.too_volatile else lv.notes)[:2])
            L.append("Not a forecast or financial advice.")
    if rep.gaps:
        L.append("\nData gaps: " + "; ".join(_e(g) for g in rep.gaps[:6]))
    text = "\n".join(L)
    return text if len(text) <= max_len else text[:max_len - 20].rsplit("\n", 1)[0] + "\n(trimmed)"

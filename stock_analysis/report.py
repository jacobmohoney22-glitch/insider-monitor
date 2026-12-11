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
from .context import (PRESS_ITEMS, NewsCheck, RoleInfo, changes_since, describe_changes, find_roles,
                      guidance_change, news_before, reit_type, text_of)
from .sector import compare, sector_for, sub_industry
from .verdict import decide, format_verdict
from .window import Window, build_window, trend_note

FUND_WORDS = re.compile(r"\b(ETF|FUND|PORTFOLIO|SERIES|TRUST)\b", re.I)
MAX_8K_READS = 4                          # 8-K documents read per report (about half a second each)
MAX_PRESS_FILINGS = 8                     # recent 8-Ks whose file list is checked for press releases (exhibit 99)
MAX_PRESS_DOCS = 5                        # press releases read per report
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
    sector: tuple[str, str, StockStats] | None = None    # closest benchmark: (ETF or peer list, label, stats)
    sector_broad: tuple[str, str, StockStats] | None = None   # the broad sector fund, when the above is narrower
    bars: list = field(default_factory=list, repr=False)
    roles: dict = field(default_factory=dict)            # buyer name -> RoleInfo (chairman? investor-linked?)
    news: NewsCheck | None = None                        # company news in the 10 days before the buy
    changes: list = field(default_factory=list)          # (date, what) deals / new debt since the balance sheet
    guidance: tuple[str, str] | None = None              # (date, sentence) guidance withdrawn or lowered
    reit_kind: str | None = None
    window: Window | None = None                         # every open-market buy in the look-back window
    timing: list = field(default_factory=list)           # (buyer, first buy date in window, NewsCheck) per insider
    listing: list[str] = field(default_factory=list)     # exchange-listing problems (price, equity, deficiency notice)
    exchanges: list[str] = field(default_factory=list)
    payout_yield: float | None = None                    # latest quarterly payout x4 / price
    yield_stock: bool = False
    total_ret: tuple = (None, None, None)                # stock 1m/3m/1y with distributions
    programs: dict = field(default_factory=dict)         # buyer -> (low, high, buys in 12m): standing buy programs
    related: list = field(default_factory=list)          # (date, sentence) related-party deals naming a buyer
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
    if signal.buyers:
        rep.window = build_window(signal, trades, today, acfg.window_days,
                                  history_ok=bool(listed and failed < listed))
        signal = rep.signal = rep.window.signal          # score and show the whole window, not just this alert
        # buys in this alert that the SEC's filing list doesn't show yet join the history, so every
        # number (90-day buyers, holdings, window) comes from the same set of transactions
        trades = trades + [alert_trade(r) for r in rep.window.rows if r.new and not r.in_history]
    rep.history = summarize(trades, today, listed, failed, covered)
    if signal.buyers:
        rep.contexts = buyer_contexts(signal, trades)
    if rep.issuer_type == "fund_or_trust":
        if signal.buyers:
            score, why = score_signal(signal, rep.contexts, rep.history, rep.events)
            why.append("note: issuer looks like a fund/trust, not an operating company")
            rep.conviction = (score, conviction_band(score), why)
        return rep                                  # no company analysis for funds
    docs: list[tuple[str, str]] = []                # (filing date, plain text) read for roles and guidance
    press: list[tuple[str, str]] = []
    report_text = ""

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
                report_text = text_of(doc)
                docs.append((lr[0], report_text))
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
        when = {e.accession: e.date for e in rep.events}
        docs += [(when.get(a, ""), text_of(x)) for a, x in texts.items() if x]
        # press releases (exhibit 99) of recent 8-Ks: chairman titles, investor links, guidance
        rec = subs.get("filings", {}).get("recent", {})
        cutoff = (today - timedelta(days=180)).isoformat()
        rows = sorted(((d, a) for d, f_, it, a in zip(rec.get("filingDate", []), rec.get("form", []),
                                                      rec.get("items", []), rec.get("accessionNumber", []))
                       if f_ == "8-K" and d >= cutoff and set(str(it).replace(" ", "").split(",")) & PRESS_ITEMS),
                      reverse=True)[:MAX_PRESS_FILINGS]
        for d, acc in rows:
            if len(press) >= MAX_PRESS_DOCS:
                break
            names = guard("press-release list", lambda acc=acc: src.filing_index(cik, acc)) or []
            for name in names:
                low = name.lower()
                if len(press) < MAX_PRESS_DOCS and re.search(r"ex-?99", low) and low.endswith((".htm", ".html")):
                    x = guard("press release", lambda acc=acc, name=name: src.filing_text(cik, acc, name))
                    if x:
                        press.append((d, text_of(x)))
        docs += press
        # deal 8-Ks (agreements signed / deals closed) from the past year: related-party sales are disclosed there
        deals = sorted(((d, a, p) for d, f_, it, a, p in zip(rec.get("filingDate", []), rec.get("form", []), rec.get("items", []),
                                                            rec.get("accessionNumber", []), rec.get("primaryDocument", []))
                        if f_ == "8-K" and p and d >= (today - timedelta(days=365)).isoformat()
                        and set(str(it).replace(" ", "").split(",")) & {"1.01", "2.01"}), reverse=True)[:3]
        for d, acc, p in deals:
            if acc in texts:
                continue
            x = guard("deal filing", lambda acc=acc, p=p: src.filing_text(cik, acc, p))
            if x:
                docs.append((d, text_of(x)))
        # the latest proxy statement lists every director's board title ("Chair of the Board")
        proxy = max(((d, a, p) for d, f_, a, p in zip(rec.get("filingDate", []), rec.get("form", []),
                                                      rec.get("accessionNumber", []), rec.get("primaryDocument", []))
                     if f_ in ("DEF 14A", "DEFM14A") and d >= (today - timedelta(days=460)).isoformat() and p), default=None)
        if proxy and signal.buyers:
            x = guard("proxy statement", lambda: src.filing_text(cik, proxy[1], proxy[2]))
            if x:
                docs.append((proxy[0], text_of(x)))
    rep.roles = {b.name: find_roles(b.name, docs) for b in signal.buyers}
    rep.guidance = guidance_change(press)
    # a CEO exit announced with "outlook reaffirmed" in the same-day press release
    from .events import REAFFIRM
    for i, e in enumerate(rep.events):
        if e.form == "8-K 5.02" and "outlook reaffirmed" not in e.label and re.search(r"\b(CEO|CFO)\b", e.label) \
                and any(d == e.date and REAFFIRM.search(x) for d, x in press):
            rep.events[i] = Event(e.date, e.form, e.label + ", outlook reaffirmed", e.severity, e.accession, e.doc)
    rep.events = auditor_in_context(rep.events, subs, rep.going_concern, today)
    rep.exchanges = [str(x) for x in (subs.get("exchanges") or []) if x]
    if rep.sic == "6798":
        rep.reit_kind = reit_type(report_text)
    if signal.buyers:
        score, why = score_signal(signal, rep.contexts, rep.history, rep.events, rep.roles)
        rep.conviction = (score, conviction_band(score), why)
    if rep.fundamentals is None:
        rep.missing.append("financial statements")

    # --- stage 3: the stock -------------------------------------------------------------
    got = guard("price history", lambda: src.prices(signal.ticker))
    if got:
        bars, provider, notes = got
        if bars:
            rep.stats, rep.price_provider = compute_stats(bars), provider
            rep.price_notes = list(notes)
            rep.bars = bars
        else:
            rep.gaps.append("price history: " + ("; ".join(notes) or "no data"))
        if rep.stats and rep.stats.price_date < (today - timedelta(days=STALE_DAYS)).isoformat():
            rep.gaps.append(f"price data is stale (last bar {rep.stats.price_date}, {provider}): not used")
            rep.stats = None
        if rep.stats:
            spy = guard("market comparison", lambda: src.prices("SPY"))
            if spy and spy[0]:
                rep.spy = compute_stats(spy[0])
            def bench(symbols):
                stats, totals = [], []
                for sym in symbols:
                    got_s = guard("sector comparison", lambda sym=sym: src.prices(sym))
                    if got_s and got_s[0]:
                        stats.append(compute_stats(got_s[0]))
                        totals.append(total_returns(got_s[0]))
                return average_stats(stats, totals)
            rep.total_ret = total_returns(bars)
            sub = sub_industry(rep.sic, rep.reit_kind, signal.ticker)
            broad = sector_for(rep.sic)
            if sub:
                st_s = bench(sub[2])
                if st_s:
                    rep.sector = (sub[0], sub[1], st_s)
            if broad and (not sub or broad[0] != sub[0]):
                st_b = bench([broad[0]])
                if st_b:
                    if rep.sector:
                        rep.sector_broad = (broad[0], broad[1], st_b)
                    else:
                        rep.sector = (broad[0], broad[1], st_b)
        first_new = rep.window.alert.first_date if rep.window else signal.first_date
        labels = {(e.date, e.form.split(" ", 1)[1]): e.label for e in rep.events if e.form.startswith("8-K ")}
        rep.news = news_before(subs, first_new, rep.bars, labels=labels) if signal.buyers else None
        # the same check for EVERY insider in the window, from their own first buy
        for b in signal.buyers:
            first = min((r[0] for r in b.rows), default=b.date) if b.rows else b.date
            rep.timing.append((b, first, news_before(subs, first, rep.bars, labels=labels)))
    if rep.stats is None:
        rep.missing.append("price data")
    f, s = rep.fundamentals, rep.stats
    if f:
        rep.changes = changes_since(subs, f.bs_date, today)
    rep.listing = listing_issues(rep, subs, today)
    if f and f.dpu and s:
        rep.payout_yield = f.dpu[-1][1] * 4 / s.price if s.price else None
    rep.yield_stock = is_yield_stock(rep)
    if signal.buyers:
        rep.programs = accumulation_programs(signal, trades, today)
        rep.related = related_party_deals([b.name for b in signal.buyers], docs)
        if rep.programs and rep.conviction:
            top = max(signal.buyers, key=lambda b: b.usd)
            if top.name in rep.programs and rep.conviction[0] > 64:
                sc, band, why = rep.conviction
                why = why + [f"capped at Moderate: {top.name} buys on a standing program"]
                rep.conviction = (64, conviction_band(64), why)
    if f and s and f.shares:
        rep.market_cap = s.price * f.shares
        m = rep.market_cap
        v = {}
        if f.revenue and f.revenue > 0:
            v["P/S"] = m / f.revenue
        ni = f.ni_ttm if f.ni_ttm is not None else f.net_income
        if rep.sic == "6798" and rep.reit_kind != "mortgage":
            # REITs: price / funds from operations, not P/E (profit swings with depreciation and property sales)
            if f.ffo_ttm and f.ffo_ttm > 0:
                v["P/FFO"] = m / f.ffo_ttm
        else:
            if ni and ni > 0 and f.share_growth is not None and f.share_growth > 0.15 and f.ni_q and f.ni_q > 0:
                v["P/E latest qtr x4"] = m / (4 * f.ni_q)        # post-merger / post-offering run rate first
            if ni and ni > 0:
                v["P/E"] = m / ni
        if f.equity and f.equity > 0:
            v["P/B"] = m / f.equity
        if f.revenue and f.revenue > 0 and f.debt is not None and not rep.financial:
            v["EV/Revenue"] = (m + (f.net_debt or 0.0)) / f.revenue
        rep.valuation = v

    # --- stage 4 + 5: risk and levels --------------------------------------------------
    rep.risk = assess(f, s, rep.events, rep.history, rep.market_cap, financial=rep.financial, missing=rep.missing,
                      extra_flags=context_flags(rep))
    if s:
        band = rep.conviction[1] if rep.conviction else "Moderate"
        rep.levels = compute_levels(s, band, rep.risk.band, acfg)
    return rep


def alert_trade(r):
    """A purchase row from the alert as a history transaction."""
    from .models import InsiderTrade
    return InsiderTrade(owner=r.name, owner_cik=r.cik if r.cik.isdigit() else "", role=r.role, is_officer=False,
                        is_director=False, is_ten_pct=False, code="P", date=r.date, shares=r.shares, price=r.price,
                        acquired=True, post_shares=r.post, plan_10b5_1=False, accession="(alert)",
                        line=r.line or ("D" if r.post is not None else ""), security="common stock" if r.post is not None else "")


@dataclass
class AvgStats:
    """Equal-weighted returns of a peer group (or one ETF); tr_* include dividends/distributions."""
    ret_1m: float | None
    ret_3m: float | None
    ret_1y: float | None
    n: int = 1
    tr_1m: float | None = None
    tr_3m: float | None = None
    tr_1y: float | None = None


def total_returns(bars) -> tuple:
    """(1m, 3m, 1y) returns on dividend-adjusted closes, when the price feed gives them."""
    adj = [b.adj for b in bars or []]
    if not adj or any(a is None or a <= 0 for a in adj[-253:]):
        return None, None, None
    r = lambda n: adj[-1] / adj[-1 - n] - 1 if len(adj) > n else None
    return r(21), r(63), r(252)


def average_stats(stats: list, totals: list | None = None) -> AvgStats | None:
    if not stats:
        return None
    def avg(xs):
        xs = [x for x in xs if x is not None]
        return sum(xs) / len(xs) if xs else None
    out = AvgStats(avg([s.ret_1m for s in stats]), avg([s.ret_3m for s in stats]), avg([s.ret_1y for s in stats]), len(stats))
    if totals:
        out.tr_1m, out.tr_3m, out.tr_1y = (avg([t[i] for t in totals]) for i in range(3))
    return out


YIELD_NAME = re.compile(r"\b(L\.?P\.?|Partners,? L\.?P\.?|Royalty Trust|BDC)\b", re.I)


def is_yield_stock(rep) -> bool:
    """REITs, partnerships (MLPs), BDCs and anything yielding 5%+: judged on payout and coverage."""
    if rep.sic in ("6798", "6726") or YIELD_NAME.search(rep.name or ""):
        return True
    return bool(rep.payout_yield and rep.payout_yield >= 0.05)


def accumulation_programs(signal, trades, today: date) -> dict:
    """Insiders with 10+ open-market buys in 12 months, mostly within +/-10% of their median price:
    a standing program, not a new view. {name: (low, high, count)}."""
    lo = (today - timedelta(days=365)).isoformat()
    out = {}
    for b in signal.buyers:
        px = sorted(t.price for t in trades if t.code == "P" and t.price and t.date >= lo
                    and ((b.cik and t.owner_cik == b.cik) or t.owner.lower() == b.name.lower()))
        if len(px) < 10:
            continue
        mid = px[len(px) // 2]
        near = [p for p in px if abs(p / mid - 1) <= 0.10]
        if len(near) >= 0.8 * len(px):
            out[b.name] = (near[int(0.1 * (len(near) - 1))], near[int(0.9 * (len(near) - 1))], len(px))
    return out


_RELATED = re.compile(r"related[- ]part(?:y|ies)|\baffiliate[sd]? of\b|owned by (?:members of )?(?:the )?\w+ family|"
                      r"family members|\bcontrolled by (?:Mr|Ms|Mrs|Dr)\b|an entity (?:owned|controlled) by", re.I)
_DEAL = re.compile(r"\b(sale|sold|sells?|purchase[ds]?|acquir\w*|divest\w*|asset[s]? (?:were|was) sold|transaction)\b", re.I)


def related_party_deals(names: list[str], docs: list[tuple[str, str]], limit: int = 2) -> list[tuple[str, str]]:
    """(date, sentence) for asset sales/purchases with a related party that name a buyer (or their family)."""
    from .context import name_parts, sentences
    lasts = [np[1] for np in (name_parts(n) for n in names) if np]
    if not lasts:
        return []
    who = re.compile(r"\b(" + "|".join(re.escape(x) for x in lasts) + r")\b")
    out, seen = [], set()
    for d, t in sorted(docs, reverse=True):
        ss = sentences(t)
        for i, s in enumerate(ss):
            near = " ".join(ss[max(0, i - 2):i + 3])            # the deal terms are often a sentence or two away
            if len(s) < 600 and who.search(s) and _RELATED.search(s) and _DEAL.search(near) and re.search(r"\$\s?[\d.,]+", near):
                key = s[:80]
                if key not in seen:
                    seen.add(key)
                    out.append((d, s.strip()[:240]))
                    if len(out) >= limit:
                        return out
    return out


def auditor_in_context(events: list[Event], subs: dict, going_concern: str, today: date) -> list[Event]:
    """An auditor dismissal is usually routine, but not after a late filing, a restatement or going-concern
    doubt in the 12 months before it: then it is a red flag."""
    rec = ((subs or {}).get("filings") or {}).get("recent") or {}
    rows = list(zip(rec.get("filingDate", []), rec.get("form", []), rec.get("items", [])))
    out = []
    for e in events:
        if e.form == "8-K 4.01" and e.severity != "red":
            lo = (date.fromisoformat(e.date) - timedelta(days=365)).isoformat()
            why = set()
            for d, form, items in rows:
                if lo <= d <= e.date:
                    if form.startswith("NT 10-"):
                        why.add(f"late filing ({d})")
                    if form.startswith("8-K") and "4.02" in str(items):
                        why.add(f"restatement ({d})")
            if going_concern:
                why.add("going-concern doubt")
            if why:
                e = Event(e.date, e.form, "Auditor change amid " + ", ".join(sorted(why)), "red", e.accession, e.doc)
        out.append(e)
    return out


def listing_issues(rep: Report, subs: dict, today: date) -> list[str]:
    """Exchange-listing problems: price under $1, Nasdaq equity under $2.5M, a deficiency notice (8-K 3.01)."""
    out = []
    exch = " ".join(rep.exchanges).lower()
    listed = "nasdaq" in exch or "nyse" in exch
    s, f = rep.stats, rep.fundamentals
    if listed and s and s.price < 1.0:
        out.append(f"price ${s.price:.2f} under the $1 minimum bid")
    if "nasdaq" in exch and f and f.equity is not None and f.equity < 2.5e6:
        out.append(f"equity {usd(f.equity)} under Nasdaq's $2.5M minimum")
    rec = ((subs or {}).get("filings") or {}).get("recent") or {}
    lo = (today - timedelta(days=365)).isoformat()
    notices = sorted({d for d, form, items in zip(rec.get("filingDate", []), rec.get("form", []), rec.get("items", []))
                      if form == "8-K" and "3.01" in str(items) and d >= lo})
    if notices:
        out.append(f"listing deficiency notice (8-K 3.01, {', '.join(notices[-2:])})")
    return out


def context_flags(rep: Report) -> list[tuple[int, str]]:
    """Risk flags from what changed recently: deals/new debt since the balance sheet, dividend cut, guidance cut."""
    out = []
    f = rep.fundamentals
    if rep.changes and f:
        out.append((6, f"Big changes since the {f.bs_date} balance sheet: {describe_changes(rep.changes)}. "
                       "Debt, equity and leverage shown are STALE"))
    if f and f.dividend_cut:
        old, new, end = f.dividend_cut
        out.append((6, f"Dividend cut: ${new:,.2f} a quarter (quarter to {end}) vs ${old:,.2f} within the past year"))
    if rep.guidance:
        out.append((6, f"Guidance withdrawn or lowered ({rep.guidance[0]})"))
    f2 = rep.fundamentals
    if rep.yield_stock and f2 and f2.coverage_ttm is not None and f2.coverage_ttm < 1.0:
        q = f" (latest quarter {f2.coverage_q:.2f}x)" if f2.coverage_q is not None else ""
        out.append((8, f"Payout coverage {f2.coverage_ttm:.2f}x over 12 months{q}: operating cash after capex "
                       "doesn't cover distributions"))
    if rep.related:
        out.append((5, f"Related-party deal involving an insider ({rep.related[0][0]})"))
    for issue in rep.listing:
        if "3.01" not in issue:                  # the 3.01 notice itself is already a red-flag filing
            out.append((6, f"Listing risk: {issue}"))
    return out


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


def sector_line(s: StockStats, sector, prefix: str = "") -> str:
    etf, label, e = sector
    parts = [f"{n} {pct(a)} vs {pct(b)}" for n, a, b in (("1m", s.ret_1m, e.ret_1m), ("3m", s.ret_3m, e.ret_3m),
                                                         ("1y", s.ret_1y, e.ret_1y)) if a is not None and b is not None]
    how = compare(s.ret_1m, e.ret_1m, s.ret_3m, e.ret_3m)
    note = {"with": "moving with its group", "worse": "falling behind its group (company-specific?)",
            "better": "beating its group", "mixed": "mixed vs its group (1m and 3m disagree)"}.get(how, "")
    name = prefix or ("Peers" if etf.startswith("peers") else "Sector")
    where = f"{_e(label)}, {etf.replace('peers: ', 'avg of ')}"
    return f"{name} ({where}): " + ", ".join(parts) + (f": {note}" if note else "")


def _buyer_lines(L: list, rep: Report, b, c, w) -> None:
    """One buyer: window total (and what was new in this alert), price, date, and context."""
    sig = rep.signal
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
    if c.prior_buys >= 3 and c.pct_of_holdings is not None and c.pct_of_holdings < 0.01:
        bits.append("routine buyer")
    price = f" @ ${b.price:,.2f}" if b.price else ""
    info = rep.roles.get(b.name)
    role = b.role + (f" · {info.chair} per company filings" if info and info.chair and "chair" not in b.role.lower() else "")
    amount = usd(b.usd)
    rows = [r for r in (w.rows if w else []) if r.cik in (b.cik, (b.cik or b.name).lower())]
    if len(rows) > 1:
        dates = sorted({r.date for r in rows})
        span = dates[0] if len(dates) == 1 else f"{dates[0]} to {dates[-1]}"
        new_usd = sum(r.usd for r in rows if r.new)
        newpart = f"{usd(new_usd)} new in this alert, " if 0 < new_usd < b.usd - 1 else ""
        amount = f"{newpart}{usd(b.usd)} total in {len(rows)} buys"
        when = span
    else:
        when = b.date
    L.append(f"• {_e(b.name)} ({_e(role)}): {amount}{price} on {when} — {', '.join(bits)}")
    if info and info.investor:
        q = info.investor if len(info.investor) <= 200 else info.investor[:200].rsplit(" ", 1)[0] + "…"
        L.append(f"   ℹ️ Board seat tied to an investment deal: “{_e(q)}”")
    if c.granted_shares > 0 and b is sig.buyers[0]:
        L.append(f"   Received {c.granted_shares:,.0f} sh from the company vs {c.bought_shares:,.0f} bought on the open market (12m)")


def render(rep: Report, detail: str = "compact", label: str = "INSIDER ANALYSIS") -> str:
    """The message for Telegram: compact (default) or the full long report."""
    if detail == "full":
        return format_report(rep, label=label)
    from .compact import format_compact
    return format_compact(rep)


def format_report(rep: Report, label: str = "ANALYSIS", max_len: int = 7600) -> str:
    """The Telegram notifier splits anything over one message (4096 characters) at line breaks,
    so a long report arrives as two messages rather than being cut short."""
    sig, f, s, L = rep.signal, rep.fundamentals, rep.stats, []
    L.append(f"\U0001F4CA <b>{_e(label)} · {_e(sig.ticker)}</b> ({_e(rep.name)})")
    w = rep.window
    trig = w.alert if w else sig
    if trig.buyers:
        n = len({b.cik or b.name for b in trig.buyers})
        L.append(f"Trigger: {n} insider{'s' if n != 1 else ''} bought {usd(trig.total_usd)} "
                 f"({trig.first_date} to {trig.last_date})")
    if w and (sig.total_usd > trig.total_usd + 1 or len(sig.buyers) > len(trig.buyers)):
        n = len({b.cik or b.name for b in sig.buyers})
        L.append(f"Last {w.days} days, all open-market buys: {n} insider{'s' if n != 1 else ''}, "
                 f"{len(w.rows)} buys, {usd(sig.total_usd)} ({sig.first_date} to {sig.last_date}). "
                 "Scored on the whole window")
    L.append("")
    L.extend(format_verdict(decide(rep), _e))
    if rep.issuer_type == "fund_or_trust":
        L.append("\nThis looks like a fund or trust, not an operating company, so company, valuation "
                 "and risk analysis are skipped. Treat the insider signal with caution.")
    # 1 - the buy
    L.append("\n<b>1 · The buy</b>")
    pairs = list(zip(sig.buyers, rep.contexts))
    if w:
        new_keys = {r.cik for r in w.rows if r.new}
        isnew = lambda b: (b.cik or b.name).lower() in new_keys or b.cik in new_keys
        groups = [("New in this alert", [x for x in pairs if isnew(x[0])]),
                  (f"Earlier in the last {w.days} days (already reported or under the alert rules)",
                   [x for x in pairs if not isnew(x[0])])]
        if not groups[1][1]:
            groups = [("", groups[0][1])]
    else:
        groups = [("", pairs)]
    shown = 0
    for title, group in groups:
        if not group or shown >= 6:
            continue
        if title:
            L.append(f"<i>{_e(title)}</i>")
        for b, c in group[:6 - shown]:
            shown += 1
            _buyer_lines(L, rep, b, c, w)
    if w:
        note = trend_note(w, rep.bars)
        if note:
            L.append("Trend: " + _e(note))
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
    nw = rep.news
    if nw and (nw.events or nw.prior_ret is not None):
        what = ", ".join(f"{w} ({d})" for d, w in nw.events[:3]) or "no 8-K news"
        before = f"; stock {pct(nw.prior_ret)} in the 5 trading days before the first buy" if nw.prior_ret is not None else ""
        after = f", {pct(nw.since_ret)} since" if nw.since_ret is not None else ""
        tag = "📰 Bought after news: " if nw.events else "News in the 10 days before the buy: "
        L.append(tag + _e(what) + before + after)
    priced = [b for b in trig.buyers if b.price]                   # what the insiders in THIS alert paid
    if s and priced:
        bp = sum(b.usd for b in priced) / max(sum(b.shares for b in priced), 1)
        L.append(f"Price now ${s.price:,.2f} ({s.price / bp - 1:+.1%} vs average insider price ${bp:,.2f})")
        if abs(s.price / bp - 1) > 0.5:
            L.append("⚠️ Price differs from the insider purchase price by more than 50%: "
                     "possible split or data error. Check before using the levels.")
    if rep.issuer_type != "fund_or_trust":
        # 2 - the company
        when = []
        if f and f.fy_end:
            when.append(f"FY ending {f.fy_end}")
        if f and f.bs_date and f.bs_date != f.fy_end:
            when.append(f"balance sheet {f.bs_date}")
        if f and f.ttm_end and f.ttm_end != f.fy_end:
            when.append(f"profit for the 12 months to {f.ttm_end}")
        L.append("\n<b>2 · Company</b>" + (f" ({'; '.join(when)})" if when else ""))
        if f and rep.changes:
            L.append(f"⚠️ <b>STALE</b>: since the {f.bs_date} balance sheet: {_e(describe_changes(rep.changes))}. "
                     "Debt, equity and P/B below don't include these yet.")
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
            if f.ni_ttm is not None and f.ttm_end != f.fy_end:
                extra.append(f"profit last 12 months {usd(f.ni_ttm)}")
            if extra:
                line = "; ".join(extra)
                L.append(line[:1].upper() + line[1:])
            if f.dividend_cut:
                old, new, end = f.dividend_cut
                L.append(f"⚠️ Dividend cut: ${new:,.2f} a quarter (to {end}) vs ${old:,.2f} within the past year")
        else:
            L.append("No financial statements found on file.")
        if rep.guidance:
            L.append(f"⚠️ Guidance withdrawn or lowered ({rep.guidance[0]}): “{_e(rep.guidance[1][:160])}”")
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
            if rep.sector_broad:
                L.append(sector_line(s, rep.sector_broad, prefix="Broad sector"))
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
                         "P/E latest qtr x4": "P/E (latest quarter x4)", "P/FFO": "P/FFO (est., last 12m)",
                         "P/B": "P/B (STALE)" if rep.changes else "P/B"}
                L.append("Valuation: " + ", ".join(f"{names.get(k, k)} {v:.1f}" for k, v in rep.valuation.items()))
                if "P/E latest qtr x4" in rep.valuation:
                    L.append("Share count changed a lot this year (merger or offering?), so the latest-quarter run rate "
                             "is shown first; the 12-month P/E mixes old and new share counts")
                if "P/FFO" in rep.valuation:
                    L.append("REIT: valued on funds from operations (profit + property depreciation - property-sale "
                             "gains), estimated from SEC data")
            if f and f.gains_ttm and f.ni_ttm and f.ni_ttm > 0 and f.gains_ttm > 0.25 * f.ni_ttm:
                L.append(f"⚠️ 12-month profit includes {usd(f.gains_ttm)} of property-sale gains "
                         f"({f.gains_ttm / f.ni_ttm:.0%} of it): a P/E would flatter the company")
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

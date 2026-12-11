"""One bottom line for a report: a checklist summary plus the handful of checks behind it.

The summary is a plain rule over the checks below, not a new score and not a prediction:
  RED FLAGS  any blocking problem (a red-flag filing that forces High risk, a fund or trust,
             no usable price, or a price that doesn't match the insiders' price)
  CLEAN      the insider buy is Moderate or High, company risk is Low or Moderate,
             and at most one of the other checks is a warning (entry price, trend, liquidity,
             volatility, timing vs company news, company changes since the last report)
  MIXED      everything else
A sector line (the stock's 1-month move vs its sector ETF) is shown and logged but not counted yet.
It is deliberately not called a buy signal: on 477 past alerts (Nov-Dec 2026) these labels did not
separate better from worse 1-7 day trades. Every analysis records the summary and checks in the
analysis log, so the rule can be measured on new alerts.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

OK, WARN, STOP, INFO = "ok", "warn", "stop", "info"     # INFO lines are shown and logged, never counted
ICON = {OK: "✅", WARN: "⚠️", STOP: "⛔", INFO: "ℹ️"}
VERDICT_ICON = {"CLEAN": "✅", "MIXED": "🟡", "RED FLAGS": "⛔"}

RAN_UP = 0.15            # price already this far above what the insiders paid: a warning
DATA_MISMATCH = 0.50     # this far from the insiders' price: likely a split or bad data
THIN_TRADING = 1_000_000  # average dollars traded a day below this: hard to get in and out quickly


@dataclass
class Check:
    name: str
    status: str          # ok / warn / stop
    text: str


@dataclass
class Verdict:
    call: str                                   # CLEAN / MIXED / RED FLAGS
    checks: list[Check] = field(default_factory=list)
    sector: str | None = None                   # with / worse / better (1-month move vs sector ETF)

    @property
    def counted(self) -> list[Check]:
        return [c for c in self.checks if c.status != INFO]

    @property
    def passed(self) -> int:
        return sum(c.status == OK for c in self.checks)

    def record(self) -> dict:
        return {"verdict": self.call, "checks_passed": self.passed, "checks_total": len(self.counted),
                "checks": {c.name: c.status for c in self.counted}, "vs_sector_1m": self.sector}


def _usd(x: float) -> str:
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(x) >= div:
            return f"${x / div:,.1f}{suf}".replace(".0" + suf, suf)
    return f"${x:,.0f}"


def insider_price(signal) -> float | None:
    priced = [b for b in signal.buyers if b.price]
    shares = sum(b.shares for b in priced)
    return sum(b.usd for b in priced) / shares if priced and shares > 0 else None


def short_name(form4_name: str) -> str:
    """'DONNELLY WILLIAM P' -> 'Donnelly W'."""
    toks = [t for t in (form4_name or "").replace(",", " ").split() if t.lower().strip(".") not in ("jr", "sr", "ii", "iii")]
    if not toks:
        return form4_name
    return toks[0].title() + (f" {toks[1][0].upper()}" if len(toks) > 1 else "")


def md(d: str) -> str:
    """'2026-11-18' -> '11/18'."""
    try:
        return f"{int(d[5:7])}/{int(d[8:10])}"
    except (ValueError, IndexError):
        return d


def top_buyer(rep):
    """(buyer, label) of the most senior buyer in the window (ties: the bigger buy)."""
    from .insiders import role_points
    roles = getattr(rep, "roles", {}) or {}
    best = None
    for b in rep.signal.buyers:
        pts, words = role_points(b.role, getattr(roles.get(b.name), "chair", ""))
        key = (pts, "CEO" in words, "chair" in words, b.usd)
        if best is None or key > best[0]:
            best = (key, b, words)
    return (best[1], best[2]) if best else (None, "")


def news_hit(nc):
    """The news a buy came after: a CEO/CFO exit first, else deal-type news. (date, label) or None."""
    from .context import key_exit
    hit = [(d, w) for d, w in nc.events if key_exit(w)] or \
          [(d, w) for d, w in nc.events if nc.deal_news and not w.startswith(("New ", "Director ", "earnings", "investor update"))]
    return hit[0] if hit else None


def timing_flags(rep) -> list[str]:
    """Insiders who bought soon after deal news / a CEO-CFO exit, or after the stock had already run up.
    Insiders reacting to the same news are grouped: 'Fitzgerald, Hawkins +2 1-3d after deal signed 12/1'."""
    news: dict[tuple, list] = {}
    runs = []
    for b, first, nc in getattr(rep, "timing", None) or []:
        hit = news_hit(nc)
        if hit:
            try:
                days = (date.fromisoformat(first) - date.fromisoformat(hit[0])).days
            except ValueError:
                days = None
            news.setdefault(hit, []).append((short_name(b.name), days))
        if nc.prior_ret is not None and nc.prior_ret >= 0.08:
            runs.append((short_name(b.name), nc.prior_ret))
    out = []
    names = lambda xs: ", ".join(xs[:2]) + (f" +{len(xs) - 2}" if len(xs) > 2 else "")
    for (d, w), who in news.items():
        ds = sorted(x for _, x in who if x is not None)
        span = (f"{ds[0]}d" if ds[0] == ds[-1] else f"{ds[0]}-{ds[-1]}d") if ds else ""
        out.append(f"{names([n for n, _ in who])} {span} after {w} ({md(d)})".replace("  ", " "))
    if runs:
        lo, hi = min(r for _, r in runs), max(r for _, r in runs)
        rng = f"{lo:+.0%}" if round(lo, 2) == round(hi, 2) else f"{lo:+.0%} to {hi:+.0%}"
        who = "all" if len(runs) == len(getattr(rep, "timing", [])) and len(runs) > 1 else names([n for n, _ in runs])
        out.append(f"Px {rng} in 5d before ({who})")
    return out


def decide(rep) -> Verdict:
    sig, s, r, lv = rep.signal, rep.stats, rep.risk, rep.levels
    checks: list[Check] = []
    how = None

    # 1. the insider buy
    if rep.conviction:
        score, band, _ = rep.conviction
        word = {"High": "Strong", "Moderate": "Moderate", "Low": "Weak"}[band]
        checks.append(Check("Insider buy", OK if band != "Low" else WARN, f"{word} ({score}/100)"))
    else:
        checks.append(Check("Insider buy", WARN, "no buyer details to score"))

    # 2. the company
    if rep.issuer_type == "fund_or_trust":
        checks.append(Check("Company risk", STOP, "a fund or trust, not an operating company"))
    elif r is None:
        checks.append(Check("Company risk", WARN, "not assessed"))
    elif r.overrides:
        checks.append(Check("Company risk", STOP, "red-flag filing: " + r.overrides[0]))
    elif r.incomplete:
        checks.append(Check("Company risk", WARN, f"incomplete data ({r.score}/100 from what was found)"))
    elif r.band in ("Low", "Moderate"):
        checks.append(Check("Company risk", OK, f"{r.band} ({r.score}/100)"))
    else:
        top = f": {r.flags[0][1]}" if r.flags else ""
        checks.append(Check("Company risk", WARN, f"{r.band} ({r.score}/100){top}"[:140]))

    if rep.issuer_type != "fund_or_trust":
        # 3. the price you'd pay vs the insiders' price
        w = getattr(rep, "window", None)
        bp = insider_price(w.alert if w is not None and w.alert is not None else sig)   # the buys in this alert
        if s is None:
            checks.append(Check("Entry price", STOP, "no usable price data"))
        elif bp:
            d = s.price / bp - 1
            if abs(d) > DATA_MISMATCH:
                checks.append(Check("Entry price", STOP, f"{d:+.0%} vs insiders' ${bp:,.2f}: possible split or bad data"))
            else:
                # also vs the most senior buyer's own price: a blend can hide that they paid much less
                tb, words = top_buyer(rep) if getattr(rep, "roles", None) is not None else (None, "")
                td = s.price / tb.price - 1 if tb is not None and tb.price else None
                top_txt = f"; {td:+.0%} vs {words.replace('the ', '')}'s ${tb.price:,.2f}" if td is not None and len(sig.buyers) > 1 else ""
                if d > RAN_UP or (td is not None and td > RAN_UP):
                    checks.append(Check("Entry price", WARN, f"Px {d:+.0%} vs insiders' ${bp:,.2f}{top_txt}"))
                else:
                    where = "below" if d < 0 else "above"
                    checks.append(Check("Entry price", OK, f"{abs(d):.0%} {where} what insiders paid (${bp:,.2f}){top_txt}"))

        if s is not None:
            # 4. short-term trend
            if s.sma50:
                up = s.price > s.sma50
                checks.append(Check("Trend", OK if up else WARN,
                                    ("above" if up else "below") + " its 50-day average"))
            # 5. can you get in and out quickly
            thin = s.avg_dollar_vol < THIN_TRADING
            checks.append(Check("Liquidity", WARN if thin else OK,
                                f"trades about {_usd(s.avg_dollar_vol)} a day" + (" (thin)" if thin else "")))
            # 6. does a normal stop fit your max loss
            if lv:
                checks.append(Check("Volatility", WARN if lv.too_volatile else OK,
                                    f"normal stop is {lv.stop_pct:.0%}"
                                    + (", wider than your max loss" if lv.too_volatile else "")))

    if rep.issuer_type != "fund_or_trust":
        # 7. timing: did the insiders buy after company news the market had already reacted to?
        news = getattr(rep, "news", None)
        if getattr(rep, "timing", None):
            flags = timing_flags(rep)
            checks.append(Check("Timing", WARN, "; ".join(flags)) if flags else
                          Check("Timing", OK, "no deal news, CEO/CFO exit or run-up before any insider's buy"))
        elif news is not None:
            move = f"; stock {news.prior_ret:+.0%} in the 5 trading days before" if news.prior_ret is not None else ""
            if news.events:
                what = ", ".join(f"{w} ({d})" for d, w in news.events[:2])
                ran = news.prior_ret is not None and news.prior_ret >= 0.08
                if news.deal_news or ran:
                    checks.append(Check("Timing", WARN, f"bought after news: {what}{move}"))
                else:
                    checks.append(Check("Timing", OK, f"bought after {what} (a normal trading window){move}"))
            else:
                checks.append(Check("Timing", OK, f"no company news in the 10 days before the buy{move}"))
        listing = getattr(rep, "listing", None) or []
        if listing:
            checks.append(Check("Listing", WARN, "; ".join(listing)))
        # 8. company in transition: deals or new debt since the balance sheet, dividend cut, guidance cut
        found = []
        f = getattr(rep, "fundamentals", None)
        changes = getattr(rep, "changes", None) or []
        if changes:
            kinds = sorted({w for _, w in changes})
            found.append(f"{' and '.join(kinds)} since the {f.bs_date} balance sheet (STALE)")
        if f is not None and getattr(f, "dividend_cut", None):
            old, new, _ = f.dividend_cut
            found.append(f"dividend cut ${old:,.2f} → ${new:,.2f}/qtr")
        if getattr(rep, "guidance", None):
            found.append(f"guidance withdrawn or lowered ({rep.guidance[0]})")
        if getattr(rep, "related", None):
            found.append(f"related-party deal ({rep.related[0][0]})")
        cov = getattr(f, "coverage_ttm", None) if f is not None else None
        if getattr(rep, "yield_stock", False) and cov is not None and cov < 1.0:
            found.append(f"payout coverage {cov:.2f}x")
        if r is not None and any("more stock issuance likely" in t for _, t in r.flags):
            found.append("shelf + new debt: dilution risk")
        if f is not None or found:
            checks.append(Check("Company changes", WARN if found else OK,
                                "; ".join(found) if found else "no deals, new debt, dividend cut or guidance cut since the last report"))

    # 9. sector: shown for context and logged so it can be tested; not part of the call yet
    if s is not None and getattr(rep, "sector", None):
        from .sector import compare
        etf, label, e = rep.sector
        how = compare(s.ret_1m, e.ret_1m, getattr(s, "ret_3m", None), getattr(e, "ret_3m", None))
        if how:
            note = {"with": "moving with its sector", "worse": "falling behind its sector",
                    "better": "beating its sector", "mixed": "mixed vs its sector"}[how]
            checks.append(Check("Sector", INFO, f"1m {s.ret_1m:+.0%} vs {label} ({etf}) {e.ret_1m:+.0%}: {note}"))

    if any(c.status == STOP for c in checks):
        call = "RED FLAGS"
    else:
        core_ok = checks[0].status == OK and checks[1].status == OK
        other_warns = sum(c.status == WARN for c in checks[2:])
        call = "CLEAN" if core_ok and other_warns <= 1 else "MIXED"
    return Verdict(call, checks, how)


def format_verdict(v: Verdict, esc=lambda t: t) -> list[str]:
    lines = [f"{VERDICT_ICON[v.call]} <b>Checklist: {v.call}</b> ({v.passed} of {len(v.counted)} pass)"]
    lines += [f"{ICON[c.status]} {c.name}: {esc(c.text)}" for c in v.checks]
    lines.append("<i>Summary of the details below. On past alerts it did not predict 1-7 day moves; being tracked. Not advice.</i>")
    return lines

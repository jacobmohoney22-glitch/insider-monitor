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
            elif d > RAN_UP:
                checks.append(Check("Entry price", WARN, f"already {d:.0%} above what insiders paid (${bp:,.2f})"))
            else:
                where = "below" if d < 0 else "above"
                checks.append(Check("Entry price", OK, f"{abs(d):.0%} {where} what insiders paid (${bp:,.2f})"))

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
        if news is not None:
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
        if r is not None and any("more stock issuance likely" in t for _, t in r.flags):
            found.append("shelf + new debt: dilution risk")
        if f is not None or found:
            checks.append(Check("Company changes", WARN if found else OK,
                                "; ".join(found) if found else "no deals, new debt, dividend cut or guidance cut since the last report"))

    # 9. sector: shown for context and logged so it can be tested; not part of the call yet
    if s is not None and getattr(rep, "sector", None):
        from .sector import compare
        etf, label, e = rep.sector
        how = compare(s.ret_1m, e.ret_1m)
        if how:
            note = {"with": "moving with its sector", "worse": "falling behind its sector",
                    "better": "beating its sector"}[how]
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

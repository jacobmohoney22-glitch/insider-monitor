from __future__ import annotations

import re
from dataclasses import dataclass, field

from .events import Event
from .fundamentals import Fundamentals
from .indicators import StockStats
from .insiders import HistoryStats


@dataclass
class RiskResult:
    score: int
    band: str                                 # Low / Moderate / Elevated / High, or "Incomplete"
    flags: list[tuple[int, str]] = field(default_factory=list)      # (points, explanation), biggest first
    overrides: list[str] = field(default_factory=list)              # events that force the band to High
    missing: list[str] = field(default_factory=list)                # inputs that could not be read

    @property
    def incomplete(self) -> bool:
        return self.band == "Incomplete"


def risk_band(score: int) -> str:
    return "Low" if score < 20 else ("Moderate" if score < 40 else ("Elevated" if score < 60 else "High"))


def volatility_band(vol_ann: float | None) -> str:
    """Shown next to the risk score, not added into it (the stop distance already reflects it)."""
    if vol_ann is None:
        return "n/a"
    return "Low" if vol_ann < 0.35 else ("Moderate" if vol_ann < 0.55 else ("High" if vol_ann < 0.80 else "Very high"))


def _price_damage(s: StockStats) -> tuple[int, str] | None:
    """52-week-high distance, 1-year return, downtrend, 52-week low and drawdown all measure
    'the stock fell'. They are combined into ONE flag, capped at 10 points, so a fall is counted once."""
    pts, parts = 0, []
    if s.from_high < -0.50:
        pts, parts = pts + 6, parts + [f"{abs(s.from_high):.0%} below its 52-week high"]
    elif s.from_high < -0.35:
        pts, parts = pts + 4, parts + [f"{abs(s.from_high):.0%} below its 52-week high"]
    if s.ret_1y is not None and s.ret_1y < -0.30:
        pts, parts = pts + (3 if s.ret_1y < -0.50 else 2), parts + [f"down {abs(s.ret_1y):.0%} over the past year"]
    if s.sma50 and s.sma200 and s.price < s.sma200 and s.sma50 < s.sma200:
        pts, parts = pts + 2, parts + ["in a downtrend (below a falling 200-day average)"]
    if s.from_low < 0.10:
        pts, parts = pts + 2, parts + ["within 10% of its 52-week low"]
    if s.max_dd_1y < -0.40:
        pts, parts = pts + (2 if s.max_dd_1y < -0.60 else 1), parts + [f"fell {abs(s.max_dd_1y):.0%} peak-to-trough"]
    if not parts:
        return None
    return min(10, pts), "Price damage: " + ", ".join(parts)


def assess(f: Fundamentals | None, s: StockStats | None, events: list[Event],
           hist: HistoryStats | None, market_cap: float | None,
           financial: bool = False, missing=(), extra_flags=()) -> RiskResult:
    """Rule-based risk flags. Each flag adds points; the score is transparent, not a forecast.
    Missing inputs make the result 'Incomplete' instead of quietly looking safer.
    (Insider selling is handled in the signal score, so it is not counted again here.)"""
    flags: list[tuple[int, str]] = []

    def flag(p: int, text: str):
        flags.append((p, text))

    if s:
        dv = s.avg_dollar_vol
        for floor, p in ((250_000, 15), (1_000_000, 10), (5_000_000, 4)):
            if dv < floor:
                flag(p, f"Thinly traded: about ${dv:,.0f} changes hands per day")
                break
        pd = _price_damage(s)
        if pd:
            flag(*pd)
    if market_cap:
        for floor, p in ((50e6, 12), (300e6, 7), (2e9, 2)):
            if market_cap < floor:
                flag(p, f"Small company: market cap about ${market_cap / 1e6:,.0f}M")
                break
    if f:
        ni = f.ni_ttm if getattr(f, "ni_ttm", None) is not None else f.net_income
        hedge_loss = getattr(f, "hedge_unreal_ttm", None)
        hedge_driven = ni is not None and ni < 0 and hedge_loss is not None and hedge_loss < 0 and ni - hedge_loss >= 0
        def net_loss_flag():
            if hedge_driven:
                flag(0, f"Net loss is hedge-driven: unrealized hedge loss ${abs(hedge_loss) / 1e6:,.0f}M over 12 months")
            elif hedge_loss is not None and hedge_loss < 0 and abs(hedge_loss) >= 0.5 * abs(ni):
                flag(1, f"Net loss mostly from hedges: ${abs(hedge_loss) / 1e6:,.0f}M of ${abs(ni) / 1e6:,.0f}M is unrealized hedge losses")
            else:
                flag(3, "Reported a net loss")
        if not financial:
            ocf = f.ocf_ttm if getattr(f, "ocf_ttm", None) is not None else f.ocf      # latest 12 months, not last FY
            if ocf is not None and ocf < 0:
                flag(6 if (ni or 0) >= 0 else 10, "Operating cash flow is negative")
                liquid = f.liquid
                if liquid is not None and (f.revolver or 0) > 0:
                    liquid += f.revolver                       # undrawn credit line counts as available cash
                # big companies fund themselves through credit lines that are rarely tagged: skip the runway test
                if liquid is not None and not (market_cap and market_cap > 2e9):
                    runway = liquid / abs(ocf)
                    src = "Cash, short-term investments and undrawn credit" if f.revolver else "Cash and short-term investments"
                    if runway < 1:
                        flag(12, f"{src} cover only {runway * 12:.0f} months of current burn")
                    elif runway < 2:
                        flag(6, f"{src} cover about {runway:.1f} years of current burn")
            elif ni is not None and ni < 0:
                net_loss_flag()
            if f.equity is not None and f.equity <= 0 and (f.debt or 0) > 0:
                flag(8, "Shareholder equity is zero or negative while carrying debt")
            elif f.debt_to_equity is not None:
                if f.debt_to_equity > 3:
                    flag(10, f"Heavy debt: {f.debt_to_equity:.1f}x equity")
                elif f.debt_to_equity > 1.5:
                    flag(5, f"Notable debt: {f.debt_to_equity:.1f}x equity")
        else:
            # banks, lenders, insurers, REITs: leverage is measured as equity cushion vs total assets
            if ni is not None and ni < 0:
                net_loss_flag()
            eta = f.equity_to_assets
            if f.equity is not None and f.equity <= 0:
                flag(10, "Shareholder equity is zero or negative")
            elif eta is not None and eta < 0.04:
                flag(10, f"Very thin equity cushion: equity is {eta:.1%} of assets")
            elif eta is not None and eta < 0.08:
                flag(5, f"Thin equity cushion: equity is {eta:.1%} of assets")
        if f.share_growth is not None:
            if f.share_growth > 0.15:
                flag(8, f"Share count grew {f.share_growth:.0%} (dilution, or a merger: check)")
            elif f.share_growth > 0.05:
                flag(4, f"Share count grew {f.share_growth:.0%}")
        exh = " (excluding hedges)" if getattr(f, "rev_ex_hedge", False) else ""
        if f.rev_growth is not None and f.rev_growth < -0.10:
            flag(5, f"Revenue fell {abs(f.rev_growth):.0%} last fiscal year{exh}")
        if f.q_rev_yoy is not None and f.q_rev_yoy < -0.10:
            flag(4, f"Latest quarter revenue down {abs(f.q_rev_yoy):.0%} year over year{exh}")
    for e in events:          # an orderly CEO/CFO exit (left for another job) still adds some uncertainty
        if e.severity == "watch" and re.search(r"\b(CEO|CFO)\b.*\b(left|resigned|retiring)", e.label):
            flag(4, f"{e.label} ({e.date})")
            break
    reds = [e for e in events if e.severity == "red"]
    if reds:
        flag(min(24, 12 * len(reds)), "Red-flag filings: " + "; ".join(sorted({f"{e.label} ({e.date})" for e in reds})[:3]))
    if any(e.is_offering and e.severity == "watch" for e in events):
        if any(e.form in ("8-K 2.03", "8-K 3.02") for e in events):
            flag(8, "Shelf / offering on file plus recent new debt or share sales: more stock issuance likely (dilution)")
        else:
            flag(5, "Recent offering / shelf filing: possible new share issuance")
    for p, text in extra_flags:                     # deals since the balance sheet, dividend cut, guidance cut
        flag(p, text)
    score = min(100, sum(p for p, _ in flags))
    overrides = sorted({f"{e.label} ({e.date})" for e in events if e.override})
    missing = list(missing)
    band = "High" if overrides else ("Incomplete" if missing else risk_band(score))
    return RiskResult(score, band, sorted(flags, reverse=True), overrides, missing)

from __future__ import annotations

from dataclasses import dataclass, field

from .events import Event
from .fundamentals import Fundamentals
from .indicators import StockStats
from .insiders import HistoryStats


@dataclass
class RiskResult:
    score: int
    band: str
    flags: list[tuple[int, str]] = field(default_factory=list)      # (points, explanation)


def risk_band(score: int) -> str:
    return "Low" if score < 20 else ("Moderate" if score < 40 else ("Elevated" if score < 60 else "High"))


def assess(f: Fundamentals | None, s: StockStats | None, events: list[Event],
           hist: HistoryStats | None, market_cap: float | None,
           financial: bool = False) -> RiskResult:
    """Rule-based risk flags. Each flag adds points; the score is transparent, not a forecast."""
    flags: list[tuple[int, str]] = []

    def flag(p: int, text: str):
        flags.append((p, text))

    if s:
        dv = s.avg_dollar_vol
        for floor, p in ((250_000, 15), (1_000_000, 10), (5_000_000, 4)):
            if dv < floor:
                flag(p, f"Thinly traded: about ${dv:,.0f} changes hands per day")
                break
        if s.vol_ann is not None:
            if s.vol_ann > 0.80:
                flag(10, f"Very volatile: {s.vol_ann:.0%} annualised")
            elif s.vol_ann > 0.55:
                flag(6, f"Volatile: {s.vol_ann:.0%} annualised")
        if s.max_dd_1y < -0.60:
            flag(6, f"Fell {abs(s.max_dd_1y):.0%} peak-to-trough this year")
        elif s.max_dd_1y < -0.40:
            flag(3, f"Fell {abs(s.max_dd_1y):.0%} peak-to-trough this year")
        if s.sma50 and s.sma200 and s.price < s.sma200 and s.sma50 < s.sma200:
            flag(7, "Downtrend: price and 50-day average are both below the 200-day average")
        if s.from_low < 0.10:
            flag(5, "Trading within 10% of its 52-week low")
        if s.from_high < -0.50:
            flag(9, f"Price is {abs(s.from_high):.0%} below its 52-week high")
        elif s.from_high < -0.35:
            flag(6, f"Price is {abs(s.from_high):.0%} below its 52-week high")
        if s.ret_1y is not None:
            if s.ret_1y < -0.50:
                flag(8, f"Down {abs(s.ret_1y):.0%} over the past year")
            elif s.ret_1y < -0.30:
                flag(5, f"Down {abs(s.ret_1y):.0%} over the past year")
    if market_cap:
        for floor, p in ((50e6, 12), (300e6, 7), (2e9, 2)):
            if market_cap < floor:
                flag(p, f"Small company: market cap about ${market_cap / 1e6:,.0f}M")
                break
    if f:
        if f.ocf is not None and f.ocf < 0 and not financial:   # lenders/insurers: cash flow is not comparable
            flag(6 if (f.net_income or 0) >= 0 else 10, "Operating cash flow is negative")
            if f.cash and f.ocf:
                runway = f.cash / abs(f.ocf)
                if runway < 1:
                    flag(12, f"Cash covers only {runway * 12:.0f} months of current burn")
                elif runway < 2:
                    flag(6, f"Cash covers about {runway:.1f} years of current burn")
        elif f.net_income is not None and f.net_income < 0:
            flag(3, "Reported a net loss")
        if f.equity is not None and f.equity <= 0 and (f.debt or 0) > 0:
            flag(8, "Shareholder equity is zero or negative while carrying debt")
        elif f.debt_to_equity is not None and not financial:
            if f.debt_to_equity > 3:
                flag(10, f"Heavy debt: {f.debt_to_equity:.1f}x equity")
            elif f.debt_to_equity > 1.5:
                flag(5, f"Notable debt: {f.debt_to_equity:.1f}x equity")
        if f.share_growth is not None:
            if f.share_growth > 0.15:
                flag(8, f"Share count grew {f.share_growth:.0%} (dilution)")
            elif f.share_growth > 0.05:
                flag(4, f"Share count grew {f.share_growth:.0%}")
        if f.rev_growth is not None and f.rev_growth < -0.10:
            flag(5, f"Revenue fell {abs(f.rev_growth):.0%} last fiscal year")
        if f.q_rev_yoy is not None and f.q_rev_yoy < -0.10:
            flag(4, f"Latest quarter revenue down {abs(f.q_rev_yoy):.0%} year over year")
    reds = [e for e in events if e.severity == "red"]
    if reds:
        flag(min(24, 12 * len(reds)), "Red-flag filings: " + "; ".join(sorted({f"{e.label} ({e.date})" for e in reds})[:3]))
    if any(e.form.startswith(("424B", "S-1", "S-3")) and e.severity == "watch" for e in events):
        flag(5, "Recent offering / shelf filing: possible new share issuance")
    if hist and hist.sell_usd_90d > 2 * max(hist.buy_usd_90d, 1.0) and hist.sell_usd_90d > 250_000:
        flag(5, f"Insiders sold ${hist.sell_usd_90d:,.0f} in the last 90 days")
    score = min(100, sum(p for p, _ in flags))
    return RiskResult(score, risk_band(score), sorted(flags, reverse=True))

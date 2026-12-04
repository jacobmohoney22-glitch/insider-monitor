from __future__ import annotations

from dataclasses import dataclass
from math import log, sqrt

from .models import Bar


def sma(vals: list[float], n: int):
    return sum(vals[-n:]) / n if len(vals) >= n else None


def rsi(closes: list[float], n: int = 14):
    if len(closes) < n + 1:
        return None
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gains, losses = gains + max(d, 0), losses + max(-d, 0)
    ag, al = gains / n, losses / n
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def atr(bars: list[Bar], n: int = 14):
    """Wilder's average true range: the stock's typical daily price swing in dollars."""
    if len(bars) < n + 1:
        return None
    trs = [max(b.high - b.low, abs(b.high - p.close), abs(b.low - p.close))
           for p, b in zip(bars, bars[1:])]
    a = sum(trs[:n]) / n
    for tr in trs[n:]:
        a = (a * (n - 1) + tr) / n
    return a


def ret(closes: list[float], days: int):
    return closes[-1] / closes[-1 - days] - 1 if len(closes) > days else None


def annual_vol(closes: list[float], n: int = 90):
    c = closes[-(n + 1):]
    if len(c) < 20:
        return None
    r = [log(b / a) for a, b in zip(c, c[1:]) if a > 0 and b > 0]
    m = sum(r) / len(r)
    return sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1)) * sqrt(252)


def max_drawdown(closes: list[float]):
    peak, worst = closes[0], 0.0
    for c in closes:
        peak = max(peak, c)
        worst = min(worst, c / peak - 1)
    return worst


@dataclass
class StockStats:
    price: float
    price_date: str
    ret_1m: float | None
    ret_3m: float | None
    ret_6m: float | None
    ret_1y: float | None
    hi52: float
    lo52: float
    from_high: float
    from_low: float
    sma20: float | None
    sma50: float | None
    sma200: float | None
    rsi14: float | None
    atr14: float | None
    vol_ann: float | None
    avg_dollar_vol: float
    max_dd_1y: float
    low20: float
    big_move: float = 0.0               # largest one-day close-to-close move in the last year
    big_move_date: str = ""
    range_from_closes: bool = False     # True when an intraday spike looked like a bad tick and closes were used

    @property
    def daily_vol(self):
        return self.vol_ann / sqrt(252) if self.vol_ann is not None else None


def compute_stats(bars: list[Bar]) -> StockStats | None:
    if len(bars) < 30:
        return None
    closes = [b.close for b in bars]
    last = bars[-1]
    yr = bars[-252:]
    hi, lo = max(b.high for b in yr), min(b.low for b in yr)
    hi_c, lo_c = max(b.close for b in yr), min(b.close for b in yr)
    from_closes = False
    if hi > 1.25 * hi_c or lo < 0.8 * lo_c:     # an intraday print far outside every close: likely a bad tick
        hi, lo, from_closes = hi_c, lo_c, True
    moves = [(abs(b.close / a.close - 1), b.date) for a, b in zip(yr, yr[1:]) if a.close > 0]
    big, big_date = max(moves, default=(0.0, ""))
    dv = [b.close * b.volume for b in bars[-30:]]
    return StockStats(
        price=last.close, price_date=last.date,
        ret_1m=ret(closes, 21), ret_3m=ret(closes, 63), ret_6m=ret(closes, 126), ret_1y=ret(closes, 252),
        hi52=hi, lo52=lo, from_high=last.close / hi - 1, from_low=last.close / lo - 1,
        sma20=sma(closes, 20), sma50=sma(closes, 50), sma200=sma(closes, 200),
        rsi14=rsi(closes), atr14=atr(bars), vol_ann=annual_vol(closes),
        avg_dollar_vol=sum(dv) / len(dv), max_dd_1y=max_drawdown([b.close for b in yr]),
        low20=min(b.low for b in bars[-20:]), big_move=big, big_move_date=big_date, range_from_closes=from_closes)

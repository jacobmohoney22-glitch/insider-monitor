"""Which ETF to compare a stock with, from its SEC industry code (SIC).

The comparison answers one question: is the stock moving on its own, or with its whole sector?
Ranges are checked in order, so the narrow industry ETFs come before the broad sector funds.
"""
from __future__ import annotations

# (low SIC, high SIC, ETF, plain-English label)
RANGES: list[tuple[int, int, str, str]] = [
    (6020, 6036, "KRE", "regional banks"),
    (6770, 6770, "", ""),                                   # blank-check SPACs: nothing to compare
    (6798, 6798, "XLRE", "real estate"),
    (6500, 6553, "XLRE", "real estate"),
    (6000, 6799, "XLF", "financials"),
    (2833, 2836, "XBI", "biotech"),
    (3674, 3674, "SMH", "semiconductors"),
    (3570, 3579, "XLK", "technology"),
    (3660, 3679, "XLK", "technology"),
    (7370, 7379, "XLK", "technology"),
    (3820, 3829, "XLK", "technology"),
    (3840, 3851, "XLV", "health care"),
    (8000, 8099, "XLV", "health care"),
    (5047, 5047, "XLV", "health care"),
    (5122, 5122, "XLV", "health care"),
    (1311, 1389, "XLE", "energy"),
    (2911, 2999, "XLE", "energy"),
    (4610, 4619, "XLE", "energy"),
    (4920, 4925, "XLE", "energy"),
    (4900, 4991, "XLU", "utilities"),
    (4800, 4899, "XLC", "communication services"),
    (2710, 2749, "XLC", "communication services"),
    (7810, 7819, "XLC", "communication services"),
    (1000, 1499, "XME", "metals and mining"),
    (3300, 3399, "XME", "metals and mining"),
    (2800, 2899, "XLB", "materials"),
    (2600, 2699, "XLB", "materials"),
    (3200, 3299, "XLB", "materials"),
    (2000, 2199, "XLP", "consumer staples"),
    (5400, 5499, "XLP", "consumer staples"),
    (5140, 5149, "XLP", "consumer staples"),
    (3711, 3711, "XLY", "consumer discretionary"),
    (3720, 3729, "XLI", "industrials"),
    (1500, 1799, "XLI", "industrials"),
    (3400, 3599, "XLI", "industrials"),
    (3600, 3659, "XLI", "industrials"),
    (3700, 3799, "XLI", "industrials"),
    (3800, 3899, "XLI", "industrials"),
    (4000, 4799, "XLI", "industrials"),
    (5000, 5199, "XLI", "industrials"),
    (8700, 8748, "XLI", "industrials"),
    (2200, 2399, "XLY", "consumer discretionary"),
    (2500, 2599, "XLY", "consumer discretionary"),
    (3900, 3999, "XLY", "consumer discretionary"),
    (5200, 5999, "XLY", "consumer discretionary"),
    (7000, 7099, "XLY", "consumer discretionary"),
    (7900, 7999, "XLY", "consumer discretionary"),
]

IN_LINE = 0.05     # within 5 percentage points of the sector over a month counts as "with the sector"


def sector_for(sic: str) -> tuple[str, str] | None:
    if not str(sic).isdigit():
        return None
    n = int(sic)
    for lo, hi, etf, label in RANGES:
        if lo <= n <= hi:
            return (etf, label) if etf else None
    return None


def compare(stock_ret: float | None, sector_ret: float | None) -> str | None:
    """'with' / 'worse' / 'better' over the same period, or None when either is unknown."""
    if stock_ret is None or sector_ret is None:
        return None
    d = stock_ret - sector_ret
    return "with" if abs(d) <= IN_LINE else ("worse" if d < 0 else "better")

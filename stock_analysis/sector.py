"""Which ETF (or peer group) to compare a stock with, from its SEC industry code (SIC).

sub_industry() gives the closest benchmark (an industry ETF, or a REIT peer group); sector_for() gives
the broad sector SPDR fund, shown as a second line.

The comparison answers one question: is the stock moving on its own, or with its whole sector?
Ranges are checked in order, so the narrow industry ETFs come before the broad sector funds.
"""
from __future__ import annotations

# (low SIC, high SIC, ETF, plain-English label)
RANGES: list[tuple[int, int, str, str]] = [
    (6770, 6770, "", ""),                                   # blank-check SPACs: nothing to compare
    (6798, 6798, "XLRE", "real estate"),
    (6500, 6553, "XLRE", "real estate"),
    (6000, 6799, "XLF", "financials"),
    (2833, 2836, "XLV", "health care"),
    (3674, 3674, "XLK", "technology"),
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

# Narrower benchmarks, checked before the broad sector fund. (low SIC, high SIC, ETF, label)
SUB_RANGES: list[tuple[int, int, str, str]] = [
    (6020, 6036, "KRE", "regional banks"),
    (6311, 6411, "KIE", "insurers"),
    (6211, 6211, "KCE", "brokers and capital markets"),
    (2833, 2836, "XBI", "biotech"),
    (3841, 3851, "IHI", "medical devices"),
    (3674, 3674, "SMH", "semiconductors"),
    (7370, 7379, "IGV", "software"),
    (1311, 1311, "XOP", "oil and gas producers"),
    (1381, 1389, "OIH", "oil services and drillers"),
    (1040, 1040, "GDX", "gold miners"),
    (3720, 3729, "ITA", "aerospace and defense"),
    (3760, 3769, "ITA", "aerospace and defense"),
    (1531, 1531, "ITB", "homebuilders"),
    (4512, 4522, "JETS", "airlines"),
    (5200, 5999, "XRT", "retailers"),
    (4011, 4799, "IYT", "transportation"),
]
# REITs all share SIC 6798, so the kind of property (read from the latest 10-Q/10-K) picks the peers.
# Equal-weighted baskets of large, liquid names; the company itself is left out.
REIT_PEERS: dict[str, tuple[str, list[str]]] = {
    "healthcare": ("healthcare REITs", ["WELL", "VTR", "OHI", "DOC", "SBRA", "CTRE", "NHI", "LTC"]),
    "industrial": ("industrial REITs", ["PLD", "REXR", "EGP", "FR", "STAG", "TRNO"]),
    "office": ("office REITs", ["BXP", "VNO", "SLG", "KRC", "CUZ", "HIW"]),
    "residential": ("apartment REITs", ["EQR", "AVB", "MAA", "CPT", "UDR", "ESS"]),
    "retail": ("retail REITs", ["SPG", "KIM", "REG", "FRT", "BRX", "MAC"]),
    "net lease": ("net-lease REITs", ["O", "NNN", "ADC", "EPRT", "WPC"]),
    "self-storage": ("self-storage REITs", ["PSA", "EXR", "CUBE"]),
    "lodging": ("hotel REITs", ["HST", "PK", "APLE", "RHP"]),
    "data center": ("data-center REITs", ["EQIX", "DLR"]),
}
MAX_PEERS = 6


def sub_industry(sic: str, reit_kind: str | None = None, ticker: str = "") -> tuple[str, str, list[str]] | None:
    """(name shown, label, symbols to average) for the closest benchmark, or None to use the sector fund.
    A single ETF is a one-symbol list; a REIT peer group is several."""
    if not str(sic).isdigit():
        return None
    n = int(sic)
    if n == 6798 and reit_kind:
        if reit_kind == "mortgage":
            return "REM", "mortgage REITs", ["REM"]
        if reit_kind in REIT_PEERS:
            label, syms = REIT_PEERS[reit_kind]
            syms = [s for s in syms if s != ticker.upper()][:MAX_PEERS]
            return "peers: " + ", ".join(syms), label, syms
    for lo, hi, etf, label in SUB_RANGES:
        if lo <= n <= hi:
            return etf, label, [etf]
    return None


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

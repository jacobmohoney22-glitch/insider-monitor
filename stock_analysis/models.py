from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Bar:
    date: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    adj: float | None = None        # close adjusted for dividends/distributions (total return), when the feed has it


@dataclass(frozen=True)
class Buyer:
    """One person in the signal that triggered the analysis."""
    name: str
    cik: str
    role: str
    shares: float
    price: float | None
    usd: float
    date: str
    rows: tuple = ()                # (date, shares, price) of each purchase row, when known


@dataclass
class Signal:
    ticker: str
    issuer_name: str = ""
    cik: str = ""
    kind: str = "manual"            # "cluster" | "large" | "manual"
    buyers: list[Buyer] = field(default_factory=list)

    @property
    def total_usd(self) -> float:
        return sum(b.usd for b in self.buyers)

    @property
    def first_date(self) -> str:
        return min((b.date for b in self.buyers), default="")

    @property
    def last_date(self) -> str:
        return max((b.date for b in self.buyers), default="")


@dataclass(frozen=True)
class InsiderTrade:
    owner: str
    owner_cik: str
    role: str
    is_officer: bool
    is_director: bool
    is_ten_pct: bool
    code: str                       # P buy, S sale, A grant, M exercise, F tax, G gift ...
    date: str
    shares: float
    price: float | None
    acquired: bool
    post_shares: float | None
    plan_10b5_1: bool
    accession: str
    holdings_after: float | None = None   # all ownership lines (direct + trusts/LLCs) of this security, after the filing
    filing_date: str = ""
    line: str = ""                  # ownership line: "D" or "I: <nature>" (holdings are tracked per line)
    security: str = ""              # security title, lower case

    @property
    def usd(self) -> float:
        return self.shares * (self.price or 0.0)

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

REV = ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
       "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet"]
NET_INCOME = ["NetIncomeLoss", "ProfitLoss"]
OP_INCOME = ["OperatingIncomeLoss"]
GROSS = ["GrossProfit"]
OCF = ["NetCashProvidedByUsedInOperatingActivities"]
CAPEX = ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"]
CASH = ["CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"]
ASSETS, LIAB = ["Assets"], ["Liabilities"]
EQUITY = ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"]
# Debt. "Total" tags already include the current portion, so they are never added to DEBT_CUR.
DEBT_TOTAL = ["LongTermDebt", "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
              "DebtAndCapitalLeaseObligations", "DebtLongtermAndShorttermCombinedAmount"]
DEBT_NC = ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"]
DEBT_CUR = ["LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent"]
SHORT_BORROW = ["ShortTermBorrowings", "CommercialPaper"]
SHORT_INV = ["ShortTermInvestments", "MarketableSecuritiesCurrent", "AvailableForSaleSecuritiesDebtSecuritiesCurrent"]
WASO = ["WeightedAverageNumberOfSharesOutstandingBasic", "WeightedAverageNumberOfDilutedSharesOutstanding"]


def _entries(facts: dict, tag: str, unit: str, taxonomy: str = "us-gaap") -> list[dict]:
    return (((facts.get("facts") or {}).get(taxonomy) or {}).get(tag) or {}).get("units", {}).get(unit, []) or []


def _days(a: str, b: str) -> int:
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def annual(facts: dict, tags: list[str], unit: str = "USD") -> list[dict]:
    """Fiscal-year values from 10-Ks, newest first. Companies switch tags, so take the tag
    whose newest year is most recent."""
    best: list[dict] = []
    for tag in tags:
        by_end: dict[str, dict] = {}
        for e in _entries(facts, tag, unit):
            if e.get("fp") != "FY" or not str(e.get("form", "")).startswith("10-K") or "start" not in e:
                continue
            if not 340 <= _days(e["start"], e["end"]) <= 390:
                continue
            cur = by_end.get(e["end"])
            if cur is None or e.get("filed", "") > cur.get("filed", ""):
                by_end[e["end"]] = e
        series = sorted(by_end.values(), key=lambda e: e["end"], reverse=True)
        if series and (not best or series[0]["end"] > best[0]["end"]):
            best = series
    return best


def instant(facts: dict, tags: list[str], unit: str = "USD") -> dict | None:
    """Most recent balance-sheet value (from a 10-K or 10-Q)."""
    best = None
    for tag in tags:
        cand = [e for e in _entries(facts, tag, unit)
                if "start" not in e and str(e.get("form", "")).startswith(("10-K", "10-Q"))]
        if not cand:
            continue
        end = max(e["end"] for e in cand)
        e = max((x for x in cand if x["end"] == end), key=lambda x: x.get("filed", ""))
        if best is None or e["end"] > best["end"]:
            best = e
    return best


def instant_at(facts: dict, tags: list[str], end: str, unit: str = "USD") -> float | None:
    """Value of the first tag that has a balance-sheet figure on exactly this date."""
    for tag in tags:
        cand = [e for e in _entries(facts, tag, unit)
                if "start" not in e and e.get("end") == end and str(e.get("form", "")).startswith(("10-K", "10-Q"))]
        if cand:
            return float(max(cand, key=lambda x: x.get("filed", ""))["val"])
    return None


def total_debt(facts: dict, end: str | None) -> float | None:
    """Borrowings on the latest balance-sheet date. Uses a total tag if there is one,
    otherwise non-current + current portion; adds short-term borrowings and commercial paper.
    Only figures dated `end` are used, so stale tags a company stopped using are ignored."""
    if not end:
        return None
    total = instant_at(facts, DEBT_TOTAL, end)
    if total is None:
        nc, cur = instant_at(facts, DEBT_NC, end), instant_at(facts, DEBT_CUR, end)
        if nc is None and cur is None:
            total = None
        else:
            total = (nc or 0.0) + (cur or 0.0)
    short = [v for v in (instant_at(facts, [t], end) for t in SHORT_BORROW) if v is not None]
    if total is None and not short:
        return None
    return (total or 0.0) + sum(short)


def quarter_yoy(facts: dict, tags: list[str]) -> tuple[str, float] | None:
    """Latest standalone-quarter revenue vs the same quarter a year earlier."""
    for tag in tags:
        by_end: dict[str, dict] = {}
        for e in _entries(facts, tag, "USD"):
            if "start" in e and str(e.get("form", "")).startswith("10-Q") and 80 <= _days(e["start"], e["end"]) <= 100:
                cur = by_end.get(e["end"])
                if cur is None or e.get("filed", "") > cur.get("filed", ""):
                    by_end[e["end"]] = e
        if not by_end:
            continue
        latest = by_end[max(by_end)]
        for end, e in by_end.items():
            if abs(_days(end, latest["end"]) - 365) <= 20 and e["val"] > 0:
                return latest["end"], latest["val"] / e["val"] - 1
    return None


def _share_points(facts: dict) -> list[dict]:
    es = _entries(facts, "EntityCommonStockSharesOutstanding", "shares", "dei")
    if not es:
        es = [e for e in _entries(facts, "CommonStockSharesOutstanding", "shares")
              if "start" not in e and str(e.get("form", "")).startswith(("10-K", "10-Q"))]
    return [e for e in es if e.get("val")]


def _shares(facts: dict) -> tuple[float, str] | None:
    es = _share_points(facts)
    if not es:
        return None
    e = max(es, key=lambda x: (x["end"], x.get("filed", "")))
    return float(e["val"]), e["end"]


def shares_year_ago(facts: dict, latest_end: str) -> float | None:
    """Shares outstanding about a year before `latest_end` (from an earlier filing's cover page).
    Catches mergers and offerings in the current year, which fiscal-year averages miss."""
    best = None
    for e in _share_points(facts):
        gap = _days(e["end"], latest_end)
        if 330 <= gap <= 400 and (best is None or abs(gap - 365) < abs(_days(best["end"], latest_end) - 365)):
            best = e
    return float(best["val"]) if best else None


def ttm(facts: dict, tags: list[str]) -> tuple[float, str] | None:
    """Last-12-months total: latest fiscal year + this year's year-to-date - last year's year-to-date.
    Falls back to the latest fiscal year when no newer 10-Q is on file."""
    fy = annual(facts, tags)
    if not fy:
        return None
    base = fy[0]
    for tag in tags:
        ytd = [e for e in _entries(facts, tag, "USD")
               if "start" in e and str(e.get("form", "")).startswith("10-Q") and e["end"] > base["end"]
               and 0 < _days(base["end"], e["start"]) <= 10]
        if not ytd:
            continue
        cur = max(ytd, key=lambda e: (e["end"], e.get("filed", "")))
        span = _days(cur["start"], cur["end"])
        prior = [e for e in _entries(facts, tag, "USD")
                 if "start" in e and abs(_days(e["end"], cur["end"]) - 365) <= 20
                 and abs(_days(e["start"], e["end"]) - span) <= 15]
        if prior:
            p = max(prior, key=lambda e: e.get("filed", ""))
            return float(base["val"]) + float(cur["val"]) - float(p["val"]), cur["end"]
    return float(base["val"]), base["end"]


def latest_quarter(facts: dict, tags: list[str]) -> tuple[float, str] | None:
    """Most recent standalone 3-month figure from a 10-Q."""
    for tag in tags:
        qs = [e for e in _entries(facts, tag, "USD")
              if "start" in e and str(e.get("form", "")).startswith("10-Q") and 80 <= _days(e["start"], e["end"]) <= 100]
        if qs:
            e = max(qs, key=lambda e: (e["end"], e.get("filed", "")))
            return float(e["val"]), e["end"]
    return None


@dataclass
class Fundamentals:
    entity: str = ""
    fy_end: str | None = None
    revenue: float | None = None
    revenue_prev: float | None = None
    net_income: float | None = None
    net_income_prev: float | None = None
    op_income: float | None = None
    gross_profit: float | None = None
    ocf: float | None = None
    capex: float | None = None
    cash: float | None = None
    short_inv: float | None = None          # short-term investments / marketable securities
    debt: float | None = None
    assets: float | None = None
    liabilities: float | None = None
    equity: float | None = None
    bs_date: str | None = None
    shares: float | None = None
    shares_date: str | None = None
    share_growth: float | None = None
    q_end: str | None = None
    q_rev_yoy: float | None = None
    ni_ttm: float | None = None             # net income, last 12 months
    ttm_end: str | None = None
    ni_q: float | None = None               # net income, latest quarter
    ni_q_end: str | None = None

    @property
    def rev_growth(self):
        return self.revenue / self.revenue_prev - 1 if self.revenue and self.revenue_prev and self.revenue_prev > 0 else None

    @property
    def net_margin(self):
        return self.net_income / self.revenue if self.revenue and self.net_income is not None else None

    @property
    def op_margin(self):
        return self.op_income / self.revenue if self.revenue and self.op_income is not None else None

    @property
    def fcf(self):
        return self.ocf - abs(self.capex) if self.ocf is not None and self.capex is not None else None

    @property
    def liquid(self):
        """Cash plus short-term investments (what a biotech actually has to spend)."""
        return (self.cash or 0.0) + (self.short_inv or 0.0) if self.cash is not None or self.short_inv is not None else None

    @property
    def equity_to_assets(self):
        return self.equity / self.assets if self.equity is not None and self.assets else None

    @property
    def debt_to_equity(self):
        return self.debt / self.equity if self.debt is not None and self.equity and self.equity > 0 else None

    @property
    def net_debt(self):
        return self.debt - (self.liquid or 0.0) if self.debt is not None else None


def extract_fundamentals(facts: dict | None) -> Fundamentals | None:
    if not facts:
        return None
    f = Fundamentals(entity=facts.get("entityName", ""))
    val = lambda s, i=0: float(s[i]["val"]) if len(s) > i else None
    rev, ni = annual(facts, REV), annual(facts, NET_INCOME)
    f.revenue, f.revenue_prev, f.net_income, f.net_income_prev = val(rev), val(rev, 1), val(ni), val(ni, 1)
    f.fy_end = (rev or ni or [{}])[0].get("end")
    for attr, tags in (("op_income", OP_INCOME), ("gross_profit", GROSS), ("ocf", OCF), ("capex", CAPEX)):
        f.__dict__[attr] = val(annual(facts, tags))
    for attr, tags in (("cash", CASH), ("assets", ASSETS), ("liabilities", LIAB), ("equity", EQUITY)):
        e = instant(facts, tags)
        f.__dict__[attr] = float(e["val"]) if e else None
        if e and attr == "assets":
            f.bs_date = e["end"]
    bs_end = f.bs_date or (instant(facts, CASH) or {}).get("end")
    f.debt = total_debt(facts, bs_end)
    if f.debt is None:                       # debt not tagged on that date (e.g. only in the 10-K): use its own latest date
        latest = instant(facts, DEBT_TOTAL + DEBT_NC + DEBT_CUR + SHORT_BORROW)
        f.debt = total_debt(facts, latest["end"]) if latest else None
    if bs_end:
        f.short_inv = instant_at(facts, SHORT_INV, bs_end)
    sh = _shares(facts)
    if sh:
        f.shares, f.shares_date = sh
    ago = shares_year_ago(facts, f.shares_date) if f.shares_date else None
    if f.shares and ago:
        f.share_growth = f.shares / ago - 1
    else:
        w = annual(facts, WASO, "shares")
        if len(w) > 1 and w[1]["val"] > 0:
            f.share_growth = w[0]["val"] / w[1]["val"] - 1
    t = ttm(facts, NET_INCOME)
    if t:
        f.ni_ttm, f.ttm_end = t
    q = latest_quarter(facts, NET_INCOME)
    if q:
        f.ni_q, f.ni_q_end = q
    q = quarter_yoy(facts, REV)
    if q:
        f.q_end, f.q_rev_yoy = q
    if f.revenue is None and f.assets is None and f.net_income is None:
        return None
    return f

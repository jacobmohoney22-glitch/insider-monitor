from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

REV = ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
       "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet"]
NET_INCOME = ["NetIncomeLoss", "ProfitLoss"]
OP_INCOME = ["OperatingIncomeLoss"]
GROSS = ["GrossProfit"]
OCF = ["NetCashProvidedByUsedInOperatingActivities"]
CAPEX = ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets",
         "PaymentsToExploreAndDevelopOilAndGasProperties", "PaymentsToAcquireOilAndGasPropertyAndEquipment",
         "PaymentsToAcquireOilAndGasProperty"]
# cash paid out to holders (dividends / partnership distributions)
DIST_PAID = ["PaymentsOfDividends", "PaymentsOfDividendsCommonStock", "PaymentsOfCapitalDistribution",
             "DistributionMadeToLimitedPartnerCashDistributionsPaid", "PaymentsOfDistributionsToAffiliates",
             "PaymentsOfOrdinaryDividends"]
# per unit / per share, quarterly
DPU = ["CommonStockDividendsPerShareDeclared", "CommonStockDividendsPerShareCashPaid",
       "DistributionMadeToLimitedPartnerDistributionsPaidPerUnit", "DistributionMadeToLimitedPartnerDistributionsDeclaredPerUnit",
       "PartnersCapitalDistributionAmountPerShare", "DistributionMadeToLimitedLiabilityCompanyLLCMemberDistributionsPaidPerUnit"]
REVOLVER = ["LineOfCreditFacilityRemainingBorrowingCapacity", "LineOfCreditFacilityCurrentBorrowingCapacity"]
HEDGE_GL = ["DerivativeGainLossOnDerivativeNet", "GainLossOnDerivativeInstrumentsNetPretax"]
HEDGE_UNREAL = ["UnrealizedGainLossOnDerivatives", "DerivativeInstrumentsNotDesignatedAsHedgingInstrumentsGainLossNet"]
REV_EX_HEDGE = ["RevenueFromContractWithCustomerExcludingAssessedTax", "RevenueFromContractWithCustomerIncludingAssessedTax"]
CASH = ["CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"]
ASSETS, LIAB = ["Assets"], ["Liabilities"]
EQUITY = ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"]
# Debt. "Total" tags already include the current portion, so they are never added to DEBT_CUR.
DEBT_TOTAL = ["LongTermDebt", "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
              "DebtAndCapitalLeaseObligations", "DebtLongtermAndShorttermCombinedAmount"]
DEBT_NC = ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations", "LongTermLineOfCredit", "LineOfCredit"]
DEBT_CUR = ["LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent"]
SHORT_BORROW = ["ShortTermBorrowings", "CommercialPaper"]
SHORT_INV = ["ShortTermInvestments", "MarketableSecuritiesCurrent", "AvailableForSaleSecuritiesDebtSecuritiesCurrent"]
WASO = ["WeightedAverageNumberOfSharesOutstandingBasic", "WeightedAverageNumberOfDilutedSharesOutstanding"]
# for REIT funds from operations (FFO = profit + real-estate depreciation/amortization - property-sale gains + impairments)
DA = ["DepreciationDepletionAndAmortization", "DepreciationAndAmortization", "DepreciationAmortizationAndAccretionNet",
      "RealEstateDepreciationAndAmortization"]
DEP_ONLY = ["Depreciation"]
AMORT_ONLY = ["AdjustmentForAmortization", "AmortizationOfIntangibleAssets"]
PROPERTY_GAINS = ["GainLossOnSaleOfProperties", "GainsLossesOnSalesOfInvestmentRealEstate", "GainLossOnSaleOfRealEstateInvestmentProperty",
                  "GainLossOnDispositionOfAssets1", "GainLossOnSaleOfPropertyPlantEquipment", "GainLossOnDispositionOfAssets"]
RE_IMPAIR = ["ImpairmentOfRealEstate", "ImpairmentOfLongLivedAssetsHeldForUse", "ImpairmentOfLongLivedAssetsToBeDisposedOf",
             "AssetImpairmentCharges"]
DPS = ["CommonStockDividendsPerShareDeclared", "CommonStockDividendsPerShareCashPaid"]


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
                yoy = latest["val"] / e["val"] - 1
                return (latest["end"], yoy) if yoy > -0.95 else None     # ~-100%: a tag change, not real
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


def _ttm_one(facts: dict, tag: str) -> tuple[float, str] | None:
    fy = annual(facts, [tag])
    if not fy:
        # tag only used in 10-Qs so far (a company switched tags this year): best available is the
        # year-to-date figure of the latest 10-Q (it misses at most the last quarter of last year)
        q = [e for e in _entries(facts, tag, "USD") if "start" in e and str(e.get("form", "")).startswith("10-Q")
             and 80 <= _days(e["start"], e["end"]) <= 280]
        if not q:
            return None
        end = max(e["end"] for e in q)
        e = max((x for x in q if x["end"] == end), key=lambda x: (_days(x["start"], x["end"]), x.get("filed", "")))
        return float(e["val"]), e["end"]
    base = fy[0]
    ytd = [e for e in _entries(facts, tag, "USD")
           if "start" in e and str(e.get("form", "")).startswith("10-Q") and e["end"] > base["end"]
           and 0 < _days(base["end"], e["start"]) <= 10]
    if not ytd:
        return float(base["val"]), base["end"]
    cur = max(ytd, key=lambda e: (e["end"], e.get("filed", "")))
    span = _days(cur["start"], cur["end"])
    prior = [e for e in _entries(facts, tag, "USD")
             if "start" in e and abs(_days(e["end"], cur["end"]) - 365) <= 20
             and abs(_days(e["start"], e["end"]) - span) <= 15]
    if not prior:
        return float(base["val"]), base["end"]
    p = max(prior, key=lambda e: e.get("filed", ""))
    return float(base["val"]) + float(cur["val"]) - float(p["val"]), cur["end"]


def ttm(facts: dict, tags: list[str]) -> tuple[float, str] | None:
    """Last-12-months total: latest fiscal year + this year's year-to-date - last year's year-to-date,
    all from ONE tag (companies switch tags, e.g. NetIncomeLoss -> ProfitLoss; the freshest wins).
    Falls back to the latest fiscal year when no newer 10-Q is on file."""
    best = None
    for tag in tags:
        got = _ttm_one(facts, tag)
        if got and (best is None or got[1] > best[1]):
            best = got
    return best


def quarter_from_ytd(facts: dict, tags: list[str]) -> tuple[float, str] | None:
    """Latest standalone quarter: a tagged 3-month figure, or this year-to-date minus the previous one
    (cash-flow statements are only reported year-to-date)."""
    for tag in tags:
        es = [e for e in _entries(facts, tag, "USD") if "start" in e and str(e.get("form", "")).startswith(("10-Q", "10-K"))]
        if not es:
            continue
        end = max(e["end"] for e in es)
        q3 = [e for e in es if e["end"] == end and 80 <= _days(e["start"], e["end"]) <= 100]
        if q3:
            return float(max(q3, key=lambda e: e.get("filed", ""))["val"]), end
        cur = [e for e in es if e["end"] == end]
        if not cur:
            continue
        c = max(cur, key=lambda e: _days(e["start"], e["end"]))
        span = _days(c["start"], c["end"])
        if span < 80:
            continue
        prev = [e for e in es if e["start"] == c["start"] and 0 < _days(e["end"], c["end"]) <= 100]
        if prev:
            p = max(prev, key=lambda e: e["end"])
            return float(c["val"]) - float(p["val"]), end
    return None


def payout_series(facts: dict, n: int = 5) -> list[tuple[str, float]]:
    """Quarterly dividend / distribution per share or unit, oldest first (the last n quarters)."""
    for tag in DPU:
        qs: dict[str, float] = {}
        for e in _entries(facts, tag, "USD/shares"):
            span = _days(e["start"], e["end"]) if "start" in e else None
            if span is None or 80 <= span <= 100:
                qs[e["end"]] = float(e["val"])
        if qs:
            return sorted(qs.items())[-n:]
    return []


def dividend_cut(facts: dict, drop: float = 0.20) -> tuple[float, float, str] | None:
    """(old, new, quarter end) when the latest quarterly dividend per share is at least 20% below the
    highest of the four quarters before it."""
    for tag in DPS:
        qs: dict[str, float] = {}
        for e in _entries(facts, tag, "USD/shares"):
            if "start" in e and 80 <= _days(e["start"], e["end"]) <= 100:
                qs[e["end"]] = float(e["val"])
        ends = sorted(qs)
        if len(ends) < 2:
            continue
        last = ends[-1]
        before = [qs[x] for x in ends[:-1] if 0 < _days(x, last) <= 370]
        if before and max(before) > 0 and qs[last] <= (1 - drop) * max(before):
            return max(before), qs[last], last
        return None
    return None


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
    ffo_ttm: float | None = None            # REIT funds from operations, last 12 months (estimated)
    gains_ttm: float | None = None          # property-sale gains inside net income, last 12 months
    dividend_cut: tuple[float, float, str] | None = None   # (old, new quarterly dividend, quarter end)
    ocf_ttm: float | None = None
    capex_ttm: float | None = None
    ocf_q: float | None = None              # latest quarter (from year-to-date differences)
    capex_q: float | None = None
    dist_paid_ttm: float | None = None      # dividends / distributions paid in cash
    dist_paid_q: float | None = None
    dpu: list = field(default_factory=list) # [(quarter end, per-share/unit payout)], oldest first, last 5
    revolver: float | None = None           # undrawn credit line, when tagged
    hedge_q: float | None = None            # derivative gain(+)/loss(-) inside revenue, latest quarter
    hedge_unreal_ttm: float | None = None   # unrealized derivative gain/loss, last 12 months
    rev_ex_hedge: bool = False              # revenue figures shown exclude hedges

    @property
    def fcf_ttm(self):
        return self.ocf_ttm - (self.capex_ttm or 0.0) if self.ocf_ttm is not None else None

    @property
    def coverage_ttm(self):
        """(operating cash - capex) / distributions paid: a proxy for distributable-cash coverage."""
        return self.fcf_ttm / self.dist_paid_ttm if self.fcf_ttm is not None and self.dist_paid_ttm else None

    @property
    def coverage_q(self):
        if self.ocf_q is None or not self.dist_paid_q:
            return None
        return (self.ocf_q - (self.capex_q or 0.0)) / self.dist_paid_q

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
    if f.ni_ttm is not None:
        # only figures for the same 12 months as the profit figure (a tag last used years ago is ignored)
        fresh = lambda got: got if got and abs(_days(got[1], f.ttm_end)) <= 100 else None
        g = fresh(ttm(facts, PROPERTY_GAINS))
        f.gains_ttm = g[0] if g else None
        da = fresh(ttm(facts, DA))
        if da is None:
            dep, amo = fresh(ttm(facts, DEP_ONLY)), fresh(ttm(facts, AMORT_ONLY))
            da = (dep[0] + (amo[0] if amo else 0.0), dep[1]) if dep else None
        if da is not None:
            imp = fresh(ttm(facts, RE_IMPAIR))
            f.ffo_ttm = f.ni_ttm + da[0] - (f.gains_ttm or 0.0) + (imp[0] if imp else 0.0)
    f.dividend_cut = dividend_cut(facts)
    # cash flow for the last 12 months and the latest quarter (cash-flow items are reported year-to-date)
    for attr, tags in (("ocf", OCF), ("capex", CAPEX), ("dist_paid", DIST_PAID)):
        got = ttm(facts, tags)
        if got and f.ttm_end and abs(_days(got[1], f.ttm_end)) > 100:
            got = None
        f.__dict__[attr + "_ttm"] = got[0] if got else None
        q = quarter_from_ytd(facts, tags)
        f.__dict__[attr + "_q"] = q[0] if q and (not f.ttm_end or abs(_days(q[1], f.ttm_end)) <= 100) else None
    f.dpu = payout_series(facts)
    if f.dpu and f.ttm_end and _days(f.dpu[-1][0], f.ttm_end) > 200:
        f.dpu = []                                  # no payout in the last couple of quarters
    rv = instant(facts, REVOLVER)
    f.revolver = float(rv["val"]) if rv and (not f.bs_date or abs(_days(rv["end"], f.bs_date)) <= 100) else None
    # hedges booked inside revenue swing it around: measure revenue without them when they are large
    hq = quarter_from_ytd(facts, HEDGE_GL)
    rq = quarter_from_ytd(facts, REV)
    if hq and rq and hq[1] == rq[1] and rq[0] and abs(hq[0]) > 0.10 * abs(rq[0]):
        f.hedge_q = hq[0]
        ex = quarter_yoy(facts, REV_EX_HEDGE)
        if ex:
            f.q_end, f.q_rev_yoy, f.rev_ex_hedge = ex[0], ex[1], True
        rev_ex = annual(facts, REV_EX_HEDGE)
        if rev_ex:
            f.revenue, f.revenue_prev = val(rev_ex), val(rev_ex, 1)
    un = ttm(facts, HEDGE_UNREAL)
    if un and f.ttm_end and abs(_days(un[1], f.ttm_end)) <= 100:
        f.hedge_unreal_ttm = un[0]
    if f.revenue is None and f.assets is None and f.net_income is None:
        return None
    return f

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, timedelta

import requests

from .http import DeadlineExceeded
from .models import InsiderTrade, Signal


def _strip_ns(root):
    for el in root.iter():
        el.tag = el.tag.split("}", 1)[-1]


def _t(el, path: str) -> str:
    return (el.findtext(path) or "").strip() if el is not None else ""


def _num(s: str):
    try:
        return float(s)
    except ValueError:
        return None


def parse_form4_full(xml_bytes: bytes, accession: str = "") -> list[InsiderTrade]:
    """Every non-derivative transaction in one Form 4 (buys, sells, grants, exercises, ...)."""
    root = ET.fromstring(xml_bytes)
    _strip_ns(root)
    owners = root.findall("reportingOwner")
    if not owners:
        return []
    o = owners[0]
    rel = o.find("reportingOwnerRelationship")
    is_off = _t(rel, "isOfficer") in ("1", "true")
    is_dir = _t(rel, "isDirector") in ("1", "true")
    is_ten = _t(rel, "isTenPercentOwner") in ("1", "true")
    role = (_t(rel, "officerTitle") or "Officer") if is_off else ("Director" if is_dir else ("10% owner" if is_ten else "Insider"))
    name, cik = _t(o, "reportingOwnerId/rptOwnerName"), _t(o, "reportingOwnerId/rptOwnerCik")
    plan = _t(root, "aff10b5One") in ("1", "true")
    out = []
    for tx in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        shares = _num(_t(tx, "transactionAmounts/transactionShares/value"))
        d = _t(tx, "transactionDate/value")[:10]
        if not shares or not d:
            continue
        out.append(InsiderTrade(
            owner=name, owner_cik=cik, role=role, is_officer=is_off, is_director=is_dir, is_ten_pct=is_ten,
            code=_t(tx, "transactionCoding/transactionCode"), date=d, shares=shares,
            price=_num(_t(tx, "transactionAmounts/transactionPricePerShare/value")),
            acquired=_t(tx, "transactionAmounts/transactionAcquiredDisposedCode/value") != "D",
            post_shares=_num(_t(tx, "postTransactionAmounts/sharesOwnedFollowingTransaction/value")),
            plan_10b5_1=plan, accession=accession))
    return out


def fetch_history(src, cik: str, subs: dict, today: date, months: int = 12, cap: int = 120):
    """Read the company's recent Form 4s. Returns (trades, filings_listed, filings_failed)."""
    rec = ((subs or {}).get("filings") or {}).get("recent") or {}
    cutoff = (today - timedelta(days=30 * months)).isoformat()
    rows = sorted(((d, a, p) for d, a, f, p in zip(rec.get("filingDate", []), rec.get("accessionNumber", []),
                                                    rec.get("form", []), rec.get("primaryDocument", []))
                   if f in ("4", "4/A") and d >= cutoff), reverse=True)[:cap]
    trades, failed, seen = [], 0, set()
    for _, acc, doc in rows:
        try:
            parsed = parse_form4_full(src.form4_xml(cik, acc, doc.split("/")[-1]), acc)
        except DeadlineExceeded:
            failed += 1
            break
        except (requests.RequestException, ET.ParseError):
            failed += 1
            continue
        for t in parsed:            # a 4/A re-reports the same trade: keep one
            k = (t.owner_cik, t.code, t.date, t.shares, t.price)
            if k not in seen:
                seen.add(k)
                trades.append(t)
    return trades, len(rows), failed


@dataclass
class HistoryStats:
    filings: int = 0
    failed: int = 0
    buys: int = 0
    buy_usd: float = 0.0
    sells: int = 0
    sell_usd: float = 0.0
    buyers_90d: int = 0
    buy_usd_90d: float = 0.0
    sellers_90d: int = 0
    sell_usd_90d: float = 0.0

    @property
    def net_usd(self) -> float:
        return self.buy_usd - self.sell_usd


def summarize(trades: list[InsiderTrade], today: date, filings: int = 0, failed: int = 0) -> HistoryStats:
    h = HistoryStats(filings=filings, failed=failed)
    c90 = (today - timedelta(days=90)).isoformat()
    b90, s90 = set(), set()
    for t in trades:
        if t.code == "P":
            h.buys, h.buy_usd = h.buys + 1, h.buy_usd + t.usd
            if t.date >= c90:
                h.buy_usd_90d += t.usd
                b90.add(t.owner_cik)
        elif t.code == "S":
            h.sells, h.sell_usd = h.sells + 1, h.sell_usd + t.usd
            if t.date >= c90:
                h.sell_usd_90d += t.usd
                s90.add(t.owner_cik)
    h.buyers_90d, h.sellers_90d = len(b90), len(s90)
    return h


@dataclass
class BuyerContext:
    name: str
    role: str
    pct_of_holdings: float | None     # shares just bought / holdings before the buy
    new_position: bool
    prior_buys: int                   # earlier open-market buys in the look-back period
    sells_usd: float                  # their sales in the look-back period
    bought_shares: float              # open-market shares in the period (incl. this buy)
    granted_shares: float             # shares received from the company (grants / exercises)
    plan_10b5_1: bool


def buyer_contexts(signal: Signal, trades: list[InsiderTrade]) -> list[BuyerContext]:
    out = []
    for b in signal.buyers:
        own = [t for t in trades if (b.cik and t.owner_cik == b.cik) or t.owner.lower() == b.name.lower()]
        window = [t for t in own if t.code == "P" and t.date >= signal.first_date]
        after = max((t for t in window if t.post_shares is not None), key=lambda t: (t.date, t.post_shares), default=None)
        pct, new_pos = None, False
        if after is not None:
            before = after.post_shares - b.shares
            if before > 0:
                pct = b.shares / before
            else:
                new_pos = True
        out.append(BuyerContext(
            name=b.name, role=b.role, pct_of_holdings=pct, new_position=new_pos,
            prior_buys=sum(1 for t in own if t.code == "P" and t.date < signal.first_date),
            sells_usd=sum(t.usd for t in own if t.code == "S"),
            bought_shares=sum(t.shares for t in own if t.code == "P"),
            granted_shares=sum(t.shares for t in own if t.code in ("A", "M") and t.acquired),
            plan_10b5_1=any(t.plan_10b5_1 for t in window)))
    return out


TOP_ROLES = ("chief executive", "ceo", "chief financial", "cfo", "president", "chair", "chief operating", "coo")


def score_signal(signal: Signal, ctxs: list[BuyerContext], hist: HistoryStats | None):
    """How strong is the insider signal? Transparent additive score, 0-100."""
    pts, why = 0, []

    def add(p, text):
        nonlocal pts
        pts += p
        why.append(f"{'+' if p >= 0 else ''}{p} {text}")

    n = len({b.cik or b.name for b in signal.buyers})
    if n >= 3:
        add(25, f"{n} different insiders bought")
    elif n == 2:
        add(15, "2 different insiders bought")
    usd = signal.total_usd
    for floor, p in ((1_000_000, 25), (250_000, 18), (100_000, 12), (25_000, 6)):
        if usd >= floor:
            add(p, f"${usd:,.0f} total (over ${floor:,})")
            break
    roles = " ".join(b.role.lower() for b in signal.buyers)
    if any(r in roles for r in TOP_ROLES):
        add(20, "a top executive is buying")
    elif any(x in roles for x in ("director", "officer", "vice", "svp", "evp", "treasurer", "secretary")):
        add(10, "an officer or director is buying")
    elif signal.buyers:
        add(4, "buyer is an outside holder (e.g. 10% owner)")
    best = max((c.pct_of_holdings for c in ctxs if c.pct_of_holdings is not None), default=None)
    if best is not None and best >= 0.25:
        add(15, f"one buyer added {best:.0%} to their holdings")
    elif best is not None and best >= 0.10:
        add(10, f"one buyer added {best:.0%} to their holdings")
    if ctxs and any(c.prior_buys == 0 for c in ctxs):
        add(10, "first open-market buy in the look-back period for at least one buyer")
    if hist and hist.sell_usd_90d > 2 * max(hist.buy_usd_90d, 1.0) and hist.sell_usd_90d > 100_000:
        add(-15, "insiders sold far more than they bought in the last 90 days")
    if any(c.plan_10b5_1 for c in ctxs):
        add(-5, "a buy is flagged as part of a pre-set trading plan")
    return max(0, min(100, pts)), why


def conviction_band(score: int) -> str:
    return "High" if score >= 65 else ("Moderate" if score >= 40 else "Low")

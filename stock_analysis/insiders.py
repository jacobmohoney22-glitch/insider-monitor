from __future__ import annotations

import re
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


def _line_key(el) -> tuple[str, str, str]:
    """One ownership line: (security, direct/indirect, nature such as 'By Trust')."""
    return (_t(el, "securityTitle/value").lower(),
            _t(el, "ownershipNature/directOrIndirectOwnership/value").upper() or "D",
            _t(el, "ownershipNature/natureOfOwnership/value").lower())


def parse_form4_full(xml_bytes: bytes, accession: str = "", filing_date: str = "") -> list[InsiderTrade]:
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
    other = _t(rel, "otherText")
    if other and other.lower() not in role.lower():
        role = f"{role}, {other}" if role != "Insider" else other
    name, cik = _t(o, "reportingOwnerId/rptOwnerName"), _t(o, "reportingOwnerId/rptOwnerCik")
    plan = _t(root, "aff10b5One") in ("1", "true")
    # shares held after this filing, per ownership line (direct, each trust/LLC/spouse line, ...)
    # (rows are not always in date order, so each line keeps the row with the latest transaction date;
    #  holding-only rows have no date and are used only for lines without any transaction)
    latest: dict[tuple, tuple[str, int, float]] = {}
    for i, el in enumerate(root.findall("nonDerivativeTable/nonDerivativeTransaction")):
        post = _num(_t(el, "postTransactionAmounts/sharesOwnedFollowingTransaction/value"))
        if post is not None:
            k, cand = _line_key(el), (_t(el, "transactionDate/value")[:10], i, post)
            if k not in latest or cand[:2] > latest[k][:2]:
                latest[k] = cand
    lines: dict[tuple, float] = {k: v[2] for k, v in latest.items()}
    for el in root.findall("nonDerivativeTable/nonDerivativeHolding"):
        post = _num(_t(el, "postTransactionAmounts/sharesOwnedFollowingTransaction/value"))
        if post is not None:
            lines.setdefault(_line_key(el), post)
    out = []
    for tx in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        shares = _num(_t(tx, "transactionAmounts/transactionShares/value"))
        d = _t(tx, "transactionDate/value")[:10]
        if not shares or not d:
            continue
        title, di, nature = _line_key(tx)
        same_security = [v for k, v in lines.items() if k[0] == title]
        out.append(InsiderTrade(
            owner=name, owner_cik=cik, role=role, is_officer=is_off, is_director=is_dir, is_ten_pct=is_ten,
            code=_t(tx, "transactionCoding/transactionCode"), date=d, shares=shares,
            price=_num(_t(tx, "transactionAmounts/transactionPricePerShare/value")),
            acquired=_t(tx, "transactionAmounts/transactionAcquiredDisposedCode/value") != "D",
            post_shares=_num(_t(tx, "postTransactionAmounts/sharesOwnedFollowingTransaction/value")),
            plan_10b5_1=plan, accession=accession,
            holdings_after=sum(same_security) if same_security else None, filing_date=filing_date,
            line=di if di == "D" else f"I: {nature}", security=title))
    # holdings-only rows ("H"): lines the person reported but did not trade on (e.g. a trust's shares),
    # dated like the filing's last trade (they are "as of" the filing)
    as_of = max((x.date for x in out), default="") or filing_date
    for el in root.findall("nonDerivativeTable/nonDerivativeHolding"):
        post = _num(_t(el, "postTransactionAmounts/sharesOwnedFollowingTransaction/value"))
        if post is None:
            continue
        title, di, nature = _line_key(el)
        out.append(InsiderTrade(
            owner=name, owner_cik=cik, role=role, is_officer=is_off, is_director=is_dir, is_ten_pct=is_ten,
            code="H", date=as_of, shares=0.0, price=None, acquired=True, post_shares=post,
            plan_10b5_1=False, accession=accession, filing_date=filing_date,
            line=di if di == "D" else f"I: {nature}", security=title))
    return out


def fetch_history(src, cik: str, subs: dict, today: date, months: int = 12, cap: int = 120):
    """Read the company's recent Form 4s.
    Returns (trades, filings_listed, filings_failed, covered_from). covered_from is the oldest filing
    date actually read when the cap cut the history short, else None (the full period was covered)."""
    rec = ((subs or {}).get("filings") or {}).get("recent") or {}
    cutoff = (today - timedelta(days=30 * months)).isoformat()
    every = sorted(((d, a, p) for d, a, f, p in zip(rec.get("filingDate", []), rec.get("accessionNumber", []),
                                                     rec.get("form", []), rec.get("primaryDocument", []))
                    if f in ("4", "4/A") and d >= cutoff), reverse=True)
    rows = every[:cap]
    covered_from = rows[-1][0] if len(every) > cap else None
    trades, read, seen = [], 0, set()
    for d, acc, doc in rows:
        try:
            parsed = parse_form4_full(src.form4_xml(cik, acc, doc.split("/")[-1]), acc, d)
        except DeadlineExceeded:
            break                                  # out of time: everything not read counts as failed
        except (requests.RequestException, ET.ParseError):
            continue
        read += 1
        for t in parsed:            # a 4/A re-reports the same trade: keep one
            k = (t.owner_cik, t.code, t.date, t.shares, t.price, t.line if t.code == "H" else "")
            if k not in seen:
                seen.add(k)
                trades.append(t)
    return trades, len(rows), len(rows) - read, covered_from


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
    officer_sell_usd_90d: float = 0.0       # officers' sales outside pre-set (10b5-1) plans
    covered_from: str | None = None         # set when only part of the period could be read

    @property
    def net_usd(self) -> float:
        return self.buy_usd - self.sell_usd

    @property
    def complete(self) -> bool:
        """True only if every Form 4 in the look-back period was read."""
        return self.filings > 0 and self.failed == 0 and self.covered_from is None


def summarize(trades: list[InsiderTrade], today: date, filings: int = 0, failed: int = 0,
              covered_from: str | None = None) -> HistoryStats:
    h = HistoryStats(filings=filings, failed=failed, covered_from=covered_from)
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
                if t.is_officer and not t.plan_10b5_1:
                    h.officer_sell_usd_90d += t.usd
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


def _sec_word(title: str) -> str:
    """'Common Stock, par value $0.001' -> 'common stock': titles vary between filings."""
    return " ".join(re.sub(r"[^a-z ]", " ", (title or "").lower()).split()[:2])


def holdings_on(own: list[InsiderTrade], asof: str, titles: set[str]) -> float | None:
    """Total shares across ALL of the person's ownership lines (direct, each trust/LLC/spouse line) as of
    `asof`, taking each line's latest reported figure from ANY of their filings. A filing often shows only
    the line that traded (e.g. the trust), so one filing alone can understate what they hold."""
    latest: dict[tuple, tuple] = {}
    for t in own:
        d = t.date or t.filing_date
        if t.post_shares is None or not d or d > asof or (titles and _sec_word(t.security) not in titles):
            continue
        k = (_sec_word(t.security), t.line or "D")
        cand = (d, t.code != "H", t.post_shares)          # same day: a trade row beats a holdings row
        if k not in latest or cand > latest[k]:
            latest[k] = cand
    return sum(v[2] for v in latest.values()) if latest else None


def buyer_contexts(signal: Signal, trades: list[InsiderTrade]) -> list[BuyerContext]:
    out = []
    for b in signal.buyers:
        own = [t for t in trades if (b.cik and t.owner_cik == b.cik) or t.owner.lower() == b.name.lower()]
        window = [t for t in own if t.code == "P" and t.date >= signal.first_date]
        pct, new_pos = None, False
        lines_known = any(t.line for t in own)
        if window and lines_known:
            titles = {_sec_word(t.security) for t in window if t.security}
            after = holdings_on(own, max(t.date for t in window), titles)
            if after is not None:
                before = after - b.shares
                if before > 0.5:
                    pct = b.shares / before
                else:
                    new_pos = True
        elif window:                                   # older data without ownership lines
            held = lambda t: t.holdings_after if t.holdings_after is not None else t.post_shares
            last = max((t for t in window if held(t) is not None), key=lambda t: (t.date, held(t)), default=None)
            if last is not None:
                before = held(last) - b.shares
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


# "President" and "Chair" count only when not part of "Vice President" / "Vice Chair"
TOP_ROLE = re.compile(r"\b(ceo|cfo|coo|chief executive|chief financial|chief operating"
                      r"|(?<!vice )(?<!vice-)chair\w*|(?<!vice )(?<!vice-)president)\b", re.I)
OTHER_ROLE = re.compile(r"\b(director|officer|chief|vice|vp|svp|evp|treasurer|secretary|controller)\b", re.I)


def is_top_role(role: str) -> bool:
    return bool(TOP_ROLE.search(role or ""))


_CHAIR = re.compile(r"(?<!vice )(?<!vice-)\bchair", re.I)
ROLE_POINTS = (   # (pattern, points, wording); the first match wins
    (re.compile(r"\b(ceo|chief executive)", re.I), 20, "the CEO"),
    (re.compile(r"\b(cfo|chief financial)", re.I), 20, "the CFO"),
    (re.compile(r"\b(coo|chief operating|cio|chief investment)\b|(?<!vice )(?<!vice-)\bpresident\b", re.I), 15,
     "a senior executive (COO, CIO or president)"),
)


MATERIAL_USD = 25_000
OFFICER = re.compile(r"\b(ceo|cfo|coo|cio|chief|officer|president|vp|svp|evp|treasurer|controller)\b", re.I)


def role_points(role: str, chair: str = "") -> tuple[int, str]:
    """Points for the most senior buyer. Chairman comes from the Form 4 title or from company filings
    (Form 4s often just say "Director")."""
    for rx, pts, words in ROLE_POINTS:
        if rx.search(role or ""):
            return pts, words
    if chair or _CHAIR.search(role or ""):
        return 20, "the " + ((chair or "chairman").lower())
    if OTHER_ROLE.search(role or ""):
        return 10, "an officer or director"
    return (4, "an outside holder (e.g. 10% owner)") if role else (0, "")


def score_signal(signal: Signal, ctxs: list[BuyerContext], hist: HistoryStats | None, events=(),
                 roles: dict | None = None):
    """How strong is the insider signal? Transparent additive score, 0-100.
    Missing data never adds points: checks that need the Form 4 history are skipped when it is incomplete."""
    pts, why = 0, []

    def add(p, text):
        nonlocal pts
        pts += p
        why.append(f"{'+' if p >= 0 else ''}{p} {text}")

    # only buyers putting in real money count toward "several insiders" ($25K+, 10%+ more shares, or a new stake)
    ctx_by = {id(b): c for b, c in zip(signal.buyers, ctxs)}
    def material(b):
        c = ctx_by.get(id(b))
        return b.usd >= MATERIAL_USD or (c is not None and (c.new_position or (c.pct_of_holdings or 0) >= 0.10))
    n_all = len({b.cik or b.name for b in signal.buyers})
    n = len({b.cik or b.name for b in signal.buyers if material(b)})
    small = f" ({n_all - n} small buyer{'s' if n_all - n > 1 else ''} not counted)" if n_all > n else ""
    if n >= 3:
        add(25, f"{n} insiders bought meaningful amounts{small}")
    elif n == 2:
        add(15, f"2 insiders bought meaningful amounts{small}")
    elif n_all >= 2:
        why.append(f"note: {n_all} buyers but only {n} bought $25K+ or added 10%+, so no multi-buyer bonus")
    usd = signal.total_usd
    for floor, p in ((1_000_000, 25), (250_000, 18), (100_000, 12), (25_000, 6)):
        if usd >= floor:
            add(p, f"${usd:,.0f} total (over ${floor:,})")
            break
    roles = roles or {}
    ranked = [role_points(b.role, getattr(roles.get(b.name), "chair", "")) for b in signal.buyers]
    if signal.buyers and max(r[0] for r in ranked) < 15 and not any(OFFICER.search(b.role or "") for b in signal.buyers):
        add(-5, "no officers buying (directors / outside holders only)")
    if ranked:
        prio = lambda x: (x[0], "CEO" in x[1], "chair" in x[1])     # ties: CEO, then chairman, then CFO
        pts_role, words = max(ranked, key=prio)
        if pts_role >= 20 and "chair" in words and not any(_CHAIR.search(b.role or "") for b in signal.buyers):
            words += " (per company filings; the Form 4 just says Director)"
        if pts_role == 4:
            add(4, "buyer is an outside holder (e.g. 10% owner)")
        elif pts_role:
            add(pts_role, f"{words} is buying")
    for b in signal.buyers:
        info = roles.get(b.name)
        if info is not None and getattr(info, "investor", ""):
            why.append(f"note: {b.name} joined the board through an investment deal (likely represents a "
                       f"major investor, so the buy may support that investment)")
    best = max((c.pct_of_holdings for c in ctxs if c.pct_of_holdings is not None), default=None)
    if best is not None and best >= 0.25:
        add(15, f"one buyer added {best:.0%} to their holdings")
    elif best is not None and best >= 0.10:
        add(10, f"one buyer added {best:.0%} to their holdings")
    complete = bool(hist and hist.complete)
    if complete and ctxs and any(c.prior_buys == 0 for c in ctxs):
        add(10, "first open-market buy in the look-back period for at least one buyer")
    elif not complete:
        why.append("note: Form 4 history incomplete, so the first-buy and selling checks were skipped")
    if complete and ctxs:
        routine = [c for c in ctxs if c.prior_buys >= 3 and c.pct_of_holdings is not None and c.pct_of_holdings < 0.01]
        if routine:
            r = max(routine, key=lambda c: c.prior_buys)
            text = (f"routine buying: {r.name}'s buy #{r.prior_buys + 1} in 12 months, adding under 1% to holdings")
            if len(routine) == len(ctxs):
                add(-10, text)
            else:
                add(-5, text + " (other buyers are not routine)")
    if complete and hist.officer_sell_usd_90d > 2 * max(hist.buy_usd_90d, 1.0) and hist.officer_sell_usd_90d > 250_000:
        add(-5, "officers sold far more than insiders bought in the last 90 days (outside pre-set plans)")
    if any(c.plan_10b5_1 for c in ctxs):
        add(-5, "a buy is flagged as part of a pre-set trading plan")
    if _near_offering(signal, events):
        add(-10, "a company stock offering was filed within a week of the buy: insiders may have bought "
                 "in the offering rather than on the open market")
    return max(0, min(100, pts)), why


def _near_offering(signal: Signal, events, days: int = 7) -> bool:
    buy_dates = [b.date for b in signal.buyers if b.date]
    for e in events or ():
        if not getattr(e, "is_offering", False):
            continue
        for d in buy_dates:
            try:
                if abs((date.fromisoformat(e.date) - date.fromisoformat(d)).days) <= days:
                    return True
            except ValueError:
                continue
    return False


def conviction_band(score: int) -> str:
    return "High" if score >= 65 else ("Moderate" if score >= 40 else "Low")

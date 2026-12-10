"""Rolling look-back window: analyse ALL recent open-market buys at the company, not only the
filings that triggered this alert.

The alert says what is new. The analysis should see everything: an earlier buy by the CEO, a second
filing by the same director, a buy just under the alert price floor. Each analysis therefore merges the
alert's rows with every open-market purchase ("P") from the company's Form 4 history inside the
window (30 days by default), marks each row "new in this alert" or "earlier", and scores the whole
window (number of buyers, total dollars, most senior role).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, timedelta

from .models import Buyer, InsiderTrade, Signal


@dataclass(frozen=True)
class Row:
    name: str
    cik: str                     # the person's identity: SEC id when known, else lower-case name
    role: str
    date: str
    shares: float
    price: float | None
    new: bool                    # part of the filings that triggered this alert
    in_history: bool = True      # also found in the company's Form 4 history (False: only in the alert so far)
    post: float | None = None    # holdings on its ownership line after the row (alert rows only)
    line: str = ""

    @property
    def usd(self) -> float:
        return self.shares * (self.price or 0.0)


@dataclass
class Window:
    days: int
    rows: list[Row] = field(default_factory=list)
    alert: Signal | None = None              # the triggering buys only
    signal: Signal | None = None             # every buyer in the window (what gets scored)
    from_history: bool = True                # False when the Form 4 history could not be read

    @property
    def new_names(self) -> set[str]:
        return {r.name for r in self.rows if r.new}

    @property
    def earlier(self) -> list[Row]:
        return [r for r in self.rows if not r.new]

    @property
    def span_days(self) -> int:
        ds = sorted(r.date for r in self.rows)
        return (date.fromisoformat(ds[-1]) - date.fromisoformat(ds[0])).days + 1 if ds else 0


def _key(who: str, d: str, shares: float, price) -> tuple:
    return (who, d, round(float(shares), 2), round(float(price or 0), 4))


def build_window(alert: Signal, trades: list[InsiderTrade], today: date, days: int = 30,
                 history_ok: bool = True) -> Window:
    cutoff = (today - timedelta(days=days)).isoformat()
    w = Window(days=days, alert=alert, from_history=history_ok)
    seen: dict[tuple, Row] = {}
    buys = [t for t in trades if t.code == "P" and t.acquired and t.date and t.date >= cutoff and t.price]
    skip: set[tuple] = set()
    # one identity per person: the alert's buyer when the SEC id or the name matches, else the history's
    me = lambda b: (b.cik or b.name).lower()
    by_cik = {b.cik: me(b) for b in alert.buyers if b.cik}
    by_name = {b.name.lower(): me(b) for b in alert.buyers}
    ident = lambda t: by_cik.get(t.owner_cik) or by_name.get(t.owner.lower()) or (t.owner_cik or t.owner).lower()
    for b in alert.buyers:                                    # the alert's own rows first: they are "new"
        rows = b.rows
        if not rows:
            # an alert saved without its rows (older queue entries, manual runs): find this person's
            # history rows that add up to the alert's shares, newest first; else use one summary row
            # and leave out their history rows from the week before, so nothing is counted twice
            own = sorted((t for t in buys if ident(t) == me(b) and t.date <= b.date),
                         key=lambda t: t.date, reverse=True)
            picked, total = [], 0.0
            for t in own:
                if total >= b.shares - 0.5:
                    break
                picked.append(t)
                total += t.shares
            if picked and abs(total - b.shares) <= 0.5 + 0.001 * b.shares:
                rows = tuple((t.date, t.shares, t.price) for t in picked)
            else:
                rows = ((b.date, b.shares, b.price),)
                week = (date.fromisoformat(b.date) - timedelta(days=7)).isoformat()
                skip |= {_key(me(b), t.date, t.shares, t.price) for t in own if t.date >= week}
        for row in rows:
            d, sh, px = row[:3]
            post, line = (row[3], row[4]) if len(row) >= 5 else (None, "")
            k = _key(me(b), d, sh, px)
            seen.setdefault(k, Row(b.name, me(b), b.role, d, float(sh), px, True, False, post, line))
    names = {me(b): b for b in alert.buyers}
    for t in buys:
        who = ident(t)
        k = _key(who, t.date, t.shares, t.price)
        if k in seen:
            seen[k] = replace(seen[k], in_history=True)
            continue
        if k in skip:
            continue
        known = names.get(who)
        seen[k] = Row(known.name if known else t.owner, who, known.role if known else t.role,
                      t.date, t.shares, t.price, False, True)
    w.rows = sorted(seen.values(), key=lambda r: (r.date, r.name))
    by: dict[str, list[Row]] = {}
    for r in w.rows:
        by.setdefault(r.cik, []).append(r)
    buyers = []
    for rows in by.values():
        sh = sum(r.shares for r in rows)
        usd = sum(r.usd for r in rows)
        priced = sum(r.shares for r in rows if r.price)
        r0 = next((r for r in rows if r.new), rows[0])
        cik = next((b.cik for b in alert.buyers if me(b) == r0.cik), r0.cik)
        buyers.append(Buyer(r0.name, cik, r0.role, sh, usd / priced if priced else None, usd,
                            max(r.date for r in rows), tuple((r.date, r.shares, r.price) for r in rows)))
    buyers.sort(key=lambda b: -b.usd)
    w.signal = replace(alert, buyers=buyers)
    return w


def trend_note(w: Window, bars=None) -> str:
    """'7 buys by 5 insiders in 7 days (3 in the last 3 days); buying started after a 14% drop in the prior month'."""
    if not w.rows:
        return ""
    n_ins = len({r.cik for r in w.rows})
    parts = [f"{len(w.rows)} buys by {n_ins} insider{'s' if n_ins != 1 else ''} "
             f"in {w.span_days} day{'s' if w.span_days != 1 else ''}"] if len(w.rows) > 1 else [""]
    last = max(r.date for r in w.rows)
    recent = [r for r in w.rows if (date.fromisoformat(last) - date.fromisoformat(r.date)).days < 3]
    if len(w.rows) >= 4 and len(recent) >= len(w.rows) / 2:
        parts[0] += f" ({len(recent)} in the last 3 days: buying is speeding up)"
    if bars:
        first = min(r.date for r in w.rows)
        before = [b for b in bars if b.date < first]
        if len(before) >= 21:
            drop = before[-1].close / before[-21].close - 1
            if drop <= -0.10:
                parts.append(f"buying started after a {abs(drop):.0%} drop in the month before")
            elif drop >= 0.10:
                parts.append(f"buying started after a {drop:.0%} rise in the month before")
    return "; ".join(p for p in parts if p)

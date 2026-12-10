from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Iterable

from .config import Config
from .form4 import Purchase


@dataclass(frozen=True)
class Cluster:
    key: str                  # changes when a new insider joins -> fresh alert
    issuer_cik: str
    ticker: str
    issuer_name: str
    purchases: tuple[Purchase, ...]
    insider_count: int
    total_value: float
    first_date: str
    last_date: str


def _in_window(p: Purchase, cfg: Config, today: date) -> bool:
    return date.fromisoformat(p.tx_date) >= today - timedelta(days=cfg.window_days)


def _eligible(p: Purchase, cfg: Config, today: date, priced_ok: set | None = None) -> bool:
    """In the window, and not a sub-MIN_PRICE stock. The price floor is judged per COMPANY: a stock
    trading around $1 (some rows at $0.99, some at $1.01) counts all its rows, not just the lucky ones."""
    if not _in_window(p, cfg, today):
        return False
    if p.price is not None and p.price < cfg.min_price:
        return priced_ok is not None and p.issuer_cik in priced_ok
    return True


def _priced_ok(purchases: list[Purchase], cfg: Config, today: date) -> set[str]:
    """Companies with at least one row in the window at or above MIN_PRICE."""
    return {p.issuer_cik for p in purchases if _in_window(p, cfg, today)
            and p.price is not None and p.price >= cfg.min_price}


def find_clusters(purchases: Iterable[Purchase], cfg: Config, today: date) -> list[Cluster]:
    """Companies where >= min_insiders DISTINCT insiders bought inside the window
    and the combined value is >= min_cluster_value."""
    purchases = list(purchases)
    ok = _priced_ok(purchases, cfg, today)
    by_issuer: dict[str, list[Purchase]] = {}
    for p in purchases:
        if _eligible(p, cfg, today, ok):
            by_issuer.setdefault(p.issuer_cik, []).append(p)

    clusters = []
    for cik, plist in by_issuer.items():
        insiders = sorted({p.insider_key for p in plist})
        total = sum(p.value for p in plist)
        if len(insiders) < cfg.min_insiders or total < cfg.min_cluster_value:
            continue
        plist.sort(key=lambda p: (p.tx_date, p.insider))
        clusters.append(Cluster(
            key=f"{cik}:{','.join(insiders)}",
            issuer_cik=cik,
            ticker=plist[0].ticker,
            issuer_name=plist[0].issuer_name,
            purchases=tuple(plist),
            insider_count=len(insiders),
            total_value=total,
            first_date=plist[0].tx_date,
            last_date=plist[-1].tx_date,
        ))
    clusters.sort(key=lambda c: c.total_value, reverse=True)
    return clusters


@dataclass(frozen=True)
class LargeBuy:
    """One insider's open-market buys in one company inside the window, added up.
    (Insiders often split a purchase into several rows or several Form 4s over a few days.)"""
    issuer_cik: str
    ticker: str
    issuer_name: str
    insider: str
    insider_key: str
    role: str
    purchases: tuple[Purchase, ...]
    total_value: float
    first_date: str
    last_date: str


def find_large_groups(purchases: Iterable[Purchase], cfg: Config, today: date) -> list[LargeBuy]:
    """Insiders whose combined buys in one company inside the window reach large_buy_usd."""
    purchases = list(purchases)
    ok = _priced_ok(purchases, cfg, today)
    groups: dict[tuple[str, str], list[Purchase]] = {}
    for p in purchases:
        if _eligible(p, cfg, today, ok):
            groups.setdefault((p.issuer_cik, p.insider_key), []).append(p)
    out = []
    for (cik, key), plist in groups.items():
        total = sum(p.value for p in plist)
        if total < cfg.large_buy_usd:
            continue
        plist.sort(key=lambda p: (p.tx_date, p.value))
        p0 = plist[0]
        out.append(LargeBuy(cik, p0.ticker, p0.issuer_name, p0.insider, key, p0.role, tuple(plist),
                            total, plist[0].tx_date, plist[-1].tx_date))
    out.sort(key=lambda g: g.total_value, reverse=True)
    return out


def cluster_insiders(alert_key: str, cik: str) -> set[str] | None:
    """Insider keys inside an earlier cluster alert key ('cluster:<cik>:<k1>,<k2>'), if it is for this company."""
    parts = alert_key.split(":", 2)
    if len(parts) == 3 and parts[0] == "cluster" and parts[1] == cik:
        return set(parts[2].split(","))
    return None


def find_large_buys(purchases: Iterable[Purchase], cfg: Config, today: date) -> list[Purchase]:
    return [p for p in purchases
            if _eligible(p, cfg, today) and p.value >= cfg.large_buy_usd]

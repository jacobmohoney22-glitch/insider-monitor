from __future__ import annotations

import csv
import io

import requests

from .models import Bar


class ProviderBlocked(Exception):
    """The provider answered with a challenge/quota page instead of data."""


def _f(x):
    try:
        v = float(x)
        return v if v == v else None          # drop NaN
    except (TypeError, ValueError):
        return None


def parse_stooq_csv(text: str) -> list[Bar]:
    head = text.lstrip()[:200].lower()
    if not head.startswith("date,"):
        raise ProviderBlocked("not a CSV (challenge, quota or unknown-symbol page)")
    bars = []
    for r in csv.DictReader(io.StringIO(text)):
        o, h, l, c = (_f(r.get(k)) for k in ("Open", "High", "Low", "Close"))
        if None in (o, h, l, c):
            continue
        bars.append(Bar(r["Date"], o, h, l, c, _f(r.get("Volume")) or 0.0))
    return sorted(bars, key=lambda b: b.date)


def parse_yahoo_chart(payload: dict) -> list[Bar]:
    try:
        res = payload["chart"]["result"][0]
        ts, q = res["timestamp"], res["indicators"]["quote"][0]
    except (KeyError, IndexError, TypeError):
        raise ProviderBlocked("unexpected Yahoo response")
    from datetime import datetime, timezone
    try:
        adj = res["indicators"]["adjclose"][0]["adjclose"]
    except (KeyError, IndexError, TypeError):
        adj = None
    bars = []
    for i, t in enumerate(ts):
        o, h, l, c = (_f(q[k][i]) for k in ("open", "high", "low", "close"))
        if None in (o, h, l, c):
            continue
        d = datetime.fromtimestamp(t, timezone.utc).date().isoformat()
        a = _f(adj[i]) if adj is not None and i < len(adj) else None
        bars.append(Bar(d, o, h, l, c, _f(q["volume"][i]) or 0.0, a))
    return sorted(bars, key=lambda b: b.date)


def fetch_prices(http, symbol: str, min_bars: int = 30, skip: set | None = None) -> tuple[list[Bar], str, list[str]]:
    """Try free providers in order. Returns (bars, provider_used, notes_about_failures).
    `skip` (shared across one analysis) remembers providers that blocked us, so the peer and sector
    look-ups don't pay for the same refusal again."""
    notes: list[str] = []
    skip = skip if skip is not None else set()
    s = symbol.upper().replace(".", "-")
    providers = [
        ("stooq", f"https://stooq.com/q/d/l/?s={s.lower()}.us&i=d", lambda r: parse_stooq_csv(r.text)),
        ("yahoo", f"https://query1.finance.yahoo.com/v8/finance/chart/{s}?range=2y&interval=1d",
         lambda r: parse_yahoo_chart(r.json())),
    ]
    for name, url, parse in providers:
        if name in skip:
            notes.append(f"{name}: skipped (blocked earlier in this run)")
            continue
        try:
            resp = http.get(url)
            if resp.status_code != 200:
                notes.append(f"{name}: HTTP {resp.status_code}")
                continue
            bars = parse(resp)
            if len(bars) >= min_bars:
                return bars[-520:], name, notes
            notes.append(f"{name}: only {len(bars)} bars")
        except ProviderBlocked as e:
            notes.append(f"{name}: blocked ({e})")
            skip.add(name)
        except (requests.RequestException, ValueError) as e:
            notes.append(f"{name}: {type(e).__name__}")
            if isinstance(e, (requests.ConnectionError, requests.Timeout)):
                skip.add(name)                       # unreachable: don't wait on it again for the peers
    return [], "", notes

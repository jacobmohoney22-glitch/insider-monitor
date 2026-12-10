"""Two small helpers used just before an alert is sent:
- is this issuer a fund / ETF / commodity trust rather than an operating company?
- how long after the SEC accepted the filing did the alert go out?
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

# Forms that only investment companies file (fund shareholder reports, holdings, prospectuses).
# Operating companies, REITs, BDCs and royalty trusts file 10-K / 10-Q instead.
FUND_FORMS = {"NPORT-P", "NPORT-EX", "N-CSR", "N-CSRS", "N-CEN", "485BPOS", "485APOS",
              "497K", "N-1A", "N-30D", "N-MFP2", "N-MFP3"}
FUND_NAME = re.compile(r"\b(ETF|ETFS|ETN|FUND|FUNDS|TRUST|PORTFOLIO|SERIES)\b", re.I)
COMMODITY_SIC = {"6221"}        # commodity contracts dealers: gold, oil and crypto trusts use this code


def classify_issuer(profile: dict) -> tuple[bool, str]:
    """(is_fund, reason). Deliberately narrow: a REIT or royalty 'Trust' with its own
    industry code is NOT treated as a fund."""
    forms = set(profile.get("forms") or [])
    hits = sorted(forms & FUND_FORMS)
    if hits:
        return True, "files fund reports (" + ", ".join(hits[:3]) + ")"
    name, sic = profile.get("name") or "", str(profile.get("sic") or "")
    if FUND_NAME.search(name) and (sic in COMMODITY_SIC or sic == ""):
        why = "commodity-trust industry code" if sic else "no industry code"
        return True, f"fund-like name with {why}"
    return False, "operating company"


def check_issuer(state, client, cik: str, now: datetime) -> tuple[bool, str]:
    """Cached lookup. If the SEC can't be reached, the issuer is treated as an operating
    company so the alert still goes out (never lose an alert to this filter)."""
    cached = state.issuers.get(cik)
    if cached is not None:
        return bool(cached["fund"]), cached["why"]
    lookup = getattr(client, "issuer_profile", None)
    if lookup is None or not cik:
        return False, "not checked"
    try:
        fund, why = classify_issuer(lookup(cik))
    except Exception as e:                       # SEC slow / odd payload: fail open, retry next time
        print(f"issuer check failed for {cik}: {type(e).__name__}")
        return False, "check failed"
    state.issuers[cik] = {"fund": fund, "why": why, "checked": now.isoformat()}
    return fund, why


# ------------------------------------------------------------------------------------------
try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
except Exception:                                # no time-zone data: fall back to UTC labels
    ET = None


def _clock(dt: datetime) -> tuple[str, str]:
    local = dt.astimezone(ET) if ET else dt.astimezone(timezone.utc)
    t = local.strftime("%I:%M %p").lstrip("0")
    return local.strftime("%b %d").replace(" 0", " "), t + (" ET" if ET else " UTC")


def _duration(seconds: float) -> str:
    m = max(0, int(round(seconds / 60)))
    if m < 60:
        return f"{m} min"
    if m < 48 * 60:
        return f"{m // 60} h {m % 60} min"
    return f"{m // 1440} days"


def filed_times(purchases) -> list[datetime]:
    out = []
    for p in purchases:
        try:
            out.append(datetime.fromisoformat(p.filed_at))
        except (TypeError, ValueError):
            continue
    return [t if t.tzinfo else t.replace(tzinfo=timezone.utc) for t in out]


def timing_line(purchases, sent: datetime, short: bool = False) -> tuple[str, float | None]:
    """'⏱ SEC accepted the filing 4:32 PM ET · alert sent 4:35 PM ET (3 min later)'.
    For a cluster, the newest filing (the one that completed it) is used."""
    times = filed_times(purchases)
    if not times:
        return "", None
    filed = max(times)
    (fd, ft), (sd, st) = _clock(filed), _clock(sent)
    f_txt, s_txt = (ft, st) if fd == sd else (f"{fd}, {ft}", f"{sd}, {st}")
    secs = (sent - filed).total_seconds()
    which = "newest filing" if len(times) > 1 else "filing"
    if short:
        return f"⏱ SEC {f_txt} → sent {s_txt} ({_duration(secs)})", secs
    return f"⏱ SEC accepted the {which} {f_txt} · alert sent {s_txt} ({_duration(secs)} later)", secs

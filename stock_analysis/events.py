from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

ITEMS = {
    "1.01": ("Material agreement signed", "watch"), "1.02": ("Material agreement terminated", "watch"),
    "1.03": ("Bankruptcy / receivership", "red"), "2.01": ("Acquisition or disposition completed", "watch"),
    "2.02": ("Earnings release", "info"), "2.03": ("New debt obligation", "watch"),
    "2.04": ("Debt acceleration / default trigger", "red"), "2.05": ("Restructuring / exit costs", "watch"),
    "2.06": ("Material impairment", "watch"), "3.01": ("Delisting / listing-standard notice", "red"),
    "3.02": ("Unregistered equity sale (dilution)", "watch"), "4.01": ("Auditor change", "watch"),
    "4.02": ("Prior financials should not be relied on", "red"), "5.01": ("Change in control", "watch"),
    "5.02": ("Officer / director change", "watch"), "5.07": ("Shareholder vote results", "info"),
}
FORMS = {
    "NT 10-K": ("Late annual report notice", "red"), "NT 10-Q": ("Late quarterly report notice", "red"),
    "S-1": ("Stock offering registration", "watch"), "S-3": ("Shelf registration (can issue stock)", "watch"),
    "424B5": ("Prospectus supplement (stock/debt offering)", "watch"), "424B4": ("Offering prospectus", "watch"),
    "424B3": ("Prospectus", "info"), "SC 13D": ("5%+ holder, active intent", "watch"),
    "SC 13D/A": ("5%+ holder update, active intent", "watch"), "SC TO-T": ("Tender offer for the stock", "watch"),
    "SC 14D9": ("Response to a tender offer", "watch"), "DEFM14A": ("Merger proxy", "watch"),
    "PREM14A": ("Preliminary merger proxy", "watch"), "S-4": ("Merger registration", "watch"),
    "425": ("Merger communication", "watch"),
}


@dataclass(frozen=True)
class Event:
    date: str
    form: str
    label: str
    severity: str          # "red" | "watch" | "info"


def recent_events(subs: dict, today: date, days: int = 180) -> list[Event]:
    """Notable recent SEC filings, newest first: deals, offerings, red-flag notices."""
    rec = ((subs or {}).get("filings") or {}).get("recent") or {}
    forms, dates, items = rec.get("form", []), rec.get("filingDate", []), rec.get("items", [])
    cutoff = (today - timedelta(days=days)).isoformat()
    out: list[Event] = []
    for i, form in enumerate(forms):
        d = dates[i] if i < len(dates) else ""
        if d < cutoff:
            continue
        if form.startswith("8-K"):
            for code in (items[i] if i < len(items) else "").split(","):
                code = code.strip()
                if code in ITEMS and ITEMS[code][1] != "info":
                    out.append(Event(d, f"8-K {code}", ITEMS[code][0], ITEMS[code][1]))
        elif form in FORMS:
            out.append(Event(d, form, FORMS[form][0], FORMS[form][1]))
    return sorted(out, key=lambda e: e.date, reverse=True)

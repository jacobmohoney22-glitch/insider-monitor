from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import date, timedelta

# 8-K item number -> (label, severity). Item numbers only: the filing text is not read.
ITEMS = {
    "1.01": ("Material agreement signed", "watch"), "1.02": ("Material agreement terminated", "watch"),
    "1.03": ("Bankruptcy / receivership", "red"), "1.05": ("Cybersecurity incident", "watch"),
    "2.01": ("Acquisition or disposition completed", "watch"),
    "2.02": ("Earnings release", "info"), "2.03": ("New debt obligation", "watch"),
    "2.04": ("Debt acceleration / default trigger", "red"), "2.05": ("Restructuring / exit costs", "watch"),
    "2.06": ("Material impairment", "watch"),
    # 3.01 also covers a voluntary move to another exchange, so it is red but NOT an automatic override
    "3.01": ("Delisting notice or listing transfer (check which)", "red"),
    "3.02": ("Unregistered equity sale (dilution)", "watch"), "3.03": ("Shareholder rights changed", "watch"),
    "4.01": ("Auditor change (resigned or dismissed: check)", "watch"),
    "4.02": ("Prior financials should not be relied on", "red"), "5.01": ("Change in control", "watch"),
    "5.02": ("Officer / director change", "watch"), "5.07": ("Shareholder vote results", "info"),
}
# exact form types
FORMS = {
    "NT 10-K": ("Late annual report notice", "red"), "NT 10-Q": ("Late quarterly report notice", "red"),
    "NT 10-K/A": ("Late annual report notice", "red"), "NT 10-Q/A": ("Late quarterly report notice", "red"),
    "25-NSE": ("Exchange is delisting the stock", "red"), "25": ("Delisting (Form 25)", "red"),
    "15-12B": ("Deregistering the stock", "red"), "15-12G": ("Deregistering the stock", "red"),
    "15-15D": ("Suspending SEC reporting", "red"),
    "424B3": ("Prospectus", "info"),
    "SC TO-T": ("Tender offer for the stock", "watch"), "SC 14D9": ("Response to a tender offer", "watch"),
    "DEFM14A": ("Merger proxy", "watch"), "PREM14A": ("Preliminary merger proxy", "watch"),
    "S-4": ("Merger registration", "watch"), "425": ("Merger communication", "watch"),
}
# form-type prefixes (catch amendments and variants such as S-3ASR, S-1/A, 424B2, 424B7)
PREFIXES = (
    ("S-1", "Stock offering registration", "watch"), ("S-3", "Shelf registration (can issue stock)", "watch"),
    ("424B", "Prospectus supplement (stock/debt offering)", "watch"),
    ("SC 13D", "5%+ holder, active intent", "watch"),
    ("SCHEDULE 13D", "5%+ holder, active intent", "watch"),      # EDGAR form name since the Dec 2024 XML switch
)
OFFERING_PREFIXES = ("S-1", "S-3", "424B")
# events that force the risk band to High no matter what the points say
OVERRIDE_KEYS = {"8-K 1.03", "8-K 2.04", "8-K 4.02", "NT 10-K", "NT 10-Q", "NT 10-K/A", "NT 10-Q/A",
                 "25-NSE", "25", "15-12B", "15-12G", "15-15D", "GOING CONCERN"}


@dataclass(frozen=True)
class Event:
    date: str
    form: str
    label: str
    severity: str          # "red" | "watch" | "info"

    @property
    def override(self) -> bool:
        return self.form in OVERRIDE_KEYS

    @property
    def is_offering(self) -> bool:
        return self.form.startswith(OFFERING_PREFIXES) or self.form == "8-K 3.02"


def classify_form(form: str):
    if form in FORMS:
        return FORMS[form]
    for prefix, label, sev in PREFIXES:
        if form.startswith(prefix):
            return label, sev
    return None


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
        else:
            c = classify_form(form)
            if c and c[1] != "info":
                out.append(Event(d, form, c[0], c[1]))
    return sorted(out, key=lambda e: e.date, reverse=True)


# ------------------------------------------------------------------------------------------
# Going-concern check: read the latest 10-K / 10-Q and look for a *stated* substantial doubt.
_POSITIVE = re.compile(r"\b(raises?|raised|there is|there exists?|exists?|existed|is)\s+(a\s+)?substantial doubt", re.I)
_HEDGED = re.compile(r"\b(no|not|alleviat\w*|if|may|might|could|would|whether|unless|absent|mitigat\w*)\b", re.I)


def latest_report(subs: dict, today: date, max_age_days: int = 460):
    """(date, form, accession, primary document) of the newest 10-K or 10-Q, or None."""
    rec = ((subs or {}).get("filings") or {}).get("recent") or {}
    cutoff = (today - timedelta(days=max_age_days)).isoformat()
    rows = [(d, f, a, p) for d, f, a, p in zip(rec.get("filingDate", []), rec.get("form", []),
                                               rec.get("accessionNumber", []), rec.get("primaryDocument", []))
            if f in ("10-K", "10-Q", "10-K/A", "10-KT") and d >= cutoff and p]
    return max(rows, default=None)


def going_concern_sentence(doc: str) -> str | None:
    """The first sentence that states substantial doubt about continuing as a going concern.
    Sentences that deny or hedge it ("no substantial doubt", "may raise", "if we cannot") are ignored."""
    text = html.unescape(re.sub(r"<[^>]+>", " ", doc or ""))
    text = re.sub(r"\s+", " ", text)
    for sentence in re.split(r"(?<=[.;])\s+", text):
        low = sentence.lower()
        if "substantial doubt" not in low or "going concern" not in low or len(sentence) > 600:
            continue
        if _POSITIVE.search(sentence) and not _HEDGED.search(sentence):
            return sentence.strip()
    return None

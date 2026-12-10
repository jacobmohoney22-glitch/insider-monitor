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
    accession: str = ""    # where the filing lives on EDGAR (used to read 8-K text)
    doc: str = ""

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
    accs, docs = rec.get("accessionNumber", []), rec.get("primaryDocument", [])
    cutoff = (today - timedelta(days=days)).isoformat()
    out: list[Event] = []
    for i, form in enumerate(forms):
        d = dates[i] if i < len(dates) else ""
        if d < cutoff:
            continue
        acc, doc = (accs[i] if i < len(accs) else ""), (docs[i] if i < len(docs) else "")
        if form.startswith("8-K"):
            for code in (items[i] if i < len(items) else "").split(","):
                code = code.strip()
                if code in ITEMS and ITEMS[code][1] != "info":
                    out.append(Event(d, f"8-K {code}", ITEMS[code][0], ITEMS[code][1], acc, doc))
        else:
            c = classify_form(form)
            if c and c[1] != "info":
                out.append(Event(d, form, c[0], c[1], acc, doc))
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


# ------------------------------------------------------------------------------------------
# Reading 8-K text for auditor changes (item 4.01) and officer changes (item 5.02).
READ_ITEMS = ("8-K 4.01", "8-K 5.02")
_OFFICERS = (("CEO", re.compile(r"chief executive officer|\bCEO\b", re.I)),
             ("CFO", re.compile(r"chief financial officer|principal financial officer|\bCFO\b", re.I)),
             ("chief accounting officer", re.compile(r"chief accounting officer|principal accounting officer", re.I)),
             ("COO", re.compile(r"chief operating officer|\bCOO\b", re.I)),
             ("President", re.compile(r"(?<!vice )(?<!vice-)\bpresident\b", re.I)),
             ("CIO", re.compile(r"chief investment officer|\bCIO\b", re.I)),
             ("chief development officer", re.compile(r"chief development officer", re.I)),
             ("chief administrative officer", re.compile(r"chief administrative officer", re.I)),
             ("general counsel", re.compile(r"general counsel|chief legal officer", re.I)))
_BOARD = re.compile(r"\b(directors?|boards? of directors|chairman|chairwoman|chair of the board)\b", re.I)
_LEAVE = re.compile(r"\b(resign\w*|terminat\w*|step(ped|s)? down|stepping down|depart\w*|separat\w*|removed|"
                    r"will not continue|ceas\w* (to serve|serving)|left the company)\b", re.I)
_RETIRE = re.compile(r"\bretir\w*", re.I)
_TRANSITION = re.compile(r"\btransition\w*\s+(from|to)\b|\bwill (move|transition) to\b", re.I)
_APPOINT = re.compile(r"\b(appoint\w*|elect(ed|ion)|named|promot\w*|hired|join\w*)\b", re.I)
# hypothetical / contract language ("if his employment is terminated...", "'Good reason' generally includes ...")
_IF = re.compile(r"\b(if|in the event|would|should|entitled|severance|unless|in connection with any|good reason|"
                 r"for cause|without cause|generally (includes?|means)|is defined|shall mean|employment agreement provides)\b", re.I)
_SUDDEN = re.compile(r"effective immediately|with immediate effect", re.I)
# the item's own title ("Item 5.02 Departure of Directors or Certain Officers; Election of Directors; ...")
_HEADING = re.compile(r"departure of directors or (certain )?(principal )?officers|item\s*5\.02", re.I)
KEY_OFFICERS = ("CEO", "CFO")                    # only these leaving is a red flag
# why they left: for another job (orderly) vs. removed / no reason / immediate
_FOR_ROLE = re.compile(r"accept\w*\s+(?:another|an|a new|a)\s+(?:\w+\s+)?(?:opportunity|position|role)|"
                       r"to pursue (?:other|another|a new|new)|another (?:opportunity|position|role)|"
                       r"(?:new|another) (?:role|position) (?:at|with)", re.I)
_REMOVED = re.compile(r"\b(terminat\w*|removed|dismiss\w*|for cause)\b", re.I)
REAFFIRM = re.compile(r"\breaffirm\w*[^.;]{0,80}\b(outlook|guidance)|\b(outlook|guidance)[^.;]{0,40}\breaffirmed", re.I)


def _roles_near(x: str, at: int, end: int) -> list[str]:
    """The officer role(s) a verb at x[at:end] is about: the nearest role after it (within 90 characters,
    as in 'resigned as Chief Financial Officer'), else the nearest before it (within 110, as in
    'the Company's CFO, informed the Board of her resignation'). Roles named next to each other
    ('President and Chief Executive Officer') count together."""
    hits = []
    for name, rx in _OFFICERS:
        for m in rx.finditer(x):
            hits.append((m.start(), m.end(), name))
    after = sorted((h for h in hits if 0 <= h[0] - end <= 90), key=lambda h: h[0])
    before = sorted((h for h in hits if 0 <= at - h[1] <= 110), key=lambda h: -h[1])
    pick = after or before
    if not pick:
        return []
    first = pick[0]
    near = [h for h in hits if abs(h[0] - first[0]) <= 35]
    return list(dict.fromkeys(h[2] for h in sorted(near)))


def _sentences(doc: str) -> list[str]:
    text = html.unescape(re.sub(r"<[^>]+>", " ", doc or ""))
    text = re.sub(r"\s+", " ", text)
    return [x.strip() for x in re.split(r"(?<=[.;])\s+", text) if 20 < len(x) < 800]


def classify_auditor_change(doc: str) -> tuple[str, str] | None:
    """(label, severity) for an 8-K item 4.01, or None if the text doesn't say."""
    every = _sentences(doc)
    sents = [x for x in every if re.search(r"accounting firm|auditor|accountant", x, re.I)]
    text = " ".join(sents)
    disagreement = any(re.search(r"\bdisagreements?\b", x, re.I)
                       and not re.search(r"\b(no|not|were no|was no|any|if)\b", x, re.I) for x in every)
    if disagreement:
        return "Auditor change with a reported disagreement", "red"
    if re.search(r"\bresign\w*|declined to stand for re-?(appointment|election)|will not stand for re-?(appointment|election)", text, re.I):
        return "Auditor resigned", "red"
    if re.search(r"\bdismiss\w*", text, re.I):
        return "Company dismissed its auditor (usually a routine switch)", "watch"
    return None


def classify_officer_change(doc: str) -> tuple[str, str] | None:
    """(label, severity) for an 8-K item 5.02. Only a CEO or CFO leaving is "red"; other departures,
    retirements, role changes and appointments are "watch". Contract definitions ("good reason"),
    hypotheticals and biographies of other jobs are ignored, and each verb is tied to the role it is
    about, so "reports to the Chief Executive Officer" is not read as the CEO leaving."""
    leaving, retiring, moving, joining, board, sudden = [], [], [], [], [], False
    for x in _sentences(doc):
        if _IF.search(x) or _HEADING.search(x):
            continue
        m = _LEAVE.search(x)
        if m and _TRANSITION.search(x):            # "ceased serving as CIO and transitioned to Advisor"
            moving += _roles_near(x, m.start(), m.end())[:1]
            continue
        if m:
            roles = _roles_near(x, m.start(), m.end())
            if roles:
                leaving += roles
                sudden = sudden or bool(_SUDDEN.search(x))
            elif _BOARD.search(x):
                board.append("left")
            continue
        m = _RETIRE.search(x)
        if m:
            roles = _roles_near(x, m.start(), m.end())
            if roles:
                retiring += roles
            elif _BOARD.search(x):
                board.append("retiring")
            continue
        m = _TRANSITION.search(x)
        if m:
            roles = _roles_near(x, m.start(), m.end())
            moving += roles[:1]
            continue
        m = _APPOINT.search(x)
        if m and not re.search(r"\binterim\b", x, re.I):
            roles = _roles_near(x, m.start(), m.end())
            if roles:
                joining += roles
            elif _BOARD.search(x):
                board.append("joined")
    order = [name for name, _ in _OFFICERS]
    top = lambda rs: [r for r in order if r in rs]
    if top(leaving):
        who = " and ".join(top(leaving)[:2])
        key = set(KEY_OFFICERS) & set(leaving)
        text = " ".join(_sentences(doc))
        reaffirmed = ", outlook reaffirmed" if REAFFIRM.search(text) else ""
        if _FOR_ROLE.search(text) and not _REMOVED.search(text):
            calm = " (no disagreement)" if re.search(r"not (?:the result of|related to|due to) any disagreement", text, re.I) else ""
            return f"{who} left for another role{calm}{reaffirmed}", "watch"
        if _REMOVED.search(text) and not re.search(r"without cause|for good reason", text, re.I):
            return f"{who} removed{' (effective immediately)' if sudden else ''}{reaffirmed}", "red" if key else "watch"
        return (f"{who} resigned, no reason given" + (" (effective immediately)" if sudden else "") + reaffirmed,
                "red" if key else "watch")
    if top(retiring):
        return f"{' and '.join(top(retiring)[:2])} retiring", "watch"
    if top(joining):
        return f"New {' and '.join(top(joining)[:2])} appointed", "watch"
    if top(moving):
        return f"{' and '.join(top(moving)[:2])} moved to another role", "watch"
    for kind, label in (("left", "Director left the board"), ("retiring", "Director retiring from the board"),
                        ("joined", "New director joined the board")):
        if kind in board:
            return label, "watch"
    return None


def refine_event(e: Event, doc: str) -> Event:
    """Replace an item-number label with what the 8-K text actually says (if it says)."""
    got = classify_auditor_change(doc) if e.form == "8-K 4.01" else (
        classify_officer_change(doc) if e.form == "8-K 5.02" else None)
    if not got:
        return e
    return Event(e.date, e.form, got[0], got[1], e.accession, e.doc)

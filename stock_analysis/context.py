"""Context around an insider buy that changes how much it means.

* what changed since the last balance sheet (deals closed, new debt): the financials are STALE
* company news in the 10 days before the buy, and how far the stock had already moved
* withdrawn or cut guidance in recent press releases
* who the buyers really are (chairman? on the board because of an investment deal?)
* what kind of REIT a REIT is, so it can be compared with the right peers
Everything here reads SEC filings only. Each helper is pure (text or dicts in, answer out) so it can
be tested without the network; analyze() does the fetching.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

# 8-K items that count as company news before a buy
NEWS_ITEMS = {"1.01": "material agreement (deal) signed", "1.02": "material agreement ended",
              "2.01": "acquisition or sale completed", "2.02": "earnings release", "2.03": "new debt",
              "2.05": "restructuring", "2.06": "impairment", "3.02": "unregistered share sale",
              "5.01": "change in control", "5.02": "executive / board change", "7.01": "investor update / press release",
              "8.01": "company announcement"}
DEAL_ITEMS = {"1.01", "2.01", "5.01", "8.01"}              # news that can move a stock on its own
PRESS_ITEMS = {"2.02", "7.01", "8.01", "5.02", "1.01"}     # 8-Ks that usually carry a press release (exhibit 99)
CHANGE_ITEMS = {"2.01": "acquisition or sale completed", "2.03": "new debt", "3.02": "unregistered share sale",
                "5.01": "change in control"}


SENTENCE_END = re.compile(r"(?<!\s[A-Z]\.)(?<!\bMr\.)(?<!\bMs\.)(?<!\bDr\.)(?<!\bJr\.)(?<!\bSr\.)(?<!\bMrs\.)(?<!\bInc\.)(?<!\bNo\.)(?<=[.;])\s+")


def sentences(t: str) -> list[str]:
    return SENTENCE_END.split(t or "")


def text_of(doc: str) -> str:
    t = html.unescape(re.sub(r"<[^>]+>", " ", doc or ""))
    t = re.sub(r"[\u200b\u200c\u200d\ufeff]", " ", t)          # zero-width spaces used as table padding
    return re.sub(r"\s+", " ", t)


def _rows(subs: dict):
    rec = ((subs or {}).get("filings") or {}).get("recent") or {}
    keys = ("filingDate", "form", "items", "accessionNumber", "primaryDocument")
    cols = [rec.get(k, []) for k in keys]
    n = len(cols[1])
    for i in range(n):
        yield tuple(c[i] if i < len(c) else "" for c in cols)


# ---------------------------------------------------------------- changes since the balance sheet
def changes_since(subs: dict, since: str | None, today: date) -> list[tuple[str, str]]:
    """(date, what) for deals closed, new debt, share sales and control changes filed after the
    balance-sheet date (original 8-Ks only; amendments re-report the same deal)."""
    if not since:
        return []
    out = []
    for d, form, items, _, _ in _rows(subs):
        if form != "8-K" or not d or d <= since or d > today.isoformat():
            continue
        for code in str(items).split(","):
            code = code.strip()
            if code in CHANGE_ITEMS:
                out.append((d, CHANGE_ITEMS[code]))
    return sorted(set(out))


def describe_changes(changes: list[tuple[str, str]]) -> str:
    by: dict[str, list[str]] = {}
    for d, what in changes:
        by.setdefault(what, []).append(d)
    return "; ".join(f"{what} ({', '.join(sorted(ds))})" for what, ds in by.items())


# ---------------------------------------------------------------- news before the buy
@dataclass
class NewsCheck:
    events: list[tuple[str, str]] = field(default_factory=list)   # (date, what), newest first
    prior_ret: float | None = None       # stock move over the 5 trading days before the first buy
    since_ret: float | None = None       # from the close before the first buy to the latest close

    @property
    def deal_news(self) -> bool:
        """News that can move a stock by itself: deals, announcements, a CEO/CFO leaving (not routine
        earnings or board changes)."""
        routine = {NEWS_ITEMS["2.02"], NEWS_ITEMS["5.02"], NEWS_ITEMS["7.01"]}
        return any(w not in routine and not re.search(r"^(New |Director )", w) or key_exit(w)
                   for _, w in self.events)


def key_exit(label: str) -> bool:
    return bool(re.search(r"\b(CEO|CFO)\b.*\b(left|resigned|removed|retiring)", label or ""))


def news_before(subs: dict, first_buy: str, bars, days: int = 10, labels: dict | None = None) -> NewsCheck:
    """`labels` maps (date, item) to what the 8-K text actually said (e.g. "CEO left for another role")."""
    labels = labels or {}
    out = NewsCheck()
    if not first_buy:
        return out
    lo = (date.fromisoformat(first_buy) - timedelta(days=days)).isoformat()
    seen = set()
    for d, form, items, _, _ in _rows(subs):
        if form != "8-K" or not (lo <= d <= first_buy):
            continue
        for code in str(items).split(","):
            code = code.strip()
            if code in NEWS_ITEMS and (d, code) not in seen:
                seen.add((d, code))
                out.events.append((d, labels.get((d, code), NEWS_ITEMS[code])))
    out.events.sort(reverse=True)
    if bars:
        before = [b for b in bars if b.date < first_buy]
        if len(before) >= 6:
            out.prior_ret = before[-1].close / before[-6].close - 1
        if before:
            out.since_ret = bars[-1].close / before[-1].close - 1
    return out


# ---------------------------------------------------------------- guidance
_GUIDE_CUT = re.compile(
    r"\b(withdr[ae]w\w*|suspend\w*|lower\w*|reduc\w*|cut\w*|no longer (?:provid|expect)\w*)\b[^.;]{0,80}\b(guidance|outlook)\b"
    r"|\b(guidance|outlook)\b[^.;]{0,60}\b(withdrawn|suspended|lowered|reduced)\b", re.I)
_GUIDE_NOT = re.compile(r"\b(reaffirm\w*|rais\w*|increas\w*|maintain\w*|reiterat\w*)\b", re.I)


def guidance_change(texts: list[tuple[str, str]]) -> tuple[str, str] | None:
    """(date, sentence) of the newest press release that withdraws or lowers guidance."""
    for d, t in sorted(texts, reverse=True):
        for s in sentences(t):
            if len(s) < 600 and _GUIDE_CUT.search(s) and not _GUIDE_NOT.search(s):
                return d, s.strip()[:200]
    return None


# ---------------------------------------------------------------- who the buyers are
_SUFFIX = {"jr", "sr", "ii", "iii", "iv", "md", "phd"}


def name_parts(form4_name: str) -> tuple[str, str] | None:
    """Form 4 names are 'Last First Middle' ('Borba George A Jr', 'HAWKINS PHILIP L')."""
    toks = [t for t in re.split(r"[\s,]+", form4_name or "") if t and t.lower().strip(".") not in _SUFFIX]
    if len(toks) < 2:
        return None
    return toks[1].title(), toks[0].title()


# nicknames used in press releases ("said Bill Donnelly, Chair of the Board")
NICKNAMES = {"william": ["bill", "will", "billy"], "robert": ["bob", "rob", "bobby"], "james": ["jim", "jimmy", "jamie"],
             "michael": ["mike"], "thomas": ["tom"], "richard": ["rick", "dick", "rich"], "david": ["dave"],
             "joseph": ["joe"], "christopher": ["chris"], "daniel": ["dan"], "stephen": ["steve"], "steven": ["steve"],
             "edward": ["ed", "ted"], "jeffrey": ["jeff"], "anthony": ["tony"], "kenneth": ["ken"],
             "lawrence": ["larry"], "patrick": ["pat"], "matthew": ["matt"], "andrew": ["andy", "drew"],
             "ronald": ["ron"], "donald": ["don"], "gregory": ["greg"], "timothy": ["tim"], "nicholas": ["nick"],
             "benjamin": ["ben"], "samuel": ["sam"], "charles": ["chuck", "charlie"], "frederick": ["fred"],
             "katherine": ["kate", "kathy", "katie"], "elizabeth": ["liz", "beth", "betsy"], "susan": ["sue"],
             "jennifer": ["jen", "jenny"], "margaret": ["peggy", "maggie"], "patricia": ["pat", "patty"]}
_CHAIR_AFTER = re.compile(r"^[\s,]*(?:(?:jr|sr|ii|iii|iv)\.?[\s,]*)?(?:\d{2}[\s,]+)?(?:(?:the\s+)?(?:company'?s\s+|our\s+)?)"
                          r"(?:(executive|non-executive|independent)\s+)?(chair(?:man|woman|person)?)\b"
                          r"(?!\s+of\s+the\s+(?!boards?\b)[\w&,\s]{0,40}?committee)", re.I)
# title BEFORE the name only in unambiguous forms ("Chairman of the Board, Jane Doe", "Executive Chairman Jane
# Doe"); a bare "Chair Jane Doe" is usually the end of the previous person's "Audit Committee Chair" in a table
# "...Donnelly has served as Chair of the Board since March 2025", "...currently serves as Chair of our Board"
_CHAIR_SERVES = re.compile(r"^[^.;]{0,60}?\b(?:serves|served|serving|appointed|named|elected)\s+as\s+(?:the\s+|our\s+)?"
                           r"(?:(executive|non-executive|independent)\s+)?chair(?:man|woman|person)?"
                           r"(?:\s+of\s+(?:the|our)\s+board(?:\s+of\s+directors)?)?\b"
                           r"(?!\s+of\s+(?:the\s+)?board\s+of\s+directors\s+of\b)(?!\s+of\s+[A-Z])"
                           r"(?!\s+of\s+the\s+(?!boards?\b)[\w&,\s]{0,40}?committee)", re.I)
_CHAIR_BEFORE = re.compile(r"(?<!vice )(?<!vice-)\b(?:(executive)\s+chair(?:man|woman|person)?|"
                           r"chair(?:man|woman|person)?\s+of\s+the\s+boards?(?:\s+of\s+directors)?|board\s+chair)\s*,\s*$", re.I)
# (a comma is required: in a table "Jeffrey Busch 68 Chairman of the Board Mark Decker" the title belongs
#  to the person BEFORE it)
_INVESTOR = re.compile(
    r"\b(designee|designated by|nominated by|nominee of|board (?:nomination|designation) right|investor rights agreement|"
    r"in connection with (?:the |its |their |such )?(?:issuances?|investment|purchase|financing|private placement|"
    r"preferred|transaction|closing)|pursuant to (?:the |an? )?(?:investment|securities purchase|stock purchase|"
    r"investor|nomination) agreement)", re.I)


@dataclass
class RoleInfo:
    chair: str = ""            # "Chairman", "Executive Chairman", ... when a filing names them so
    investor: str = ""         # sentence tying their board seat to an investment deal


def find_roles(form4_name: str, texts: list[tuple[str, str]]) -> RoleInfo:
    """Look for the buyer by name in recent filings (newest first)."""
    info = RoleInfo()
    np_ = name_parts(form4_name)
    if not np_:
        return info
    first, last = np_
    firsts = [first] + [n.title() for n in NICKNAMES.get(first.lower(), [])]
    alt = "|".join(re.escape(f) for f in firsts)
    full = re.compile(rf"\b(?:{alt})\s+(?:[A-Z]\.?\s+){{0,2}}{re.escape(last)}\b", re.I)
    short = re.compile(rf"\b(?:Mr|Ms|Mrs|Dr)\.?\s+{re.escape(last)}\b")
    for _, t in sorted(texts, reverse=True):
        for m in full.finditer(t):
            if not info.chair:
                tail = t[m.end():m.end() + 140]
                after = _CHAIR_AFTER.match(tail[:80])
                if after and not re.match(r"\s+of\s+the\s+boards?\b", tail[after.end():], re.I) \
                        and re.search(r"\b(committee|member)\b", tail[after.end():after.end() + 45], re.I):
                    after = None              # a committee table: "Carla T. Tharp Chair Member AUDIT COMMITTEE"
                before = _CHAIR_BEFORE.search(t[max(0, m.start() - 60):m.start()])
                serves = _CHAIR_SERVES.match(t[m.end():m.end() + 160])
                hit = after or before or serves
                if hit:
                    kind = (hit.group(1) or "").lower()
                    info.chair = "Executive Chair" if kind == "executive" else "Chair"
        if not info.investor:
            for s in sentences(t):
                if len(s) < 700 and (full.search(s) or short.search(s)) and _INVESTOR.search(s) \
                        and re.search(r"\b(board|director)", s, re.I):
                    info.investor = s.strip()[:220]
                    break
        if info.chair and info.investor:
            break
    return info


# ---------------------------------------------------------------- what kind of REIT
REIT_TYPES = (
    ("healthcare", ("senior housing", "seniors housing", "medical office", "skilled nursing", "health care",
                    "healthcare", "post-acute", "outpatient", "assisted living")),
    ("industrial", ("industrial", "warehouse", "logistics", "distribution center")),
    ("office", ("office building", "office properties", "office space", "office portfolio")),
    ("residential", ("multifamily", "apartment", "single-family rental")),
    ("retail", ("shopping center", "retail center", "grocery-anchored", "outlet center")),
    ("net lease", ("net lease", "net-lease")),
    ("self-storage", ("self-storage", "self storage")),
    ("lodging", ("hotel", "lodging", "resort")),
    ("data center", ("data center",)),
    ("mortgage", ("agency rmbs", "mortgage-backed securities", "commercial mortgage loans", "residential mortgage loans")),
)


def reit_type(doc_text: str) -> str | None:
    low = (doc_text or "").lower()
    if not low:
        return None
    counts = [(sum(low.count(w) for w in words), name) for name, words in REIT_TYPES]
    best = max(counts)
    return best[1] if best[0] >= 5 else None

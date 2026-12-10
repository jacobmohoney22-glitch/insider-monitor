"""The compact alert: one Telegram message of about 10-14 lines, for one reader who knows the system.

Every number that affects the decision is kept; words, disclaimers, data-source notes and passing checks
are dropped. DETAIL=full shows the long report instead (for debugging).
"""
from __future__ import annotations

import html
import re
from datetime import date, timedelta

from .context import key_exit
from .verdict import OK, INFO, STOP, WARN, decide, md, news_hit, short_name, top_buyer

ROLE_ABBR = ((r"\b(ceo|chief executive)", "CEO"), (r"\b(cfo|chief financial)", "CFO"),
             (r"\b(coo|chief operat\w*)", "COO"), (r"\b(cio|chief investment)", "CIO"),
             (r"(?<!vice )(?<!vice-)\bpresident\b", "Pres"), (r"\bexecutive chair", "ExecChair"),
             (r"(?<!vice )(?<!vice-)\bchair", "Chair"), (r"\bvice chair", "ViceChair"),
             (r"\bchief (\w)\w* officer", None), (r"\b(evp|svp|vp)\b", None),
             (r"\bdirector\b", "Dir"), (r"10% owner", "10%"))


def _e(s) -> str:
    return html.escape(str(s or ""), quote=False)


def money(x: float | None) -> str:
    if x is None:
        return "n/a"
    a, sign = abs(x), "-" if x < 0 else ""
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if a >= div:
            v = a / div
            return f"{sign}${v:,.{0 if v >= 100 else 1}f}{suf}".replace(".0" + suf, suf)
    return f"{sign}${a:,.0f}"


def pc(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:+.0f}%"


def px(x: float | None) -> str:
    return "n/a" if x is None else (f"{x:,.2f}" if x < 1000 else f"{x:,.0f}")


def role_abbr(role: str, chair: str = "") -> str:
    out = []
    low = (role or "").lower()
    for rx, ab in ROLE_ABBR:
        m = re.search(rx, low)
        if not m:
            continue
        if ab is None:
            ab = f"C{m.group(1).upper()}O" if rx.startswith(r"\bchief (") else m.group(1).upper()
        if ab not in out:
            out.append(ab)
    if chair and not any("Chair" in x for x in out):
        out.insert(0, "ExecChair" if chair.lower().startswith("exec") else "Chair")
    if any(x.startswith("C") and x.endswith("O") or x in ("Chair", "ExecChair", "Pres") for x in out):
        out = [x for x in out if x not in ("EVP", "SVP", "VP")]
    if len(out) > 1 and "Dir" in out:
        out.remove("Dir")                       # an officer or chair is a director anyway
    if "CEO" in out and "Pres" in out:
        out.remove("Pres")
    return "/".join(out[:3]) or (role or "?")[:12]


def _ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _span(dates) -> str:
    ds = sorted(set(dates))
    return md(ds[0]) if len(ds) == 1 else f"{md(ds[0])}–{md(ds[-1])}"


def _stale(price_date: str, today: str) -> bool:
    """True when a whole trading day is missing between the last close and today."""
    try:
        d, t = date.fromisoformat(price_date), date.fromisoformat(today)
    except ValueError:
        return False
    n, cur = 0, d + timedelta(days=1)
    while cur < t:
        n += cur.weekday() < 5
        cur += timedelta(days=1)
    return n >= 1


def short_label(label: str) -> str:
    """Filing labels for one line: 'CEO and President left for another role (no disagreement), outlook
    reaffirmed' -> 'CEO left for new role, outlook reaffirmed'."""
    t = re.sub(r"\b(CEO|CFO) and (President|COO)\b", r"\1", label or "")
    t = t.replace("left for another role", "left for new role").replace(" (no disagreement)", "")
    t = t.replace("resigned, no reason given", "resigned, no reason").replace("Acquisition or disposition completed", "deal closed")
    t = re.sub(r"(?i)material agreement(?: \(deal\))? signed", "deal signed", t).replace("New debt obligation", "new debt")
    t = t.replace("investor update / press release", "press release").replace("company announcement", "announcement")
    t = re.sub(r"Going-concern doubt stated in the (10-[KQ])[^(]*(?:\(check the wording\))?", r"going-concern doubt (\1)", t)
    t = t.replace("Late quarterly report notice", "late 10-Q notice").replace("Late annual report notice", "late 10-K notice")
    t = t.replace("Prior financials should not be relied on", "restatement (4.02)")
    t = re.sub(r"\((\d{4})-(\d{2})-(\d{2})\)", lambda m: f"{int(m.group(2))}/{int(m.group(3))}", t)
    return re.sub(r"\s+", " ", t).strip()


RISK_SHORT = ((r"^Cash and short-term investments cover only (\d+) months.*", r"runway \1mo"),
              (r"^Cash and short-term investments cover about ([\d.]+) years.*", r"runway \1y"),
              (r"^Thinly traded.*", "thin"), (r"^Small company.*", "small cap"), (r"^Price damage.*", "price damage"),
              (r"^Reported a net loss.*", "net loss"), (r"^Operating cash flow is negative.*", "neg op cash"),
              (r"^Heavy debt: ([\d.]+)x.*", r"debt \1x eq"), (r"^Notable debt: ([\d.]+)x.*", r"debt \1x eq"),
              (r"^Share count grew (\d+%).*", r"shares +\1"), (r"^Revenue fell (\d+%).*", r"rev -\1"),
              (r"^Latest quarter revenue down (\d+%).*", r"Q rev -\1"), (r"^Red-flag filings.*", "red-flag filings"),
              (r"^Shelf / offering on file plus.*", "shelf+debt dilution"), (r"^Recent offering / shelf.*", "shelf on file"),
              (r"^Big changes since the.*", "stale BS (deals/debt)"), (r"^Dividend cut.*", "div cut"),
              (r"^Guidance withdrawn.*", "guidance cut"), (r"^Listing risk: price.*", "Px <$1 (listing)"),
              (r"^Listing risk: equity.*", "equity <$2.5M (listing)"),
              (r"^Very thin equity cushion.*", "thin equity"), (r"^Thin equity cushion.*", "thin equity"),
              (r"^Shareholder equity is zero or negative.*", "neg equity"))


def _risk_bits(flags) -> str:
    names = []
    for p, t in flags[:7]:
        head = None
        for rx, rep in RISK_SHORT:
            if re.match(rx, t):
                head = re.sub(rx, rep, t)
                break
        names.append(f"{(head or short_label(re.split(r'[:(]', t)[0].strip()))[:30]} +{p}")
    return " · ".join(names)


def _short_check(c, rep) -> str:
    """A failing check in a few words."""
    t = c.text
    if c.name == "Trend":
        return "below 50d avg"
    if c.name == "Liquidity":
        return t.replace("trades about ", "").replace(" a day (thin)", "/d thin")
    if c.name == "Entry price":
        m = re.search(r";\s*([+-]\d+%) vs (.+?)'s \$([\d.,]+)", t)
        blend = re.search(r"Px ([+-]\d+%) vs insiders' \$([\d.,]+)", t)
        out = []
        if blend:
            out.append(f"Px {blend.group(1)} vs ins ${blend.group(2)}")
        if m:
            out.append(f"{m.group(1)} vs {m.group(2)} ${m.group(3)}")
        return ", ".join(out) or t
    if c.name == "Timing":
        return short_label(t).replace(" in 5d before", " 5d before")
    if c.name == "Company changes":
        return (t.replace("acquisition or sale completed", "deals").replace(" since the ", " since ")
                .replace(" balance sheet (STALE)", " BS (STALE)").replace("shelf + new debt: dilution risk", "shelf+debt"))
    return t


def format_compact(rep, label: str = "INSIDER") -> str:
    sig, s, f, r, lv = rep.signal, rep.stats, rep.fundamentals, rep.risk, rep.levels
    w = rep.window
    trig = w.alert if w else sig
    v = decide(rep)
    L: list[str] = []

    # 1. what happened
    kind = {"cluster": "CLUSTER", "large": "LARGE BUY"}.get(trig.kind, "BUY")
    n_new = len({b.cik or b.name for b in trig.buyers})
    head = (f"🚨 <b>{_e(sig.ticker)}</b> {_e(rep.name)[:28]} · {kind} · {money(trig.total_usd)} by {n_new} "
            f"ins {_span([trig.first_date, trig.last_date])}")
    if w and (sig.total_usd > trig.total_usd + 1 or len(sig.buyers) > len(trig.buyers)):
        head += f" · {w.days}d: {len(sig.buyers)} ins {money(sig.total_usd)}"
    L.append(head)

    # 2. verdict line
    icon = {"CLEAN": "✅", "MIXED": "🟡", "RED FLAGS": "⛔"}[v.call]
    parts = [f"{icon} <b>{v.call}</b>"]
    if rep.conviction:
        parts.append(f"Buy {rep.conviction[0]} {({'Moderate': 'Mod'}).get(rep.conviction[1], rep.conviction[1])}")
    if r:
        band = {"Moderate": "Mod", "Elevated": "Elev", "Incomplete": "Incompl"}.get(r.band, r.band)
        parts.append(f"Risk {r.score} {'High*' if r.overrides else band}")
    if s and s.vol_ann is not None:
        parts.append(f"Vol {s.vol_ann:.0%}")
    if lv:
        parts.append(f"Stop {lv.stop_pct:+.0%}" + (" (wide)" if lv.too_volatile else ""))
    L.append(" · ".join(parts))

    # 3. problems only (passing checks are implied)
    stops = [c.text for c in v.checks if c.status == STOP and c.name != "Company risk"]
    reds = [e for e in rep.events if e.severity == "red" or e.override]
    stops += [f"{md(e.date)} {short_label(e.label)}" for e in reds[:4]]
    if rep.going_concern and not any("going" in x.lower() for x in stops):
        stops.append("going-concern doubt in latest report")
    if stops:
        L.append("⛔ " + _e(" · ".join(dict.fromkeys(stops))))
    skip = ("Insider buy", "Company risk", "Volatility")        # shown in the header line
    warns = [f"{c.name}: {_short_check(c, rep)}" for c in v.checks if c.status == WARN and c.name not in skip]
    if s and _stale(s.price_date, rep.today):
        warns.insert(0, f"Px stale (close {md(s.price_date)})")
    if warns:
        iso = lambda x: re.sub(r"\b\d{4}-(\d{2})-(\d{2})\b", lambda m: f"{int(m.group(1))}/{int(m.group(2))}", x)
        L.append("⚠️ " + _e(iso(" · ".join(warns))))

    # 4. one line per insider (new in this alert first, then earlier in the window)
    timing = {id(b): (first, nc) for b, first, nc in (getattr(rep, "timing", None) or [])}
    ctx = {id(b): c for b, c in zip(sig.buyers, rep.contexts)}
    new_ids = {x.cik for x in (w.rows if w else []) if x.new}
    rows_of = lambda b: [x for x in (w.rows if w else []) if x.cik in (b.cik, (b.cik or b.name).lower())]
    is_new = lambda b: not w or b.cik in new_ids or (b.cik or b.name).lower() in new_ids
    buyers = sorted(sig.buyers, key=lambda b: (not is_new(b), -b.usd))
    for b in buyers[:6]:
        c = ctx.get(id(b))
        info = rep.roles.get(b.name)
        rows = rows_of(b)
        amt = money(b.usd)
        if len(rows) > 1:
            new_usd = sum(x.usd for x in rows if x.new)
            amt += f" ({len(rows)} buys" + (f", {money(new_usd)} new" if 0 < new_usd < b.usd - 1 else "") + ")"
        bits = [f"{amt} @{px(b.price)}", _span([x.date for x in rows] or [b.date])]
        if c:
            if c.new_position:
                bits.append("new stake")
            elif c.pct_of_holdings is not None:
                bits.append(f"+{c.pct_of_holdings:.0%} hldg")
            note = "1st buy 12m" if c.prior_buys == 0 else f"{_ordinal(c.prior_buys + 1)} buy 12m"
            if c.prior_buys >= 3 and c.pct_of_holdings is not None and c.pct_of_holdings < 0.01:
                note += " (routine)"
            bits.append(note)
            if c.plan_10b5_1:
                bits.append("10b5-1 plan")
        tm = timing.get(id(b))
        if tm:
            first, nc = tm
            hit = news_hit(nc)
            if hit:
                d, x = hit
                try:
                    days = (date.fromisoformat(first) - date.fromisoformat(d)).days
                    bits.append(f"{days}d after {short_label(x).split(',')[0]} {md(d)}")
                except ValueError:
                    pass
        if info and info.investor:
            bits.append("investor seat")
        mark = "•" if is_new(b) else "◦"
        L.append(f"{mark} {_e(short_name(b.name))} ({_e(role_abbr(b.role, getattr(info, 'chair', '')))}) " + " · ".join(_e(x) for x in bits))
    if len(buyers) > 6:
        L.append(f"  +{len(buyers) - 6} more buyers")

    # 5. price, returns, company, risk, levels
    if s:
        bits = [f"Px ${px(s.price)} ({md(s.price_date)})"]
        priced = [b for b in trig.buyers if b.price]
        if priced:
            bp = sum(b.usd for b in priced) / max(sum(b.shares for b in priced), 1)
            bits.append(f"vs ins {pc(s.price / bp - 1)}")
        tb, words = top_buyer(rep)
        senior = tb is not None and role_abbr(tb.role, getattr(rep.roles.get(tb.name), "chair", "")) not in ("Dir", "10%")
        if senior and tb.price and len(sig.buyers) > 1:
            info = rep.roles.get(tb.name)
            bits.append(f"vs {role_abbr(tb.role, getattr(info, 'chair', '')).split('/')[0]} ${px(tb.price)} {pc(s.price / tb.price - 1)}")
        bits.append(f"52w {px(s.lo52)}–{px(s.hi52)} ({pc(s.from_high)})")
        bits.append(f"{money(s.avg_dollar_vol)}/d")
        if rep.market_cap:
            bits.append(f"Mcap {money(rep.market_cap)}")
        L.append(" · ".join(bits))
        rr = lambda x: "/".join(f"{(getattr(x, a) or 0) * 100:+.0f}" if getattr(x, a) is not None else "n/a"
                                for a in ("ret_1m", "ret_3m", "ret_1y"))
        line = f"Ret 1m/3m/1y: {rr(s)}%"
        from .sector import compare
        for bench in (rep.sector, getattr(rep, "sector_broad", None)):
            if bench:
                name = bench[1] if bench[0].startswith("peers") else bench[0]
                how = compare(s.ret_1m, bench[2].ret_1m, s.ret_3m, bench[2].ret_3m)
                tag = {"worse": " (behind)", "better": " (ahead)", "mixed": " (mixed)"}.get(how, "")
                line += f" · {_e(name)} {rr(bench[2])}%{tag}"
        L.append(line)
    if f:
        bits = []
        if f.revenue:
            bits.append(f"Rev {money(f.revenue)} {pc(f.rev_growth)}" if f.rev_growth is not None else f"Rev {money(f.revenue)}")
        ni = f.ni_ttm if f.ni_ttm is not None else f.net_income
        if ni is not None:
            bits.append(f"NI {money(ni)}{' 12m' if f.ni_ttm is not None else ''}")
        if rep.financial:
            if f.equity_to_assets is not None:
                bits.append(f"Eq/Assets {f.equity_to_assets:.1%}")
        else:
            if f.fcf is not None:
                bits.append(f"FCF {money(f.fcf)}")
            if f.liquid is not None or f.debt is not None:
                bits.append(f"cash {money(f.liquid)}/debt {money(f.debt)}")
        if f.share_growth is not None and abs(f.share_growth) >= 0.05:
            bits.append(f"shares {pc(f.share_growth)}")
        for k, val in (rep.valuation or {}).items():
            nm = {"P/E latest qtr x4": "P/E(q×4)", "P/E": "P/E", "P/FFO": "P/FFO"}.get(k, k)
            bits.append(f"{nm} {val:.1f}")
        if bits:
            L.append("Co: " + " · ".join(bits))
    if r and r.flags:
        L.append("Risk: " + _e(_risk_bits(r.flags)))
    if lv:
        tg = " · ".join(f"{m:g}R {px(p)}" + (" (>52w hi)" if s and p > s.hi52 else "") for m, p, _ in lv.targets)
        L.append(f"Lvls: stop {px(lv.stop)} ({lv.stop_pct:+.0%}) · {tg}" + (f" · review {md(lv.time_exit)}" if lv.time_exit else ""))
    if rep.issuer_type == "fund_or_trust":
        L.append("⚠️ Fund/trust, not an operating company")
    if not s:
        L.append("⚠️ No price data")
    return "\n".join(L)

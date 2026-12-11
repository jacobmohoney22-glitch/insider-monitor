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
    if "Pres" in out and any(x in out for x in ("EVP", "SVP", "VP")) and not any(x in out for x in ("CEO", "COO", "CFO")):
        out.remove("Pres")                      # "EVP & President, CC Services" runs a division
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


RISK_TEXT = (
    (r"^(?:Cash|Cash, short-term investments)[^:]*cover only (\d+) months.*", r"Cash covers ~\1 months of burn"),
    (r"^(?:Cash|Cash, short-term investments)[^:]*cover about ([\d.]+) years.*", r"Cash covers ~\1 years of burn"),
    (r"^Operating cash flow is negative.*", "Negative operating cash flow"),
    (r"^Share count grew (\d+%).*", r"Share count up \1"),
    (r"^Thinly traded: about \$([\d,]+).*", lambda m: f"Thinly traded (~{money(float(m.group(1).replace(',', '')))}/day)"),
    (r"^Small company: market cap about (\$[\d,]+M).*", r"Small company (\1 market cap)"),
    (r"^Price damage: (.*)", r"Price damage: \1"),
    (r"^Reported a net loss.*", "Net loss"),
    (r"^Net loss is hedge-driven: (.*)", r"Net loss is hedge-driven (\1)"),
    (r"^Net loss mostly from hedges: (.*)", r"Net loss mostly hedges (\1)"),
    (r"^Heavy debt: ([\d.]+)x equity.*", r"Heavy debt (\1x equity)"),
    (r"^Notable debt: ([\d.]+)x equity.*", r"Debt \1x equity"),
    (r"^Revenue fell (\d+%) last fiscal year(.*)", r"Revenue down \1 last year\2"),
    (r"^Latest quarter revenue down (\d+%) year over year(.*)", r"Quarterly revenue down \1 vs last year\2"),
    (r"^Shelf / offering on file plus.*", "Shelf filing plus new debt: dilution likely"),
    (r"^Recent offering / shelf filing.*", "Shelf / offering on file"),
    (r"^Big changes since the (\S+) balance sheet: (.*?)\. Debt.*", r"Since the \1 balance sheet: \2 (figures stale)"),
    (r"^Payout coverage (.*?): operating.*", r"Distributions not covered: \1"),
    (r"^Related-party deal.*", None),                     # shown with its sentence below
    (r"^Red-flag filings.*", None),                       # shown in the ⛔ line
    (r"^Listing risk: (.*)", r"Listing: \1"),
)


def risk_lines(rep) -> list[str]:
    out = []
    for p, text in (rep.risk.flags if rep.risk else []):
        line = text
        for rx, rp in RISK_TEXT:
            if re.match(rx, text):
                line = None if rp is None else re.sub(rx, rp, text)
                break
        if line:
            out.append(short_label(line))
    for d, s in rep.related[:1]:
        out.append(f"Related-party deal ({md(d)}): “{s[:150]}{'…' if len(s) > 150 else ''}”")
    for c in getattr(rep, "_verdict").checks:
        if c.status == WARN and c.name == "Company changes":
            extra = [x for x in c.text.split("; ") if "dividend cut" in x or "guidance" in x]
            out += [x[0].upper() + x[1:] for x in extra if x[:12].lower() not in " ".join(out).lower()]
    return list(dict.fromkeys(out))


def full_name(form4_name: str) -> str:
    """'GONCALVES CELSO LOURENCO' -> 'Celso Goncalves'; entities are kept as they are."""
    from .context import name_parts
    if re.search(r"\b(LLC|L\.?P\.?|Trust|Fund|Inc|Corp|Partners|Capital|Holdings|Ltd)\b", form4_name or "", re.I):
        return form4_name
    np_ = name_parts(form4_name)
    return f"{np_[0]} {np_[1]}" if np_ else form4_name


def _dates(ds) -> str:
    ds = sorted(set(ds))
    return f"on {md(ds[0])}" if len(ds) == 1 else f"{md(ds[0])}–{md(ds[-1])}"


def format_compact(rep, label: str = "INSIDER") -> str:
    """About 25 short lines in five sections, for reading on a phone."""
    sig, s, f, r, lv = rep.signal, rep.stats, rep.fundamentals, rep.risk, rep.levels
    w = rep.window
    trig = w.alert if w else sig
    v = decide(rep)
    rep._verdict = v
    B = lambda x: f"<b>{x}</b>"
    L: list[str] = []

    kind = {"cluster": "Cluster buy", "large": "Large buy"}.get(trig.kind, "Insider buy")
    name = rep.name.title() if rep.name.isupper() else rep.name
    L.append(f"🚨 {B(_e(sig.ticker))} · {_e(name)[:34]} · {kind}")
    icon = {"CLEAN": "✅", "MIXED": "🟡", "RED FLAGS": "⛔"}[v.call]
    top = [f"{icon} {B(v.call)}"]
    if rep.conviction:
        top.append(f"Buy {rep.conviction[0]} {rep.conviction[1]}")
    if r:
        top.append(f"Risk {r.score} {'High (red flag)' if r.overrides else r.band}")
    L.append(" · ".join(top))
    stops = [c.text for c in v.checks if c.status == STOP and c.name != "Company risk"]
    stops += [f"{short_label(e.label)} ({md(e.date)})" for e in rep.events if e.severity == "red" or e.override][:4]
    if rep.going_concern and not any("going" in x.lower() for x in stops):
        stops.append("Going-concern doubt in the latest report")
    if s and _stale(s.price_date, rep.today):
        L.append(f"⚠️ Price is stale (last close {md(s.price_date)})")
    for x in dict.fromkeys(stops):
        L.append("⛔ " + _e(x))

    # THE BUY
    n_new = len({b.cik or b.name for b in trig.buyers})
    L += ["", f"{B('THE BUY')} · {money(trig.total_usd)} by {n_new} insider{'s' if n_new != 1 else ''} "
              f"{_dates([trig.first_date, trig.last_date])}"]
    more = w and (sig.total_usd > trig.total_usd + 1 or len(sig.buyers) > len(trig.buyers))
    if more:
        n_w = len(sig.buyers)
        L.append(f"Last {w.days} days: " + (f"{n_w} insiders, " if n_w > 1 else "") + f"{money(sig.total_usd)}")
    timing = {id(b): (first, nc) for b, first, nc in (getattr(rep, "timing", None) or [])}
    hits = {}
    for b in sig.buyers:
        tm = timing.get(id(b))
        hits[id(b)] = news_hit(tm[1]) if tm else None
    shared = None
    found = [h for h in hits.values() if h]
    if len(sig.buyers) > 1 and found and len(found) == len(sig.buyers) and len(set(found)) == 1:
        shared = found[0]
    ctx = {id(b): c for b, c in zip(sig.buyers, rep.contexts)}
    new_ids = {x.cik for x in (w.rows if w else []) if x.new}
    is_new = lambda b: not w or b.cik in new_ids or (b.cik or b.name).lower() in new_ids
    rows_of = lambda b: [x for x in (w.rows if w else []) if x.cik in (b.cik, (b.cik or b.name).lower())]
    buyers = sorted(sig.buyers, key=lambda b: (not is_new(b), -b.usd))
    for b in buyers[:5]:
        info = rep.roles.get(b.name)
        role = role_abbr(b.role, getattr(info, "chair", ""))
        L.append(f"{'•' if is_new(b) else '◦'} {_e(full_name(b.name))} ({_e(role)})" + ("" if is_new(b) else " · earlier"))
        rows = rows_of(b)
        amt = f"{money(b.usd)} @ ${px(b.price)}"
        if len(rows) > 1:
            new_usd = sum(x.usd for x in rows if x.new)
            amt += f" · {len(rows)} buys" + (f" ({money(new_usd)} new)" if 0 < new_usd < b.usd - 1 else "")
            amt += f" {_dates([x.date for x in rows])}"
        elif len(set(x.date for x in (w.rows if w else []))) > 1:
            amt += f" {_dates([b.date])}"
        bits = [amt]
        c = ctx.get(id(b))
        if c:
            if c.new_position:
                bits.append("new stake")
            elif c.pct_of_holdings is not None:
                bits.append(f"{c.pct_of_holdings:+.0%} holdings")
            prog = rep.programs.get(b.name)
            if not prog:
                n = c.prior_buys + 1
                bits.append("1st buy in 12m" if n == 1 else f"{_ordinal(n)} buy in 12m" + (" (routine)" if n >= 4 and (c.pct_of_holdings or 1) < 0.01 else ""))
            if c.plan_10b5_1:
                bits.append("pre-set plan")
        h = hits.get(id(b))
        if h and not shared:
            first = timing[id(b)][0]
            try:
                bits.append(f"{(date.fromisoformat(first) - date.fromisoformat(h[0])).days}d after {short_label(h[1]).split(',')[0]} ({md(h[0])})")
            except ValueError:
                pass
        if info and info.investor:
            bits.append("board seat from an investment deal")
        L.append("  " + _e(" · ".join(bits)))
        prog = rep.programs.get(b.name)
        if prog:
            L.append(f"  Accumulation program: {prog[2]} buys in 12m at ~${px(prog[0])}–{px(prog[1])}")
    if len(buyers) > 5:
        L.append(f"  + {len(buyers) - 5} more")
    if shared:
        days = sorted({(date.fromisoformat(timing[id(b)][0]) - date.fromisoformat(shared[0])).days for b in sig.buyers})
        span = f"{days[0]}" if len(days) == 1 else f"{days[0]}–{days[-1]}"
        L.append(f"Note: {span} days after {_e(short_label(shared[1]))} ({md(shared[0])})")
    runs = [nc.prior_ret for _, _, nc in (getattr(rep, "timing", None) or []) if nc.prior_ret is not None and nc.prior_ret >= 0.08]
    if runs:
        L.append(f"⚠️ Stock was already up {max(runs):.0%} in the 5 days before the buying")

    # STOCK
    if s:
        L += ["", f"{B('STOCK')} · ${px(s.price)}"]
        bits = []
        if trig.buyers and any(b.price for b in trig.buyers):
            bp = sum(b.usd for b in trig.buyers if b.price) / max(sum(b.shares for b in trig.buyers if b.price), 1)
            bits.append(f"{_vs(s.price / bp - 1)} today's buy (${px(bp)})" if trig.last_date >= (rep.today or "")[:10] or len(trig.buyers) else "")
        if more and sig.buyers:
            wp = sum(b.usd for b in sig.buyers if b.price) / max(sum(b.shares for b in sig.buyers if b.price), 1)
            bits.append(f"{_vs(s.price / wp - 1)} {w.days}-day avg (${px(wp)})")
        tb, words = top_buyer(rep)
        if tb is not None and tb.price and len(sig.buyers) > 1:
            role = role_abbr(tb.role, getattr(rep.roles.get(tb.name), "chair", "")).split("/")[0]
            if role not in ("Dir", "10%"):
                bits.append(f"{_vs(s.price / tb.price - 1)} {role}'s ${px(tb.price)}")
        L.append(" · ".join(x for x in bits if x))
        line = f"1m {pc(s.ret_1m)} · 3m {pc(s.ret_3m)} · 1y {pc(s.ret_1y)}"
        tr = rep.total_ret
        if rep.yield_stock and tr and tr[2] is not None:
            line += f" · 1y with payouts {pc(tr[2])}"
        L.append(line)
        from .sector import compare
        for bench in (rep.sector, getattr(rep, "sector_broad", None)):
            if not bench:
                continue
            e = bench[2]
            name = bench[1].capitalize() + ("" if bench[0].startswith("peers") else f" ({bench[0]})")
            use_tr = rep.yield_stock and getattr(e, "tr_1y", None) is not None and tr and tr[0] is not None
            vals = (e.tr_1m, e.tr_3m, e.tr_1y) if use_tr else (e.ret_1m, e.ret_3m, e.ret_1y)
            mine = tr if use_tr else (s.ret_1m, s.ret_3m, s.ret_1y)
            how = compare(mine[0], vals[0], mine[1], vals[1])
            tag = {"worse": " · behind", "better": " · ahead", "mixed": " · mixed"}.get(how, "")
            L.append(f"{_e(name)}{' with payouts' if use_tr else ''}: " + " · ".join(pc(x) for x in vals) + tag)
        bits = []
        if s.sma50 and s.price < s.sma50:
            bits.append("Below 50-day avg")
        bits.append(f"{pc(s.from_high).replace('-', '')} below 52w high" if s.from_high is not None and s.from_high < 0 else "at 52w high")
        bits.append(f"{money(s.avg_dollar_vol)}/day" + (" (thin)" if s.avg_dollar_vol < 1e6 else ""))
        if rep.market_cap:
            bits.append(f"Mcap {money(rep.market_cap)}")
        L.append(" · ".join(bits))
        if rep.yield_stock and f and (rep.payout_yield or f.coverage_ttm is not None):
            bits = []
            if rep.payout_yield:
                bits.append(f"Yield {rep.payout_yield:.1%}")
            if len(f.dpu) >= 2:
                bits.append(f"payout ${f.dpu[0][1]:.2f} → ${f.dpu[-1][1]:.2f}/qtr")
            if f.coverage_ttm is not None:
                cov = f"coverage {f.coverage_ttm:.2f}x 12m"
                if f.coverage_q is not None:
                    cov += f" ({f.coverage_q:.2f}x last qtr)"
                bits.append(cov + (" ⚠️" if f.coverage_ttm < 1 else ""))
            L.append(" · ".join(bits))

    # COMPANY
    if f:
        L += ["", f"{B('COMPANY')} · last 12 months"]
        bits = []
        if f.revenue:
            g = f" ({pc(f.rev_growth)})" if f.rev_growth is not None else ""
            bits.append(f"Revenue {money(f.revenue)}{g}" + (" ex-hedges" if f.rev_ex_hedge else ""))
        ni = f.ni_ttm if f.ni_ttm is not None else f.net_income
        if ni is not None:
            bits.append(f"Net loss {money(abs(ni))}" if ni < 0 else f"Net income {money(ni)}")
        if bits:
            L.append(" · ".join(bits))
        if not rep.financial:
            fcf = f.fcf_ttm if f.ocf_ttm is not None else f.fcf
            if fcf is not None:
                L.append(f"Free cash flow {money(fcf)}")
            bits = []
            if f.liquid is not None:
                bits.append(f"Cash {money(f.liquid)}")
            if f.debt is not None:
                bits.append(f"Debt {money(f.debt)}")
            if f.revolver:
                bits.append(f"Undrawn credit {money(f.revolver)}")
            if f.share_growth is not None and abs(f.share_growth) >= 0.03:
                bits.append(f"Shares {pc(f.share_growth)}")
            if bits:
                L.append(" · ".join(bits))
        else:
            bits = []
            if f.equity_to_assets is not None:
                bits.append(f"Equity {f.equity_to_assets:.1%} of assets")
            if f.share_growth is not None and abs(f.share_growth) >= 0.03:
                bits.append(f"Shares {pc(f.share_growth)}")
            if bits:
                L.append(" · ".join(bits))
        val = []
        for k, x in (rep.valuation or {}).items():
            if rep.yield_stock and k in ("P/S", "EV/Revenue"):
                continue                            # not meaningful for payout vehicles
            val.append(f"{ {'P/E latest qtr x4': 'P/E (latest qtr x4)', 'P/FFO': 'P/FFO'}.get(k, k)} {x:.1f}")
        if val:
            L.append(" · ".join(val[:4]))

    # RISKS
    lines = risk_lines(rep)
    L += ["", B("RISKS")] + ([f"⚠️ {_e(x)}" for x in lines[:6]] or ["None flagged"])
    for c in v.checks:
        if c.status == WARN and c.name == "Listing" and not any("Listing" in x for x in lines):
            L.append(f"⚠️ {_e(c.text)}")

    # LEVELS
    if lv:
        L += ["", B("LEVELS")]
        L.append(f"Stop ${px(lv.stop)} ({lv.stop_pct:+.0%}" + (", wider than your max)" if lv.too_volatile else ")"))
        tg = [f"${px(p)}" + (" (above 52w high)" if s and p > s.hi52 else "") for _, p, _ in lv.targets]
        if tg:
            L.append("Targets " + " · ".join(tg))
        if lv.time_exit:
            L.append(f"Review by {md(lv.time_exit)}")
    if rep.issuer_type == "fund_or_trust":
        L.append("⚠️ Fund or trust, not an operating company")
    if not s:
        L.append("⚠️ No price data")
    return "\n".join(L)


def _vs(d: float) -> str:
    return f"{abs(d):.0%} {'above' if d >= 0 else 'below'}"

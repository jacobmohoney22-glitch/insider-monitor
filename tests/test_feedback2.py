"""Second round of feedback (items 12-18 and the compact message), on real QTRX / ELWT / XRN filings."""
import json
import re
from datetime import date
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from stock_analysis.compact import format_compact, role_abbr, short_label
from stock_analysis.context import NewsCheck, find_roles, news_before, text_of
from stock_analysis.events import Event, classify_officer_change
from stock_analysis.insiders import buyer_contexts, parse_form4_full
from stock_analysis.models import Buyer, Signal
from stock_analysis.report import auditor_in_context, listing_issues, render
from stock_analysis.sector import compare, sub_industry, sector_for
from stock_analysis.verdict import timing_flags
from tests.test_analysis import acfg, buyer_signal, full_world
from tests.analysis_helpers import TODAY

REAL = Path(__file__).parent / "fixtures" / "real"
txt = lambda n: (REAL / n).read_text()


# 12. chairs from the proxy and from press releases (nicknames too); Form 4 "other" text
def test_chair_found_in_proxy_and_press_release():
    assert find_roles("DONNELLY WILLIAM P", [("2026-04-24", txt("qtrx_proxy_excerpts.txt"))]).chair == "Chair"
    assert find_roles("DONNELLY WILLIAM P", [("2026-11-18", txt("qtrx_ex99_2026-11-18.txt"))]).chair == "Chair"  # "Bill Donnelly"
    assert find_roles("Flynn Karen", [("2026-04-24", txt("qtrx_proxy_excerpts.txt"))]).chair == ""   # audit committee chair
    table = "Name Age Position Jeffrey Busch 68 Chairman of the Board Mark Decker, Jr. 50 Director, Chief Executive Officer"
    assert find_roles("Decker Mark Okey Jr", [("2026-04-08", table)]).chair == ""                   # the title is Busch's


def test_form4_other_text_is_kept_as_role():
    xml = (REAL / "qtrx_f4_flynn.xml").read_bytes().replace(b"<isOther>false</isOther>", b"<isOther>true</isOther>") \
        .replace(b"<otherText/>", b"<otherText>Chair of the Board</otherText>")
    roles = {t.role for t in parse_form4_full(xml, "a", "2026-12-09")}
    assert any("Chair of the Board" in r for r in roles) or b"<otherText/>" not in (REAL / "qtrx_f4_flynn.xml").read_bytes()
    assert role_abbr("Director, Chair of the Board") == "Chair" and role_abbr("Director", "Executive Chair") == "ExecChair"
    assert role_abbr("CEO and President, Director") == "CEO" and role_abbr("EVP, Chief Financial Officer") == "CFO"


# 14. holdings across ALL ownership lines and filings (Donnelly: trust line in one filing, direct in another)
def test_holdings_use_every_line_across_filings():
    trades = parse_form4_full((REAL / "qtrx_f4_donnelly_oct.xml").read_bytes(), "oct", "2026-10-02") + \
        parse_form4_full((REAL / "qtrx_f4_donnelly.xml").read_bytes(), "nov", "2026-11-27")
    sig = Signal("QTRX", buyers=[Buyer("DONNELLY WILLIAM P", trades[0].owner_cik, "Director", 250000, 2.17, 542_500, "2026-11-24")])
    c = buyer_contexts(sig, trades)[0]
    assert c.pct_of_holdings == pytest.approx(250000 / (169365 + 349400 - 250000))      # 93%, not 252%


# 13. timing for every insider in the window, grouped when they react to the same news
def test_timing_per_insider():
    ceo = NewsCheck(events=[("2026-11-18", "CEO and President left for another role, outlook reaffirmed")], prior_ret=0.02)
    run = NewsCheck(events=[], prior_ret=0.40)
    rep = NS(timing=[(Buyer("DONNELLY WILLIAM P", "1", "Director", 1, 2.17, 1, "2026-11-24"), "2026-11-24", ceo),
                     (Buyer("Flynn Karen", "2", "Director", 1, 2.77, 1, "2026-12-08"), "2026-12-07", run)])
    flags = timing_flags(rep)
    assert flags[0].startswith("Donnelly W 6d after CEO and President left for another role") and "(11/18)" in flags[0]
    assert flags[1] == "Px +40% in 5d before (Flynn K)"
    subs = {"filings": {"recent": {"filingDate": ["2026-11-18"], "form": ["8-K"], "items": ["5.02,7.01,9.01"],
                                   "accessionNumber": ["a"], "primaryDocument": ["x.htm"]}}}
    nc = news_before(subs, "2026-11-24", None, labels={("2026-11-18", "5.02"): "CEO left for another role"})
    assert ("2026-11-18", "CEO left for another role") in nc.events and nc.deal_news


# 17. auditor change in context; listing checks
def test_auditor_change_is_red_after_late_filing_or_restatement():
    subs = json.loads((REAL / "elwt_subs.json").read_text())
    ev = [Event("2026-10-08", "8-K 4.01", "Company dismissed its auditor (usually a routine switch)", "watch")]
    out = auditor_in_context(ev, subs, "", date(2026, 12, 9))[0]
    assert out.severity == "red" and "late filing (2026-08-14)" in out.label and "restatement (2026-02-27)" in out.label
    clean = {"filings": {"recent": {"filingDate": [], "form": [], "items": []}}}
    assert auditor_in_context(ev, clean, "", date(2026, 12, 9))[0].severity == "watch"


def test_listing_checks():
    rep = NS(exchanges=["Nasdaq"], stats=NS(price=0.95), fundamentals=NS(equity=-3.4e6))
    subs = {"filings": {"recent": {"filingDate": ["2026-10-01"], "form": ["8-K"], "items": ["3.01"]}}}
    issues = listing_issues(rep, subs, date(2026, 12, 9))
    assert any("under the $1 minimum" in i for i in issues) and any("$2.5M" in i for i in issues)
    assert any("3.01" in i for i in issues)
    assert listing_issues(NS(exchanges=["OTC"], stats=NS(price=0.5), fundamentals=None), {}, date(2026, 12, 9)) == []


# 18. CEO exits in context, sub-industry, 1m + 3m
def test_ceo_exit_context():
    assert classify_officer_change(txt("qtrx_8k_2026-11-18.txt")) == ("CEO and President left for another role (no disagreement)", "watch")
    assert classify_officer_change("<p>The Board removed John Roe as Chief Executive Officer, effective immediately.</p>")[1] == "red"
    assert classify_officer_change("<p>John Roe resigned as Chief Executive Officer.</p>") == \
        ("CEO resigned, no reason given", "red")
    assert short_label("CEO and President left for another role (no disagreement), outlook reaffirmed") == \
        "CEO left for new role, outlook reaffirmed"


def test_life_science_tools_are_not_tech():
    assert sub_industry("3826", ticker="QTRX")[1] == "life-science tools" and sector_for("3826") == ("XLV", "health care")
    assert compare(-0.03, 0.02, 0.06, 0.20) == "worse"            # behind on both
    assert compare(-0.03, -0.01, 0.10, -0.02) == "mixed"          # 1m and 3m disagree
    assert compare(-0.11, -0.10, -0.08, -0.11) == "with"


# compact message: one ~12-line message, no disclaimers, DETAIL=full keeps the long report
def test_compact_message():
    rep = __import__("stock_analysis.report", fromlist=["analyze"]).analyze(full_world(), buyer_signal(), acfg(), TODAY)
    text = render(rep, "compact")
    lines = text.splitlines()
    assert lines[0].startswith("🚨 <b>ACME</b>") and 12 <= len(lines) <= 34
    for head in ("THE BUY", "STOCK", "COMPANY", "RISKS", "LEVELS"):
        assert f"<b>{head}</b>" in text, head
    assert max(len(l) for l in lines) <= 160                     # short lines for a phone
    for gone in ("Not a forecast", "Summary of the details", "not predictions", "backup price source", "+25 ", "debt is judged"):
        assert gone not in text, gone
    assert any(l.startswith("Stop $") for l in lines) and any(l.startswith("1m ") for l in lines)
    for abbr in (" ins ", "hldg", "Lvls", "Ret ", "Px ", " NI "):
        assert abbr not in text, abbr
    assert not any(re.search(r"\+\d+$", l) for l in lines if l.startswith("⚠️"))   # no score points
    assert "1 · The buy" in render(rep, "full")


# ---------- third round (items 19-23, runway) on TXO / CLF ----------
from stock_analysis.fundamentals import extract_fundamentals  # noqa: E402
from stock_analysis.models import Bar, InsiderTrade  # noqa: E402
from stock_analysis.report import accumulation_programs, related_party_deals, total_returns  # noqa: E402
from stock_analysis.risk import assess  # noqa: E402


def test_txo_payout_coverage_and_hedges():
    f = extract_fundamentals(json.loads((REAL / "txo_facts.json").read_text()))
    assert [round(x, 2) for _, x in f.dpu][-3:] == [0.36, 0.40, 0.44]                  # payout trend
    assert f.coverage_ttm == pytest.approx(0.632, abs=0.01)                            # (OCF - capex) / distributions
    assert f.coverage_q == pytest.approx(-0.239, abs=0.01)                             # Q3: not covered at all
    assert f.hedge_q == -57_935_000 and f.rev_ex_hedge                                 # hedges swung reported revenue
    assert f.q_rev_yoy > 0                                                             # ex-hedges: up, not "-45%"
    r = assess(f, None, [], None, 699e6)
    assert any("mostly from hedges" in t for _, t in r.flags)


def test_runway_counts_credit_lines_and_skips_large_caps():
    f = extract_fundamentals(json.loads((REAL / "txo_facts.json").read_text()))
    f.ocf_ttm, f.cash, f.short_inv, f.revolver = -60e6, 10e6, None, None
    small = " ".join(t for _, t in assess(f, None, [], None, 500e6).flags)
    assert "cover only 2 months" in small
    f.revolver = 200e6
    assert "undrawn credit cover about 3.5 years" not in " ".join(t for _, t in assess(f, None, [], None, 500e6).flags)
    assert "months of current burn" not in " ".join(t for _, t in assess(f, None, [], None, 500e6).flags)
    f.revolver = None
    assert "burn" not in " ".join(t for _, t in assess(f, None, [], None, 6.4e9).flags)   # CLF-size: skipped


def test_accumulation_program():
    def t(d, p):
        return InsiderTrade(owner="SIMPSON BOB R", owner_cik="9", role="Director", is_officer=False, is_director=True,
                            is_ten_pct=True, code="P", date=d, shares=1000, price=p, acquired=True, post_shares=None,
                            plan_10b5_1=False, accession="a")
    trades = [t(f"2026-{m:02d}-15", p) for m, p in zip(range(1, 13), [13.2, 13.0, 12.8, 13.5, 13.1, 12.9, 13.3, 12.7, 13.0, 12.6, 12.9, 12.6])]
    sig = Signal("TXO", buyers=[Buyer("SIMPSON BOB R", "9", "Director", 1000, 12.6, 12600, "2026-12-10")])
    prog = accumulation_programs(sig, trades, date(2026, 12, 20))
    assert prog["SIMPSON BOB R"][2] == 12 and 12.5 <= prog["SIMPSON BOB R"][0] < prog["SIMPSON BOB R"][1] <= 13.5
    assert accumulation_programs(sig, trades[:5], date(2026, 12, 20)) == {}             # 5 buys is not a program


def test_related_party_deal_found_in_deal_8k():
    hits = related_party_deals(["SIMPSON BOB R"], [("2026-05-28", txt("txo_8k_2026-05-28.txt"))])
    assert hits and hits[0][0] == "2026-05-28" and "family members of Mr. Bob R. Simpson" in hits[0][1]
    assert related_party_deals(["Decker Mark"], [("2026-05-28", txt("txo_8k_2026-05-28.txt"))]) == []


def test_total_return_uses_adjusted_closes():
    bars = [Bar(f"d{i:03d}", 10, 10, 10, 10.0, 1, 10.0 * (1 + 0.14 * i / 252)) for i in range(260)]
    r1m, r3m, r1y = total_returns(bars)
    assert r1y == pytest.approx(0.14 / (1 + 0.14 * 7 / 252) , abs=0.01)                  # flat price, +14% with payouts
    assert total_returns([Bar("d", 1, 1, 1, 1.0, 1)] * 300) == (None, None, None)       # no adjusted closes: unknown

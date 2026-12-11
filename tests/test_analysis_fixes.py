"""Tests for the review fixes: missing data never helps, overrides, stops, data checks, parsing bugs."""
from dataclasses import replace
from datetime import timedelta

import pytest
import requests

from stock_analysis.events import Event, going_concern_sentence, latest_report, recent_events
from stock_analysis.fundamentals import extract_fundamentals
from stock_analysis.indicators import compute_stats
from stock_analysis.insiders import (HistoryStats, buyer_contexts, is_top_role, parse_form4_full, score_signal,
                                     summarize)
from stock_analysis.levels import compute_levels
from stock_analysis.models import Buyer, Signal
from stock_analysis.report import analyze, format_report, is_financial
from stock_analysis.risk import assess
from tests.analysis_helpers import TODAY, fact, make_bars, make_facts, make_subs
from tests.test_analysis import FULL, acfg, ctx, full_world, buyer_signal, stock


# ================= signal =================
@pytest.mark.parametrize("role, top", [
    ("Chief Executive Officer", True), ("President and CEO", True), ("CFO", True), ("Executive Chairman", True),
    ("Co-CEO, Director", True), ("Vice President, Sales", False), ("Senior Vice-President", False),
    ("Vice Chair", False), ("SVP & Chief Accounting Officer", False), ("Director", False), ("10% owner", False)])
def test_top_role_matching(role, top):
    assert is_top_role(role) is top


def test_vice_president_scores_as_officer_not_top_executive():
    sig = Signal("X", buyers=[Buyer("p", "1", "Vice President, Sales", 1000, 100.0, 100_000, "2026-11-05")])
    _, why = score_signal(sig, [ctx()], FULL)
    assert "+10 an officer or director is buying" in why and not any("top executive" in w for w in why)


def test_failed_history_never_raises_the_score():
    sig = Signal("X", buyers=[Buyer("a", "1", "Director", 1000, 100.0, 100_000, "2026-11-05"),
                              Buyer("b", "2", "Director", 1000, 100.0, 100_000, "2026-11-05")])
    ok = HistoryStats(filings=8, buy_usd_90d=200_000, officer_sell_usd_90d=900_000)
    with_history = score_signal(sig, [ctx(prior_buys=3), ctx(prior_buys=5)], ok)[0]
    failed_ctx = buyer_contexts(sig, [])                         # nothing read: prior_buys look like 0
    for broken in (summarize([], TODAY), HistoryStats(filings=8, failed=2), HistoryStats(filings=8, covered_from="2026-06-01")):
        s, why = score_signal(sig, failed_ctx, broken)
        assert not any("first open-market buy" in w for w in why)
        assert any("history incomplete" in w for w in why)
        assert s <= with_history + 5                             # at most the skipped -5 selling penalty


def test_holdings_counted_across_direct_and_indirect_lines():
    xml = b"""<?xml version="1.0"?><ownershipDocument>
      <reportingOwner><reportingOwnerId><rptOwnerCik>9</rptOwnerCik><rptOwnerName>Big Holder</rptOwnerName></reportingOwnerId>
      <reportingOwnerRelationship><isDirector>1</isDirector></reportingOwnerRelationship></reportingOwner>
      <nonDerivativeTable>
        <nonDerivativeTransaction><securityTitle><value>Common Stock</value></securityTitle>
          <transactionDate><value>2026-11-05</value></transactionDate>
          <transactionCoding><transactionCode>P</transactionCode></transactionCoding>
          <transactionAmounts><transactionShares><value>10000</value></transactionShares>
          <transactionPricePerShare><value>10</value></transactionPricePerShare>
          <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode></transactionAmounts>
          <postTransactionAmounts><sharesOwnedFollowingTransaction><value>20000</value></sharesOwnedFollowingTransaction></postTransactionAmounts>
          <ownershipNature><directOrIndirectOwnership><value>D</value></directOrIndirectOwnership></ownershipNature>
        </nonDerivativeTransaction>
        <nonDerivativeHolding><securityTitle><value>Common Stock</value></securityTitle>
          <postTransactionAmounts><sharesOwnedFollowingTransaction><value>1000000</value></sharesOwnedFollowingTransaction></postTransactionAmounts>
          <ownershipNature><directOrIndirectOwnership><value>I</value></directOrIndirectOwnership>
          <natureOfOwnership><value>By LLC</value></natureOfOwnership></ownershipNature>
        </nonDerivativeHolding>
      </nonDerivativeTable></ownershipDocument>"""
    trades = parse_form4_full(xml, "acc")
    assert trades[0].post_shares == 20000 and trades[0].holdings_after == 1_020_000
    sig = Signal("X", buyers=[Buyer("Big Holder", "9", "Director", 10000, 10.0, 100_000, "2026-11-05")])
    c = buyer_contexts(sig, trades)[0]
    assert c.pct_of_holdings == pytest.approx(10000 / 1_010_000)   # about 1%, not "doubled their holdings"


def test_buy_next_to_a_company_offering_is_marked_down():
    sig = Signal("X", buyers=[Buyer("a", "1", "CEO", 1000, 100.0, 100_000, "2026-11-05")])
    base = score_signal(sig, [ctx()], FULL)[0]
    near = [Event("2026-11-03", "424B5", "Prospectus supplement", "watch")]
    far = [Event("2026-09-01", "424B5", "Prospectus supplement", "watch")]
    s_near, why = score_signal(sig, [ctx()], FULL, near)
    assert s_near == base - 10 and any("offering" in w for w in why)
    assert score_signal(sig, [ctx()], FULL, far)[0] == base


# ================= events =================
def test_form_variants_and_new_names_are_recognised():
    subs = make_subs(other_forms=[("2026-10-01", "S-3ASR"), ("2026-10-02", "S-1/A"), ("2026-10-03", "424B2"),
                                  ("2026-10-04", "SCHEDULE 13D/A"), ("2026-10-05", "15-12B")],
                     eight_ks=[("2026-10-06", "1.05,3.01")])
    ev = {e.form: e for e in recent_events(subs, TODAY)}
    for form in ("S-3ASR", "S-1/A", "424B2", "SCHEDULE 13D/A", "15-12B", "8-K 1.05", "8-K 3.01"):
        assert form in ev, form
    assert ev["S-3ASR"].is_offering and ev["424B2"].is_offering
    assert ev["15-12B"].override and not ev["8-K 3.01"].override and ev["8-K 3.01"].severity == "red"


def test_bankruptcy_forces_high_risk_even_with_few_points():
    ev = recent_events(make_subs(eight_ks=[("2026-11-10", "1.03")]), TODAY)
    r = assess(None, stock(), ev, None, 5e9)
    assert r.band == "High" and r.overrides and r.score < 20


def test_missing_inputs_make_risk_incomplete_not_low():
    r = assess(None, stock(), [], None, 5e9, missing=["financial statements"])
    assert r.band == "Incomplete" and r.incomplete
    rep = analyze(full_world(fail=["facts"]), buyer_signal(), acfg(), TODAY)
    assert rep.risk.incomplete and "Risk: Incomplete" in format_report(rep)
    rep = analyze(full_world(fail=["report"]), buyer_signal(), acfg(), TODAY)
    assert rep.risk.incomplete and "going-concern check" in " ".join(rep.risk.missing)


def test_healthy_full_report_is_complete():
    rep = analyze(full_world(), buyer_signal(), acfg(), TODAY)
    assert not rep.risk.incomplete and rep.risk.band == "Low" and rep.missing == []


# ================= going concern =================
@pytest.mark.parametrize("text, found", [
    ("These conditions raise substantial doubt about the Company's ability to continue as a going concern.", True),
    ("<p>Recurring losses raised substantial doubt about our ability to continue as a going concern within one year.</p>", True),
    ("There is substantial doubt about the Company&#8217;s ability to continue as a going concern.", True),
    ("Management evaluated whether there are conditions that raise substantial doubt about the Company's ability "
     "to continue as a going concern.", False),
    ("Management concluded there is no substantial doubt about the Company's ability to continue as a going concern.", False),
    ("If we cannot raise capital, this may raise substantial doubt about our ability to continue as a going concern.", False),
    ("Management's plans alleviated the substantial doubt about the ability to continue as a going concern.", False),
    ("The Company had a good year.", False)])
def test_going_concern_sentence(text, found):
    assert (going_concern_sentence(text) is not None) is found


def test_going_concern_in_latest_report_overrides_risk():
    doc = "<p>Our losses raise substantial doubt about our ability to continue as a going concern.</p>"
    rep = analyze(full_world(report_text=doc), buyer_signal(), acfg(), TODAY)
    assert rep.risk.band == "High" and rep.risk.overrides and rep.going_concern
    text = format_report(rep)
    assert "Risk: High (override)" in text and "Going-concern wording" in text


def test_latest_report_picks_newest_10k_or_10q():
    subs = make_subs(reports=(("2026-02-20", "10-K"), ("2026-11-01", "10-Q"), ("2024-01-01", "10-K")))
    assert latest_report(subs, TODAY)[:2] == ("2026-11-01", "10-Q")
    assert latest_report(make_subs(reports=()), TODAY) is None


# ================= fundamentals =================
def _bs(**tags):
    us = make_facts()["facts"]["us-gaap"]
    for t in ("LongTermDebtNoncurrent", "LongTermDebtCurrent"):
        us.pop(t)
    for tag, (val, end) in tags.items():
        us[tag] = {"units": {"USD": [fact(end, val, fp="Q3", form="10-Q", filed="2026-11-01")]}}
    return {"entityName": "X", "facts": {"us-gaap": us, "dei": make_facts()["facts"]["dei"]}}


def test_debt_total_tag_is_not_added_to_its_own_current_portion():
    f = extract_fundamentals(_bs(LongTermDebt=(1000e6, "2026-09-30"), LongTermDebtCurrent=(200e6, "2026-09-30")))
    assert f.debt == pytest.approx(1000e6)
    f = extract_fundamentals(_bs(LongTermDebtNoncurrent=(800e6, "2026-09-30"), LongTermDebtCurrent=(200e6, "2026-09-30"),
                                 ShortTermBorrowings=(50e6, "2026-09-30")))
    assert f.debt == pytest.approx(1050e6)                                  # non-current + current + short-term
    f = extract_fundamentals(_bs(LongTermDebtNoncurrent=(800e6, "2026-09-30"), LongTermDebtCurrent=(300e6, "2019-12-31")))
    assert f.debt == pytest.approx(800e6)                                   # a tag last used in 2019 is ignored


def test_short_term_investments_count_toward_runway():
    f = extract_fundamentals(_bs(ShortTermInvestments=(300e6, "2026-09-30")))
    f.cash, f.ocf, f.net_income = 20e6, -100e6, -110e6
    f.ocf_ttm, f.ni_ttm = f.ocf, f.net_income                                  # (12-month figures follow the test)
    text = " | ".join(t for _, t in assess(f, None, [], None, None).flags)
    assert f.liquid == pytest.approx(320e6) and "months of current burn" not in text


@pytest.mark.parametrize("sic, fin", [("6798", True), ("6022", True), ("6331", True), ("6282", False),
                                      ("6770", False), ("6500", False), ("6794", False), ("3571", False), ("", False)])
def test_financial_classification(sic, fin):
    assert is_financial(sic) is fin


def test_financials_get_a_leverage_check():
    f = extract_fundamentals(make_facts())
    f.assets, f.equity = 100e9, 3e9
    text = " | ".join(t for _, t in assess(f, stock(), [], None, 5e9, financial=True).flags)
    assert "Very thin equity cushion" in text


# ================= prices =================
def test_stale_prices_are_not_used():
    rep = analyze(full_world(bars=make_bars(end=TODAY - timedelta(days=30))), buyer_signal(), acfg(), TODAY)
    assert rep.stats is None and rep.levels is None and any("stale" in g for g in rep.gaps)
    assert rep.risk.incomplete


def test_bad_tick_and_big_move_are_caught():
    bars = make_bars()
    i = len(bars) - 50
    bars[i] = replace(bars[i], high=bars[i].close * 3)                       # one absurd intraday print
    s = compute_stats(bars)
    assert s.range_from_closes and s.hi52 < bars[i].close * 1.5
    jump = make_bars()
    jump[-40:] = [replace(b, open=b.open / 2, high=b.high / 2, low=b.low / 2, close=b.close / 2) for b in jump[-40:]]
    s2 = compute_stats(jump)                                                 # an unadjusted 2-for-1 split
    assert s2.big_move > 0.4 and s2.big_move_date == jump[-40].date


def test_volatility_is_shown_but_not_added_to_risk():
    calm, wild = stock(vol_ann=0.30), stock(vol_ann=0.97)
    assert assess(None, calm, [], None, 5e9).score == assess(None, wild, [], None, 5e9).score


# ================= levels =================
@pytest.mark.parametrize("atr_", [3, 6, 9, 12, 20])
def test_loss_limit_never_makes_a_position_bigger(atr_):
    s = stock(atr_=float(atr_))
    tight = compute_levels(s, "Moderate", "Low", acfg(account_size=100_000, max_loss_pct=15))
    loose = compute_levels(s, "Moderate", "Low", acfg(account_size=100_000, max_loss_pct=99))
    assert tight.stop == loose.stop and tight.shares == loose.shares
    assert tight.too_volatile is (2.5 * atr_ > 15)


# ================= report =================
def test_report_shows_date_source_volatility_and_all_flag_points():
    rep = analyze(full_world(), buyer_signal(), acfg(account_size=100_000), TODAY)
    text = format_report(rep)
    assert f"close {rep.stats.price_date}, may be intraday, fake" in text and "Volatility:" in text   # bar is dated today
    assert "Time limit: review or exit around" in text and "Reference targets (not predictions)" in text
    assert "Buy size:" in text


def test_report_lists_smaller_flags_so_points_add_up():
    f = extract_fundamentals(make_facts())
    f.ocf, f.net_income, f.cash, f.debt, f.equity, f.share_growth = -100e6, -150e6, 50e6, 3000e6, 500e6, 0.25
    f.ocf_ttm, f.ni_ttm = f.ocf, f.net_income                                  # (12-month figures follow the test)
    s = stock(avg_dollar_vol=100_000, max_dd_1y=-0.7, sma50=90, sma200=110, price=80, from_low=0.05, from_high=-0.6)
    rep = analyze(full_world(), buyer_signal(), acfg(), TODAY)
    rep.risk = assess(f, s, [], None, 30e6)
    assert len(rep.risk.flags) > 5
    text = format_report(rep)
    rest = rep.risk.flags[5:]
    assert f"+{len(rest)} smaller flag" in text and f"(+{sum(p for p, _ in rest)})" in text


def test_price_far_from_insider_price_is_flagged():
    sig = Signal("ACME", "Acme Corp", "123", "cluster",
                 [Buyer("Jane Doe", "111", "Chief Executive Officer", 1000, 400.0, 400_000, "2026-11-05")])
    text = format_report(analyze(full_world(), sig, acfg(), TODAY))
    assert "possible split or data error" in text


def test_crowded_report_fits_telegram():
    doc = "<p>Our losses raise substantial doubt about our ability to continue as a going concern.</p>"
    subs = make_subs(eight_ks=[("2026-10-20", "1.01,2.03,5.02"), ("2026-11-01", "4.02"), ("2026-11-02", "3.01")],
                     other_forms=[("2026-10-01", "S-3ASR"), ("2026-10-02", "NT 10-Q")],
                     form4=[("2026-11-05", "A-1"), ("2026-11-06", "A-2")])
    rep = analyze(full_world(subs=subs, report_text=doc), buyer_signal(), acfg(account_size=100_000), TODAY)
    text = format_report(rep)
    from insider_monitor.notify import split_message
    assert len(text) <= 7600 and "Risk: High (override)" in text
    assert all(len(c) <= 4096 for c in split_message(text))          # arrives as at most two messages


# ================= display follow-ups =================
def test_risk_heading_shows_volatility():
    rep = analyze(full_world(), buyer_signal(), acfg(), TODAY)
    assert "4 · Risk: Low</b> (" in format_report(rep) and "· <b>Volatility: Low</b>" in format_report(rep)


def test_backup_price_source_is_named():
    class Backup(type(full_world())):
        def prices(self, sym):
            bars = self.spy if sym == "SPY" else self.bars
            return bars, "yahoo", ["stooq: blocked (not a CSV)"]
    w = full_world()
    w.__class__ = Backup
    text = format_report(analyze(w, buyer_signal(), acfg(), TODAY))
    assert "Note: using the backup price source (yahoo); stooq: blocked" in text


def test_heavy_insider_selling_is_shown_but_not_scored():
    rep = analyze(full_world(), buyer_signal(), acfg(), TODAY)
    score = rep.risk.score
    rep.history = HistoryStats(filings=120, buys=0, buy_usd=0.0, sells=36, sell_usd=987.2e6, covered_from="2026-01-20")
    text = format_report(rep)
    assert "Insiders sold $987.2M vs bought $0 since 2026-01-20 (older filings not read)" in text
    assert "of market value" in text and "not scored" in text and rep.risk.score == score
    rep.history = HistoryStats(filings=10, buy_usd=2e6, sell_usd=3e6)                     # not 2x the buying
    assert "Insiders sold" not in format_report(rep)


# ================= 8-K text: auditor (4.01) and officer (5.02) changes =================
from stock_analysis.events import classify_auditor_change, classify_officer_change  # noqa: E402

NO_DISAGREE = ("<p>There were no disagreements with Smith LLP on any matter of accounting principles or practices, "
               "which disagreements, if not resolved to the satisfaction of Smith LLP, would have caused it to make "
               "reference thereto in its reports.</p>")


@pytest.mark.parametrize("doc, expect", [
    ("<p>On November 20, 2026, Smith LLP notified the Audit Committee that it resigned as the Company's independent "
     "registered public accounting firm.</p>" + NO_DISAGREE, ("Auditor resigned", "red")),
    ("<p>Smith LLP informed the Company that it declined to stand for re-appointment as the Company's independent "
     "registered public accounting firm.</p>" + NO_DISAGREE, ("Auditor resigned", "red")),
    ("<p>The Audit Committee approved the dismissal of Smith LLP as the Company's independent registered public "
     "accounting firm.</p>" + NO_DISAGREE, ("Company dismissed its auditor (usually a routine switch)", "watch")),
    ("<p>The Audit Committee dismissed Smith LLP as the Company's independent registered public accounting firm.</p>"
     "<p>During the 2025 audit there was a disagreement with Smith LLP regarding revenue recognition.</p>",
     ("Auditor change with a reported disagreement", "red")),
    ("<p>Item 4.01 Changes in Registrant's Certifying Accountant. See the attached letter.</p>", None)])
def test_classify_auditor_change(doc, expect):
    assert classify_auditor_change(doc) == expect


@pytest.mark.parametrize("doc, expect", [
    ("<p>On November 30, 2026, Jane Doe notified the Board of her resignation as Chief Financial Officer of the "
     "Company, effective immediately.</p><p>Ms. Doe's resignation was not the result of any disagreement with the Company.</p>",
     ("CFO resigned, no reason given (effective immediately)", "red")),
    ("<p>John Roe, the Company's Chief Executive Officer, informed the Board of his intention to retire effective "
     "March 31, 2027.</p><p>The Board appointed Mary Major as Chief Executive Officer effective upon Mr. Roe's retirement.</p>",
     ("CEO retiring", "watch")),
    ("<p>The Board appointed Sam Lee as Chief Financial Officer, effective December 1, 2026.</p><p>If the Company "
     "terminates Mr. Lee's employment as Chief Financial Officer without cause, he will receive twelve months of salary.</p>",
     ("New CFO appointed", "watch")),
    ("<p>Kim Park resigned as Chief Operating Officer to pursue other opportunities.</p>",
     ("COO left for another role", "watch")),
    ("<p>Tom Brown, Vice President of Sales, resigned from the Company.</p>", None),                 # not a top officer
    ("<p>The Board elected Pat Smith as a director of the Company.</p>", ("New director joined the board", "watch")),
    # contract definitions and "reports to the CEO" are not the CEO leaving (XRN, July/Aug 2026)
    ("<p>“Good reason” generally includes a material diminution in the executive’s title, authority or duties, "
     "or any requirement to report to anyone other than the Chief Executive Officer, and the executive may resign.</p>", None),
    ("<p>Effective August 3, 2026, Alfonzo Leon ceased serving as Chief Investment Officer of the Company and "
     "transitioned to the role of Strategic Advisor, in which capacity he reports to the Company’s Chief Executive "
     "Officer.</p>", ("CIO moved to another role", "watch")),
    ("<p>Zeiller previously served as Chief Executive Officer of Silverstone Senior Living.</p><p>Aaron Roseth was "
     "appointed as Chief Operating Officer of the Company.</p>", ("New COO appointed", "watch")),
    ("<p>Mr. O’Brien informed the Board of his decision to retire from the Boards of Directors effective December 31, "
     "2026.</p>", ("Director retiring from the board", "watch"))])
def test_classify_officer_change(doc, expect):
    assert classify_officer_change(doc) == expect


class TextWorld(type(full_world())):
    """Returns a different 8-K text per filing and counts reads."""
    docs: dict = {}
    reads: list = []

    def filing_text(self, cik, acc, fname):
        self.reads.append(acc)
        if acc not in self.docs:
            return "<p>The Company had a good year.</p>"                  # the 10-Q (going-concern check)
        if isinstance(self.docs[acc], Exception):
            raise self.docs[acc]
        return self.docs[acc]


def text_world(eight_ks, docs):
    w = full_world(subs=make_subs(eight_ks=eight_ks, form4=[("2026-11-05", "A-1"), ("2026-11-06", "A-2")]))
    w.__class__ = TextWorld
    w.docs, w.reads = docs, []
    return w


CFO_GONE = "<p>Jane Doe resigned as Chief Financial Officer, effective immediately.</p>"


def test_officer_8k_text_changes_label_and_risk():
    w = text_world([("2026-11-01", "5.02")], {"0001-26-900000": CFO_GONE})
    rep = analyze(w, buyer_signal(), acfg(), TODAY)
    e = [e for e in rep.events if e.form == "8-K 5.02"][0]
    assert e.label == "CFO resigned, no reason given (effective immediately)" and e.severity == "red"
    assert any("Red-flag filings: CFO resigned" in t for _, t in rep.risk.flags)
    assert "⚠️ 2026-11-01 8-K 5.02: CFO resigned, no reason given" in format_report(rep)


def test_8k_reads_are_capped_and_shared_per_filing():
    eks = [(f"2026-10-{10 + i:02d}", "5.02") for i in range(6)] + [("2026-11-02", "4.01,5.02")]
    w = text_world(eks, {})
    analyze(w, buyer_signal(), acfg(), TODAY)
    eight_k_reads = [a for a in w.reads if a.startswith("0001-26-9")]
    assert len(eight_k_reads) == 4 and len(set(eight_k_reads)) == 4      # max 4, each filing read once


def test_failed_8k_read_keeps_the_item_label():
    w = text_world([("2026-11-01", "4.01")], {"0001-26-900000": requests.ConnectionError("down")})
    rep = analyze(w, buyer_signal(), acfg(), TODAY)
    e = [e for e in rep.events if e.form == "8-K 4.01"][0]
    assert e.label.startswith("Auditor change (resigned or dismissed") and any("8-K text" in g for g in rep.gaps)
    assert not rep.risk.incomplete                                       # a missing 8-K read isn't a missing input


def test_too_volatile_wording_matches_account_settings():
    wild = stock(atr_=10.0)
    assert "set ACCOUNT_SIZE" in compute_levels(wild, "Moderate", "Low", acfg()).notes[0]
    assert "share count below" in compute_levels(wild, "Moderate", "Low", acfg(account_size=50_000)).notes[0]

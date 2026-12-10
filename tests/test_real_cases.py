"""The Dec 2026 feedback cases, on the real SEC filings (trimmed copies in fixtures/real).

XRN (Chiron Real Estate, a healthcare REIT): 4 insiders bought Dec 2-4 after a Dec 1 acquisition deal.
CVBF (CVB Financial): the chairman's 5th buy in 12 months, after an April all-stock merger.
"""
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from stock_analysis.context import (changes_since, describe_changes, find_roles, guidance_change, name_parts,
                                    news_before, reit_type)
from stock_analysis.events import classify_officer_change
from stock_analysis.fundamentals import extract_fundamentals
from stock_analysis.insiders import role_points, score_signal
from stock_analysis.models import Bar, Buyer, Signal
from stock_analysis.risk import RiskResult
from stock_analysis.verdict import decide
from tests.test_analysis import FULL, ctx

REAL = Path(__file__).parent / "fixtures" / "real"
txt = lambda name: (REAL / name).read_text()
js = lambda name: json.loads((REAL / name).read_text())


# ---------- item 2: 8-K 5.02 labels ----------
@pytest.mark.parametrize("name, expect", [
    ("xrn_8k_2026-07-17.txt", ("New COO and chief development officer appointed", "watch")),   # was "CEO resigned or was removed"
    ("xrn_8k_2026-08-03.txt", ("New CIO appointed", "watch")),                                 # was "CEO resigned or was removed"
    ("xrn_8k_2026-11-25.txt", ("New director joined the board", "watch")),
    ("cvbf_8k_2026-11-19.txt", ("Director retiring from the board", "watch"))])
def test_officer_change_labels_on_real_filings(name, expect):
    assert classify_officer_change(txt(name)) == expect


# ---------- item 7: roles ----------
def test_roles_from_press_releases():
    docs = [("2026-08-05", txt("xrn_ex99_2026-08-05.txt")), ("2026-11-04", txt("xrn_ex99_2026-11-04.txt"))]
    fitz = find_roles("Fitzgerald Charles", docs)
    assert fitz.chair == "Chair" and "Series C Preferred" in fitz.investor
    decker = find_roles("Decker Mark Okey Jr", docs)            # "...Committee Chair Mark Decker, Jr." is not him
    assert decker.chair == "" and decker.investor == ""
    assert find_roles("Borba George A Jr", [("2026-11-19", txt("cvbf_ex99_2026-11-19.txt"))]).chair == "Chair"
    assert name_parts("HAWKINS PHILIP L") == ("Philip", "Hawkins") and name_parts("Borba George A Jr") == ("George", "Borba")


def test_role_points():
    assert role_points("Director", "Chair") == (20, "the chair")
    assert role_points("CEO and President, Director") == (20, "the CEO")
    assert role_points("Chief Investment Officer")[0] == 15
    assert role_points("Director") == (10, "an officer or director")
    assert role_points("Vice Chairman")[0] == 10


# ---------- item 6: routine buyers ----------
def test_routine_buyer_scores_lower():
    sig = Signal("CVBF", buyers=[Buyer("Borba George A Jr", "1", "Director", 24227, 20.63, 499_804, "2026-12-04")])
    base, _ = score_signal(sig, [ctx(prior_buys=0, pct_of_holdings=0.005)], FULL)
    routine, why = score_signal(sig, [ctx(prior_buys=4, pct_of_holdings=0.005)], FULL)
    assert any("routine buying" in w and "buy #5" in w for w in why)
    assert routine == base - 10 - 10                      # loses the first-buy bonus and takes the routine penalty
    roles = {"Borba George A Jr": NS(chair="Chair", investor="")}
    s, why = score_signal(sig, [ctx(prior_buys=4, pct_of_holdings=0.005)], FULL, roles=roles)
    assert s == routine + 10 + 5 and any("+20 the chair" in w for w in why)      # chair: +10 more, no director-only -5


# ---------- items 3 and 4: stale figures, merger share count, REIT valuation, dividend ----------
def test_xrn_reit_figures():
    f = extract_fundamentals(js("xrn_facts.json"))
    assert f.gains_ttm == pytest.approx(71.622e6)         # property sales inside 12-month profit
    assert f.ffo_ttm == pytest.approx(51.619e6)           # profit + depreciation/amortization - those gains
    assert f.dividend_cut == (0.75, 0.16, "2026-09-30")
    subs = js("xrn_subs.json")
    ch = changes_since(subs, f.bs_date, date(2026, 12, 9))
    assert describe_changes(ch) == ("acquisition or sale completed (2026-10-05, 2026-12-08); "
                                    "new debt (2026-10-05, 2026-12-08)")


def test_cvbf_post_merger_figures():
    f = extract_fundamentals(js("cvbf_facts.json"))
    assert f.share_growth == pytest.approx(0.2757, abs=1e-3)      # the April merger, not "-1%"
    assert f.ni_q > 70e6                                          # latest quarter, post-merger
    assert changes_since(js("cvbf_subs.json"), f.bs_date, date(2026, 12, 9)) == []


# ---------- item 5: news before the buy ----------
def test_bought_after_news():
    days = ["2026-11-20", "2026-11-21", "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-28", "2026-12-01",
            "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-08"]
    closes = [26.0, 26.2, 26.5, 26.4, 27.0, 28.0, 32.3, 32.5, 33.0, 33.4, 32.3]
    bars = [Bar(d, c, c, c, c, 1e5) for d, c in zip(days, closes)]
    n = news_before(js("xrn_subs.json"), "2026-12-02", bars)
    assert n.events[0] == ("2026-12-01", "material agreement (deal) signed") and n.deal_news
    assert n.prior_ret == pytest.approx(32.3 / 26.2 - 1) and n.since_ret == pytest.approx(0.0)


# ---------- item 8: checklist sees a company in transition ----------
def _rep(**kw):
    sig = Signal("ACME", buyers=[Buyer("Jane", "1", "CEO", 1000, 20.0, 20000.0, "2026-12-02")])
    base = dict(signal=sig, issuer_type="operating", conviction=(70, "High", []),
                risk=RiskResult(10, "Low", [], [], []), stats=NS(price=20.5, sma50=19.0, avg_dollar_vol=5e6),
                levels=NS(too_volatile=False, stop_pct=-0.1), news=None, changes=[], guidance=None,
                fundamentals=NS(dividend_cut=None, bs_date="2026-09-30"))
    base.update(kw)
    return NS(**base)


def test_transition_checks_turn_clean_into_mixed():
    assert decide(_rep()).call == "CLEAN"
    deal = NS(events=[("2026-12-01", "material agreement (deal) signed")], prior_ret=0.16, deal_news=True)
    changes = [("2026-12-08", "new debt"), ("2026-12-08", "acquisition or sale completed")]
    v = decide(_rep(news=deal, changes=changes))
    by = {c.name: c for c in v.checks}
    assert by["Timing"].status == "warn" and "+16% in the 5 trading days before" in by["Timing"].text
    assert by["Company changes"].status == "warn" and "STALE" in by["Company changes"].text
    assert v.call == "MIXED"
    earnings = NS(events=[("2026-11-30", "earnings release")], prior_ret=0.01, deal_news=False)
    assert {c.name: c for c in decide(_rep(news=earnings)).checks}["Timing"].status == "ok"   # normal window
    cut = decide(_rep(fundamentals=NS(dividend_cut=(0.75, 0.16, "2026-09-30"), bs_date="2026-09-30")))
    assert "dividend cut $0.75 → $0.16/qtr" in {c.name: c for c in cut.checks}["Company changes"].text


# ---------- item 9 helpers and guidance ----------
def test_reit_kind_and_guidance():
    assert reit_type("We own senior housing communities and medical office buildings. " * 3) == "healthcare"
    assert reit_type("We own warehouses.") is None
    press = [("2026-11-04", "Revenue rose 5%. The Company is withdrawing its full-year 2026 guidance due to the merger."),
             ("2026-08-05", "The Company reaffirmed its full-year guidance.")]
    assert guidance_change(press)[0] == "2026-11-04"
    assert guidance_change([("2026-08-05", "The Company raised its full-year guidance.")]) is None


# ---------- item 11: the analysis covers every buy in the rolling window ----------
from stock_analysis.models import InsiderTrade  # noqa: E402
from stock_analysis.window import build_window, trend_note  # noqa: E402


def _trade(owner, cik, role, d, shares, price):
    return InsiderTrade(owner=owner, owner_cik=cik, role=role, is_officer=role != "Director", is_director=True,
                        is_ten_pct=False, code="P", date=d, shares=shares, price=price, acquired=True,
                        post_shares=None, plan_10b5_1=False, accession="a")


# REI (Ring Energy), Dec 2026: the cluster alert had Dyes, Petrelli and Johl; CEO McKinney's Dec 4 buy at
# $0.985 was under the $1 price floor, so it was never in an alert, but the "Last 90d" line counted him.
REI_ALERT = Signal("REI", "Ring Energy", "1384195", "cluster", [
    Buyer("Dyes Alexander", "0001837536", "EVP Chief Operations Officer", 49405, 1.015, 50121, "2026-12-04",
          rows=(("2026-12-03", 23850, 1.03), ("2026-12-04", 25555, 1.0))),
    Buyer("Petrelli Anthony Benedict", "0001354750", "Director", 30679, 1.0097, 30977, "2026-12-07",
          rows=(("2026-12-07", 30679, 1.0097),)),
    Buyer("Johl Sundip Singh", "0002111739", "EVP, Chief Financial Officer", 141491, 1.0053, 142241, "2026-12-09",
          rows=(("2026-12-09", 141491, 1.0053),))])
REI_HISTORY = [
    _trade("Dyes Alexander", "0001837536", "EVP Chief Operations Officer", "2026-12-03", 23850, 1.03),
    _trade("Dyes Alexander", "0001837536", "EVP Chief Operations Officer", "2026-12-04", 25555, 1.0),
    _trade("McKinney Paul D.", "0001330000", "CEO and Chairman of the Board", "2026-12-04", 50000, 0.985),
    _trade("Petrelli Anthony Benedict", "0001354750", "Director", "2026-12-07", 30679, 1.0097),
    _trade("Petrelli Anthony Benedict", "0001354750", "Director", "2026-12-08", 79321, 0.9993),
    _trade("Someone Old", "0009", "Director", "2026-10-01", 1000, 1.2)]                 # outside 30 days


def test_window_adds_earlier_buys_and_running_totals():
    w = build_window(REI_ALERT, REI_HISTORY, date(2026, 12, 9), days=30)
    names = {b.name: b for b in w.signal.buyers}
    assert set(names) == {"Dyes Alexander", "Petrelli Anthony Benedict", "Johl Sundip Singh", "McKinney Paul D."}
    assert names["Petrelli Anthony Benedict"].usd == pytest.approx(30977 + 79265, abs=2)     # both filings
    assert len(w.rows) == 6 and sum(r.new for r in w.rows) == 4                            # no double counting
    assert [r.name for r in w.earlier] == ["McKinney Paul D.", "Petrelli Anthony Benedict"]
    assert "6 buys by 4 insiders in 7 days" in trend_note(w)


def test_window_score_includes_the_ceo():
    w = build_window(REI_ALERT, REI_HISTORY, date(2026, 12, 9), days=30)
    alert_score, _ = score_signal(REI_ALERT, [ctx()] * 3, FULL)
    window_score, why = score_signal(w.signal, [ctx()] * 4, FULL)
    assert any("+20 the CEO is buying" in x for x in why) and any("4 insiders bought meaningful amounts" in x for x in why)
    assert window_score > alert_score


def test_price_floor_is_judged_per_company():
    from insider_monitor.clusters import find_clusters
    from insider_monitor.config import Config
    from insider_monitor.form4 import Purchase
    mk = lambda who, key, d, sh, px: Purchase(f"{key}{d}{sh}", "a", "", "1384195", "Ring Energy", "REI", who, key,
                                              "x", d, sh, px, sh * px)
    rows = [mk("McKinney", "c", "2026-12-04", 50000, 0.985), mk("Dyes", "d", "2026-12-04", 25555, 1.0)]
    (c,) = find_clusters(rows, Config(), date(2026, 12, 9))
    assert c.insider_count == 2                                         # McKinney's $0.985 row counts too
    penny = [mk("A", "a", "2026-12-04", 90000, 0.40), mk("B", "b", "2026-12-04", 90000, 0.45)]
    assert find_clusters(penny, Config(), date(2026, 12, 9)) == []      # a real sub-$1 stock is still skipped


def test_alert_without_rows_is_not_double_counted():
    """Older queued alerts carry only per-person totals: match them to the history rows."""
    fitz = Buyer("Fitzgerald Charles", "0001337373", "Director", 40125, 32.51, 1_304_440, "2026-12-03")
    hist = [_trade("Fitzgerald Charles", "0001337373", "Director", "2026-12-02", 30930, 32.4286),
            _trade("Fitzgerald Charles", "0001337373", "Director", "2026-12-02", 70, 31.64),
            _trade("Fitzgerald Charles", "0001337373", "Director", "2026-12-03", 9125, 32.79)]
    w = build_window(Signal("XRN", buyers=[fitz]), hist, date(2026, 12, 9))
    assert len(w.rows) == 3 and all(r.new for r in w.rows)
    assert w.signal.total_usd == pytest.approx(1_304_440, abs=5)


def test_alert_buyer_without_sec_id_matches_history_by_name():
    """CVBF: a buyer known only by name is the same person as the history rows with an SEC id."""
    borba = Buyer("Borba George A Jr", "", "Director", 24227, 20.63, 499_804, "2026-12-04")
    hist = [_trade("Borba George A Jr", "0001195959", "Director", "2026-12-04", 24227, 20.63)]
    w = build_window(Signal("CVBF", buyers=[borba]), hist, date(2026, 12, 9))
    assert len(w.signal.buyers) == 1 and len(w.rows) == 1 and w.rows[0].new


def test_small_lots_do_not_earn_the_multi_buyer_bonus():
    """ELWT: three directors, $46K in total, one of them in 500-share lots."""
    sig = Signal("ELWT", buyers=[Buyer("Berk", "1", "Director", 10797, 3.25, 35_078, "2026-12-04"),
                                 Buyer("Barton", "2", "Director", 2500, 3.11, 7_765, "2026-12-08"),
                                 Buyer("Third", "3", "Director", 1000, 3.20, 3_200, "2026-11-28")])
    s, why = score_signal(sig, [ctx(pct_of_holdings=0.05)] * 3, FULL)
    assert not any("insiders bought meaningful" in w for w in why) and any("no multi-buyer bonus" in w for w in why)
    assert any("no officers buying" in w for w in why)
    s2, why2 = score_signal(sig, [ctx(pct_of_holdings=0.05), ctx(pct_of_holdings=0.40), ctx(new_position=True)], FULL)
    assert any("3 insiders bought meaningful amounts" in w for w in why2)          # 10%+ or new stake counts

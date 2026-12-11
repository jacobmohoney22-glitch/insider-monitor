from datetime import date
from math import floor

import pytest
import requests

from stock_analysis.config import AnalysisConfig
from stock_analysis.events import recent_events
from stock_analysis.fundamentals import annual, extract_fundamentals, instant
from stock_analysis.http import Deadline, DeadlineExceeded, Http
from stock_analysis.indicators import (StockStats, annual_vol, atr, compute_stats, max_drawdown, ret, rsi, sma)
from stock_analysis.insiders import (BuyerContext, HistoryStats, buyer_contexts, conviction_band, fetch_history,
                                     parse_form4_full, score_signal, summarize)
from stock_analysis.levels import compute_levels
from stock_analysis.models import Bar, Buyer, InsiderTrade, Signal
from stock_analysis.prices import ProviderBlocked, fetch_prices, parse_stooq_csv, parse_yahoo_chart
from stock_analysis.report import analyze, format_report
from stock_analysis.risk import assess, risk_band
from stock_analysis.sources import Sources
from tests.analysis_helpers import (TODAY, FakeHttp, FakeSources, Resp, fact, form4_xml, make_bars, make_facts,
                                    make_subs)


# ================= indicators =================
def test_basic_indicators():
    assert sma([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 5) == 8.0 and sma([1, 2], 5) is None
    assert rsi(list(range(1, 31))) == 100.0                          # only gains
    assert rsi(list(range(30, 0, -1))) == pytest.approx(0.0, abs=1e-9)
    flat = [Bar(f"2026-01-{i + 1:02d}", 100, 101, 99, 100, 1000) for i in range(20)]
    assert atr(flat) == pytest.approx(2.0)                           # high-low = 2 every day
    assert atr(flat[:10]) is None
    assert ret([100] * 5 + [110], 1) == pytest.approx(0.10) and ret([1, 2], 5) is None
    assert max_drawdown([100, 120, 60, 90]) == pytest.approx(-0.5)
    assert annual_vol([100.0] * 60) == pytest.approx(0.0)


def test_compute_stats_on_a_known_series():
    bars = [Bar(f"d{i:03d}", 100 + i, 101 + i, 99 + i, 100 + i, 1000) for i in range(260)]   # +1 per day
    s = compute_stats(bars)
    assert s.price == 359 and s.hi52 == 360 and s.lo52 == pytest.approx(99 + 8)              # last 252 bars
    assert s.from_high == pytest.approx(359 / 360 - 1) and s.sma20 == pytest.approx(349.5)    # mean of 340..359
    assert s.ret_1m == pytest.approx(359 / 338 - 1) and s.avg_dollar_vol > 0
    assert compute_stats(bars[:29]) is None


# ================= price providers =================
def test_stooq_csv_and_blocked_page():
    csv = "Date,Open,High,Low,Close,Volume\n2026-11-12,10,11,9,10.5,1000\n2026-11-11,9,10,8,9.5,900\n"
    bars = parse_stooq_csv(csv)
    assert [b.date for b in bars] == ["2026-11-11", "2026-11-12"] and bars[-1].close == 10.5
    with pytest.raises(ProviderBlocked):
        parse_stooq_csv("<html>Just a moment...</html>")
    with pytest.raises(ProviderBlocked):
        parse_stooq_csv("Exceeded the daily hits limit")


def test_yahoo_chart_skips_null_rows():
    payload = {"chart": {"result": [{"timestamp": [1731369600, 1731456000, 1731542400], "indicators": {"quote": [{
        "open": [1, None, 3], "high": [2, None, 4], "low": [0.5, None, 2], "close": [1.5, None, 3.5], "volume": [10, None, 30]}]}}]}}
    bars = parse_yahoo_chart(payload)
    assert [b.close for b in bars] == [1.5, 3.5] and bars[0].date == "2024-11-12"
    with pytest.raises(ProviderBlocked):
        parse_yahoo_chart({"chart": {"result": None}})


def _csv(n=60):
    rows = "\n".join(f"2026-0{1 + i // 28}-{1 + i % 28:02d},10,11,9,10,100" for i in range(n))
    return "Date,Open,High,Low,Close,Volume\n" + rows


def test_price_chain_falls_back_and_reports_why():
    yahoo = {"chart": {"result": [{"timestamp": list(range(1731369600, 1731369600 + 86400 * 40, 86400)), "indicators": {"quote": [{
        k: [10.0] * 40 for k in ("open", "high", "low", "close", "volume")}]}}]}}
    http = FakeHttp([("https://stooq.com", Resp(200, text="<html>challenge</html>")),
                     ("https://query1.finance.yahoo.com", Resp(200, data=yahoo))])
    bars, provider, notes = fetch_prices(http, "BRK.B")
    assert provider == "yahoo" and len(bars) == 40 and "stooq: blocked" in notes[0]
    assert any("brk-b" in u for u in http.calls)                       # '.' mapped for both providers


def test_price_chain_total_failure_is_reported_not_raised():
    http = FakeHttp([("https://stooq.com", requests.ConnectionError("x")), ("https://query1", Resp(429))])
    bars, provider, notes = fetch_prices(http, "AAPL")
    assert bars == [] and provider == "" and len(notes) == 2


# ================= http / sources =================
def test_deadline_stops_requests_without_touching_the_network():
    t = [0.0]
    d = Deadline(10, clock=lambda: t[0])
    assert not d.expired()
    t[0] = 11
    assert d.expired() and d.remaining() == 0
    h = Http("ua (a@b.c)", d)
    with pytest.raises(DeadlineExceeded):
        h.get("https://www.sec.gov/x")
    assert issubclass(DeadlineExceeded, requests.RequestException)


def test_user_agents_sec_vs_other(monkeypatch):
    h, seen = Http("Jane (j@x.com)"), []
    monkeypatch.setattr(h.session, "get", lambda url, **kw: seen.append((url, kw["headers"]["User-Agent"], kw["timeout"])) or Resp())
    h._last["x"] = 0
    h.get("https://data.sec.gov/a")
    h.get("https://stooq.com/b")
    assert seen[0][1] == "Jane (j@x.com)" and "Mozilla" in seen[1][1] and seen[0][2] == (10, 30)


def test_sources_ticker_lookup_404_and_urls():
    tickers = {"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple"}, "1": {"cik_str": 1067983, "ticker": "BRK-B", "title": "B"}}
    http = FakeHttp([("https://www.sec.gov/files/company_tickers.json", Resp(200, data=tickers)),
                     ("https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193", Resp(404)),
                     ("https://www.sec.gov/Archives", Resp(200, content=b"<x/>"))])
    s = Sources(http)
    assert s.cik_for_ticker("aapl") == "320193" and s.cik_for_ticker("BRK.B") == "1067983" and s.cik_for_ticker("ZZZZ") is None
    assert s.companyfacts("320193") is None                                      # no XBRL: not an error
    assert s.form4_xml("0000320193", "0000320193-26-000001", "form4.xml") == b"<x/>"
    assert http.calls[-1] == "https://www.sec.gov/Archives/edgar/data/320193/000032019326000001/form4.xml"


# ================= fundamentals =================
def test_extract_fundamentals():
    f = extract_fundamentals(make_facts())
    assert (f.revenue, f.revenue_prev, f.fy_end) == (1100e6, 1000e6, "2025-12-31")
    assert f.rev_growth == pytest.approx(0.10) and f.net_margin == pytest.approx(100 / 1100)
    assert f.fcf == 100e6 and f.debt == 550e6 and f.cash == 200e6 and f.net_debt == 350e6
    assert f.debt_to_equity == pytest.approx(550 / 800) and f.shares == 106e6 and f.share_growth == pytest.approx(0.05)
    assert f.q_end == "2026-09-30" and f.q_rev_yoy == pytest.approx(300 / 270 - 1)


def test_restated_value_wins_and_quarters_are_not_annual():
    facts = make_facts()
    facts["facts"]["us-gaap"]["Revenues"]["units"]["USD"].append(
        fact("2025-12-31", 1150e6, start="2025-01-01", filed="2026-03-01", form="10-K/A"))
    ser = annual(facts, ["Revenues"])
    assert [e["val"] for e in ser] == [1150e6, 1000e6]                           # later filing replaces; Q3 facts ignored


def test_company_that_switched_revenue_tags():
    facts = make_facts()
    us = facts["facts"]["us-gaap"]
    us["SalesRevenueNet"] = {"units": {"USD": [fact("2022-12-31", 500e6, start="2022-01-01")]}}   # old tag, older year
    us["RevenueFromContractWithCustomerExcludingAssessedTax"] = {"units": {"USD": [
        fact("2026-12-31", 1300e6, start="2026-01-01")]}}                                         # new tag, newest year
    assert extract_fundamentals(facts).revenue == 1300e6


def test_instant_uses_latest_period_and_ignores_unfiled_types():
    facts = make_facts()
    facts["facts"]["us-gaap"]["Assets"]["units"]["USD"].append(fact("2026-06-30", 1900e6, fp="Q2", form="10-Q"))
    facts["facts"]["us-gaap"]["Assets"]["units"]["USD"].append(fact("2026-12-31", 9e9, fp="Q4", form="S-1"))
    assert instant(facts, ["Assets"])["end"] == "2026-09-30"


@pytest.mark.parametrize("facts", [None, {}, {"facts": {"dei": {}}}, {"entityName": "X", "facts": {"us-gaap": {}}}])
def test_no_financials_returns_none(facts):
    assert extract_fundamentals(facts) is None


# ================= events =================
def test_recent_events_classification():
    subs = make_subs(eight_ks=[("2026-11-01", "2.02,9.01"), ("2026-10-20", "1.01,9.01"), ("2026-10-01", "4.02"),
                               ("2025-01-01", "1.03")],
                     other_forms=[("2026-09-15", "NT 10-Q"), ("2026-11-05", "S-3"), ("2026-10-10", "10-Q")])
    ev = recent_events(subs, TODAY, days=180)
    labels = {(e.form, e.severity) for e in ev}
    assert ("8-K 1.01", "watch") in labels and ("8-K 4.02", "red") in labels
    assert ("NT 10-Q", "red") in labels and ("S-3", "watch") in labels
    assert not any(e.form in ("8-K 2.02", "8-K 9.01", "10-Q", "8-K 1.03") for e in ev)       # info, noise, too old
    assert [e.date for e in ev] == sorted((e.date for e in ev), reverse=True)


# ================= form 4 parsing and history =================
def test_parse_form4_full():
    xml = form4_xml(plan=True, tx=(("P", "A", 5000, 20.0, "2026-11-05", 25000), ("S", "D", 100, 25.0, "2026-11-06", 24900),
                                   ("A", "A", 300, 0.0, "2026-11-07", 25200)))
    t = parse_form4_full(xml, "0001-26-000001")
    assert [x.code for x in t] == ["P", "S", "A"]                       # the derivative table is ignored
    assert t[0].usd == 100_000 and t[0].post_shares == 25000 and t[0].role == "Chief Executive Officer"
    assert t[0].plan_10b5_1 and t[1].acquired is False and t[2].price == 0.0
    assert parse_form4_full(form4_xml(title="", director=True))[0].role == "Director"
    assert parse_form4_full(form4_xml(title="", ten_pct=True))[0].role == "10% owner"
    assert parse_form4_full(b"<ownershipDocument/>") == []


def test_fetch_history_cutoff_cap_dedupe_and_failures():
    form4 = [("2026-11-05", "A-1"), ("2026-11-04", "A-2"), ("2026-10-01", "A-3"), ("2024-01-01", "A-OLD"), ("2026-09-01", "A-MISSING")]
    subs = make_subs(form4=form4)
    docs = {a: form4_xml() for a in ("A-1", "A-2", "A-3", "A-OLD")}          # A-1 and A-2 report the identical trade
    src = FakeSources(subs=subs, form4=docs)
    trades, listed, failed, covered = fetch_history(src, "123", subs, TODAY, months=12, cap=120)
    assert listed == 4 and failed == 1 and covered is None                  # A-OLD is outside 12 months
    assert len(trades) == 1                                                  # identical trades collapse
    _, listed2, _, covered2 = fetch_history(src, "123", subs, TODAY, cap=2)
    assert listed2 == 2 and covered2 == "2026-11-04"                         # the cap cut the history: say how far back it goes


def test_fetch_history_stops_when_time_budget_is_gone():
    subs = make_subs(form4=[("2026-11-05", "A-1"), ("2026-11-04", "A-2"), ("2026-11-03", "A-3")])

    class Slow(FakeSources):
        n = 0

        def form4_xml(self, cik, acc, fname):
            self.n += 1
            if self.n == 2:
                raise DeadlineExceeded("budget")
            return form4_xml()
    src = Slow(subs=subs)
    _, listed, failed, _ = fetch_history(src, "123", subs, TODAY)
    assert src.n == 2 and failed == 2                                       # stopped; both unread filings count as not read


def tr(owner="Jane", cik="1", code="P", d="2026-11-03", shares=1000, price=10.0, post=11000, plan=False, role="CEO", acq=True):
    return InsiderTrade(owner, cik, role, True, False, False, code, d, shares, price, acq, post, plan, "acc")


def test_summarize_history():
    h = summarize([tr(), tr(code="S", d="2026-11-01", shares=500, price=20.0), tr(code="S", d="2025-12-01", shares=100, price=10.0),
                   tr(code="F", shares=50), tr(owner="Bob", cik="2", d="2026-02-01", shares=100, price=5.0)], TODAY, 5, 1)
    assert (h.buys, h.sells) == (2, 2) and h.buy_usd == 10_500 and h.sell_usd == 11_000
    assert h.buyers_90d == 1 and h.sellers_90d == 1 and h.sell_usd_90d == 10_000 and h.net_usd == -500


def test_buyer_context():
    sig = Signal("ACME", buyers=[Buyer("Jane", "1", "CEO", 1000, 10.0, 10000, "2026-11-03")])
    trades = [tr(), tr(d="2026-02-01", shares=200, post=9000), tr(code="S", d="2026-05-01", shares=100, price=12.0),
              tr(code="A", d="2026-03-01", shares=500, price=0.0), tr(owner="Other", cik="9")]
    c = buyer_contexts(sig, trades)[0]
    assert c.pct_of_holdings == pytest.approx(0.10)                          # 1,000 bought on top of 10,000
    assert (c.prior_buys, c.sells_usd, c.granted_shares, c.bought_shares) == (1, 1200.0, 500, 1200)
    new = buyer_contexts(sig, [tr(post=1000)])[0]                            # holdings after == shares bought
    assert new.new_position and new.pct_of_holdings is None


# ================= signal strength =================
FULL = HistoryStats(filings=5)                       # every Form 4 in the period was read


def ctx(**kw):
    base = dict(name="x", role="CEO", pct_of_holdings=None, new_position=False, prior_buys=1, sells_usd=0.0,
                bought_shares=0.0, granted_shares=0.0, plan_10b5_1=False)
    base.update(kw)
    return BuyerContext(**base)


def sig_of(*buyers):
    return Signal("ACME", buyers=list(buyers))


def b(name, cik, role, usd):
    return Buyer(name, cik, role, 1000, usd / 1000, usd, "2026-11-03")


def test_signal_score_levels():
    big = sig_of(b("a", "1", "Chief Executive Officer", 600_000), b("b", "2", "Director", 400_000), b("c", "3", "CFO", 200_000))
    score, why = score_signal(big, [ctx(pct_of_holdings=0.30, prior_buys=0)] * 3, FULL)
    assert score == 95 and conviction_band(score) == "High"                  # 25+25+20+15+10
    assert score_signal(big, [ctx(pct_of_holdings=0.30, prior_buys=0)] * 3, None)[0] == 85   # no history: no first-buy bonus
    solo = sig_of(b("a", "1", "Chief Executive Officer", 300_000))
    assert score_signal(solo, [ctx()], None)[0] == 38 and conviction_band(38) == "Low"     # 18 + 20
    assert score_signal(solo, [ctx(prior_buys=0)], FULL)[0] == 48                           # + first buy
    small = sig_of(b("a", "1", "Director", 30_000))
    assert score_signal(small, [ctx()], None)[0] == 11                                      # 6 + 10 - 5 (no officer)


def test_signal_penalties_and_bounds():
    solo = sig_of(b("a", "1", "Chief Executive Officer", 300_000))
    sells = HistoryStats(filings=5, buy_usd_90d=300_000, sell_usd_90d=2_000_000, officer_sell_usd_90d=2_000_000)
    assert score_signal(solo, [ctx()], sells)[0] == 38 - 5                                 # officers' non-plan sales
    plan_sales = HistoryStats(filings=5, buy_usd_90d=300_000, sell_usd_90d=2_000_000)        # all in pre-set plans / non-officers
    assert score_signal(solo, [ctx()], plan_sales)[0] == 38
    assert score_signal(solo, [ctx(plan_10b5_1=True)], None)[0] == 38 - 5
    tiny = sig_of(b("a", "1", "10% owner", 1_000))
    assert score_signal(tiny, [ctx()], HistoryStats(filings=3, officer_sell_usd_90d=5_000_000))[0] == 0   # never below zero


# ================= risk =================
def stock(price=100.0, atr_=2.0, low20=95.0, hi52=130.0, **kw):
    d = dict(price=price, price_date="2026-11-13", ret_1m=0.0, ret_3m=0.0, ret_6m=0.0, ret_1y=0.0, hi52=hi52, lo52=60.0,
             from_high=price / hi52 - 1, from_low=price / 60.0 - 1, sma20=price, sma50=price, sma200=price, rsi14=50.0,
             atr14=atr_, vol_ann=0.30, avg_dollar_vol=50e6, max_dd_1y=-0.2, low20=low20)
    d.update(kw)
    return StockStats(**d)


def test_risk_bands_and_empty_inputs():
    assert [risk_band(x) for x in (0, 19, 20, 39, 40, 59, 60, 100)] == ["Low", "Low", "Moderate", "Moderate", "Elevated", "Elevated", "High", "High"]
    r = assess(None, None, [], None, None)
    assert r.score == 0 and r.band == "Low" and r.flags == []                              # no data: no invented risk
    healthy = assess(extract_fundamentals(make_facts()), stock(), [], HistoryStats(), 5e9)
    assert healthy.band == "Low"


def test_risk_flags_fire_for_a_struggling_company():
    f = extract_fundamentals(make_facts())
    f.ocf, f.net_income, f.cash = -100e6, -150e6, 50e6                                      # burning cash, 6 months runway
    f.ocf_ttm, f.ni_ttm = f.ocf, f.net_income                                  # (12-month figures follow the test)
    f.debt, f.equity, f.share_growth = 3000e6, 500e6, 0.25
    s = stock(vol_ann=0.9, avg_dollar_vol=100_000, max_dd_1y=-0.7, sma50=90, sma200=110, price=80, from_low=0.05)
    ev = recent_events(make_subs(eight_ks=[("2026-10-01", "3.01"), ("2026-10-05", "4.02")]), TODAY)
    r = assess(f, s, ev, HistoryStats(buy_usd_90d=0, sell_usd_90d=900_000), 30e6)
    text = " | ".join(t for _, t in r.flags)
    for piece in ("Thinly traded", "Price damage", "fell 70%", "downtrend", "52-week low", "Small company",
                  "months of current burn", "Heavy debt", "dilution", "Red-flag filings"):
        assert piece in text, piece
    assert r.band == "High" and r.score == min(100, sum(p for p, _ in r.flags))


# ================= levels =================
def acfg(**kw):
    return AnalysisConfig(sec_name="t", sec_email="t@x.com", **kw)


def test_levels_atr_stop_and_targets():
    lv = compute_levels(stock(), "Moderate", "Low", acfg())
    assert lv.stop == pytest.approx(95.0) and "average daily range" in lv.stop_basis       # 100 - 2.5 x 2
    assert lv.stop_pct == pytest.approx(-0.05) and lv.risk_per_share == pytest.approx(5.0)
    assert [(m, round(p, 2)) for m, p, _ in lv.targets] == [(1.5, 107.5), (3.0, 115.0)]
    assert lv.time_exit == "2027-05-14" and not lv.too_volatile                             # price date + 182 days


def test_levels_never_tighten_the_stop_for_the_loss_cap_or_a_nearby_low():
    at_low = compute_levels(stock(low20=99.5), "Moderate", "Low", acfg())                   # price sits at its 20-day low
    assert at_low.stop == pytest.approx(95.0)                                               # still 2.5 ATR, not 1 ATR
    wild = compute_levels(stock(atr_=10.0), "Moderate", "Low", acfg(account_size=100_000))  # 2.5 x ATR = -25%
    assert wild.stop == pytest.approx(75.0) and wild.too_volatile
    assert "Too volatile for your 15% max-loss setting" in wild.notes[0]
    capped_like = floor(100_000 * 0.01 / 15.0)                                              # what the old 15% cap would have sized
    assert wild.shares == 40 and wild.shares < capped_like                                  # wider stop -> SMALLER position


def test_levels_sizing_and_multipliers():
    lv = compute_levels(stock(), "High", "Moderate", acfg(account_size=100_000))
    assert lv.size_mult == 1.0 and lv.shares == 200                                          # scores don't change size by default: 1,000 / 5
    big = compute_levels(stock(), "Moderate", "Low", acfg(account_size=100_000, risk_per_trade_pct=2.0))
    assert big.shares == 200 and "limited to 20%" in " ".join(big.notes)                     # 400 shares would be 40% of the account
    on = acfg(account_size=100_000, size_by_score=True)
    assert compute_levels(stock(), "High", "Moderate", on).size_mult == 1.25
    assert compute_levels(stock(), "High", "Elevated", on).size_mult == pytest.approx(0.9375)
    assert compute_levels(stock(), "Low", "High", on).size_mult == 0.25                      # floor
    assert compute_levels(stock(), "Moderate", "Low", acfg()).shares is None                 # no account configured
    assert compute_levels(stock(atr_=None), "Moderate", "Low", acfg()) is None
    note = compute_levels(stock(hi52=105.0), "Moderate", "Low", acfg())
    assert any("above the 52-week high" in n for n in note.notes)


# ================= full report =================
def buyer_signal():
    return Signal("ACME", "Acme Corp", "123", "cluster", [
        Buyer("Jane Doe", "111", "Chief Executive Officer", 5000, 20.0, 100_000, "2026-11-05"),
        Buyer("John Roe", "222", "Director", 2500, 20.4, 51_000, "2026-11-06")])


def full_world(**kw):
    form4 = {"A-1": form4_xml(tx=(("P", "A", 5000, 20.0, "2026-11-05", 25000), ("A", "A", 800, 0.0, "2026-03-01", 20800))),
             "A-2": form4_xml(owner="John Roe", cik="222", title="", director=True,
                              tx=(("P", "A", 2500, 20.4, "2026-11-06", 12500),))}
    subs = kw.pop("subs", None) or make_subs(eight_ks=[("2026-10-20", "1.01")],
                                             form4=[("2026-11-05", "A-1"), ("2026-11-06", "A-2")])
    return FakeSources(subs=subs, form4=form4, **kw)


def test_full_report_end_to_end():
    rep = analyze(full_world(), buyer_signal(), acfg(account_size=100_000), TODAY)
    assert rep.issuer_type == "operating" and rep.gaps == [] and rep.price_provider == "fake"
    assert rep.market_cap == pytest.approx(rep.stats.price * 106e6)
    assert rep.valuation["P/S"] == pytest.approx(rep.market_cap / 1100e6) and "P/E" in rep.valuation
    assert rep.contexts[0].pct_of_holdings == pytest.approx(0.25) and rep.conviction[1] in ("Moderate", "High")
    assert rep.levels is not None and rep.risk is not None
    text = format_report(rep, label="INSIDER ANALYSIS")
    for piece in ("INSIDER ANALYSIS", "1 \u00b7 The buy", "2 \u00b7 Company", "3 \u00b7 Stock", "4 \u00b7 Risk", "5 \u00b7 Levels",
                  "Jane Doe", "adds 25% to holdings", "Signal strength", "stop $", "Not a forecast"):
        assert piece in text, piece
    assert len(text) <= 3900


@pytest.mark.parametrize("fail", ["prices", "facts", "subs", "form4"])
def test_any_single_source_failing_still_gives_a_report(fail):
    rep = analyze(full_world(fail=[fail]), buyer_signal(), acfg(), TODAY)
    text = format_report(rep)
    assert "ACME" in text and "1 \u00b7 The buy" in text                      # still a report, never a crash
    if fail == "prices":
        assert rep.stats is None and rep.levels is None and "Price data unavailable" in text and rep.gaps
    if fail == "form4":
        assert "read 0 of 2 Form 4 filings" in text                          # says how much history it could read
    if fail == "facts":
        assert rep.gaps and "No financial statements found" in text
    if fail == "subs":
        assert any("SEC filing list" in g for g in rep.gaps)


def test_unknown_ticker_is_a_clear_gap_not_a_crash():
    rep = analyze(full_world(fail=["cik"]), Signal("ZZZZ"), acfg(), TODAY)     # no CIK supplied, lookup fails
    assert any("ticker lookup" in g for g in rep.gaps) and "could not match" in " ".join(rep.gaps)
    assert "ZZZZ" in format_report(rep)


def test_everything_down_never_raises():
    rep = analyze(full_world(fail=["cik", "subs", "facts", "form4", "prices"]), Signal("ACME"), acfg(), TODAY)
    assert "ACME" in format_report(rep)


def test_fund_or_trust_skips_company_analysis():
    src = full_world(facts=None, subs=make_subs(name="2023 ETF Series Trust"))
    rep = analyze(src, buyer_signal(), acfg(), TODAY)
    text = format_report(rep)
    assert rep.issuer_type == "fund_or_trust" and "looks like a fund or trust" in text
    assert rep.stats is None and "5 \u00b7 Levels" not in text and "Signal strength" in text


def test_no_price_history_means_no_invented_levels():
    rep = analyze(full_world(bars=[]), buyer_signal(), acfg(), TODAY)
    assert rep.levels is None and any("price history" in g for g in rep.gaps)


def test_manual_ticker_report_has_no_buyer_section_noise():
    rep = analyze(full_world(), Signal("ACME"), acfg(), TODAY)
    text = format_report(rep, label="ANALYSIS")
    assert "Trigger:" not in text and "Signal strength" not in text and "5 \u00b7 Levels" in text


def test_config_from_env():
    c = AnalysisConfig.from_env({"SEC_NAME": "J", "SEC_EMAIL": "j@x.com", "ACCOUNT_SIZE": "50000", "MAX_LOSS_PCT": "10", "ATR_STOP_MULT": ""})
    assert (c.account_size, c.max_loss_pct, c.atr_stop_mult, c.user_agent) == (50000.0, 10.0, 2.5, "J (j@x.com)")


def test_price_damage_is_one_capped_flag():
    """A fall is counted once: 52-week-high distance, 1y return, downtrend, near-low and drawdown share one flag (max 10)."""
    f = extract_fundamentals(make_facts())
    f.share_growth = 0.09
    s = stock(price=11.39, hi52=18.66, sma50=12.5, sma200=14.0, ret_1y=-0.38, max_dd_1y=-0.42, from_low=0.06,
              from_high=11.39 / 18.66 - 1)
    r = assess(f, s, [], HistoryStats(), 4.1e9)
    damage = [(p, t) for p, t in r.flags if t.startswith("Price damage")]
    assert len(damage) == 1 and damage[0][0] == 10
    assert "below its 52-week high" in damage[0][1] and "over the past year" in damage[0][1]
    assert r.score == 14 and r.band == "Low"                                                 # 10 price damage + 4 share growth


def test_financial_companies_skip_debt_and_cash_flow_flags():
    f = extract_fundamentals(make_facts())
    f.ocf, f.net_income, f.cash, f.debt, f.equity = -500e6, 100e6, 50e6, 9000e6, 1000e6
    f.ocf_ttm, f.ni_ttm = f.ocf, f.net_income                                  # (12-month figures follow the test)
    normal = " | ".join(t for _, t in assess(f, stock(), [], HistoryStats(), 5e9).flags)
    fin = " | ".join(t for _, t in assess(f, stock(), [], HistoryStats(), 5e9, financial=True).flags)
    assert "Heavy debt" in normal and "cash flow is negative" in normal
    assert "Heavy debt" not in fin and "cash flow is negative" not in fin


def test_report_marks_lenders_and_reits_as_financial():
    from stock_analysis.report import analyze, format_report
    for sic, expect in (("6798", True), ("3571", False)):
        src = FakeSources(subs=make_subs(sic=sic))
        rep = analyze(src, Signal(ticker="ACME", issuer_name="Acme Corp", cik="1"), AnalysisConfig(), TODAY)
        assert rep.financial is expect
        text = format_report(rep, "TEST")
        assert ("aren't comparable" in text) is expect
        assert ("Operating cash flow" in text) is not expect
        if expect:
            assert "EV/Revenue" not in text

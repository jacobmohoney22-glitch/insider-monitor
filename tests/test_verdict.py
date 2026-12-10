from types import SimpleNamespace as NS

from stock_analysis.models import Buyer, Signal
from stock_analysis.risk import RiskResult
from stock_analysis.verdict import decide, format_verdict


def rep(price=21.0, conv=("Moderate", 50), risk=None, issuer_type="operating", sma50=20.0,
        dollar_vol=5e6, too_volatile=False, stats=True):
    sig = Signal(ticker="ACME", issuer_name="Acme", kind="large",
                 buyers=[Buyer("Jane", "1", "CEO", 1000, 20.0, 20000.0, "2026-12-01")])
    s = NS(price=price, sma50=sma50, avg_dollar_vol=dollar_vol) if stats else None
    lv = NS(too_volatile=too_volatile, stop_pct=-0.12) if stats else None
    return NS(signal=sig, stats=s, levels=lv, issuer_type=issuer_type,
              conviction=(conv[1], conv[0], []) if conv else None,
              risk=risk or RiskResult(10, "Low", [], [], []))


def test_clean_when_buy_and_company_are_fine():
    v = decide(rep())
    assert v.call == "CLEAN" and v.passed == 6 and len(v.checks) == 6


def test_one_other_warning_still_clean_two_make_it_mixed():
    assert decide(rep(sma50=25.0)).call == "CLEAN"                        # below 50-day average
    assert decide(rep(sma50=25.0, dollar_vol=2e5)).call == "MIXED"        # plus thin trading


def test_weak_buy_or_elevated_risk_is_mixed():
    assert decide(rep(conv=("Low", 30))).call == "MIXED"
    assert decide(rep(risk=RiskResult(45, "Elevated", [(20, "Reported a net loss")], [], []))).call == "MIXED"
    assert decide(rep(risk=RiskResult(5, "Incomplete", [], [], ["price data"]))).call == "MIXED"


def test_red_flags_block():
    gc = RiskResult(30, "High", [], ["Going-concern doubt (2026-11-01)"], [])
    assert decide(rep(risk=gc)).call == "RED FLAGS"
    assert decide(rep(issuer_type="fund_or_trust")).call == "RED FLAGS"
    assert decide(rep(stats=False)).call == "RED FLAGS"
    assert decide(rep(price=40.0)).call == "RED FLAGS"                    # +100% vs insiders: data problem


def test_entry_price_wording():
    by = {c.name: c for c in decide(rep(price=24.0)).checks}
    assert by["Entry price"].status == "warn" and "Px +20% vs insiders' $20.00" in by["Entry price"].text
    by = {c.name: c for c in decide(rep(price=18.0)).checks}
    assert by["Entry price"].status == "ok" and "10% below" in by["Entry price"].text


def test_format_and_record():
    v = decide(rep())
    lines = format_verdict(v)
    assert lines[0].startswith("✅ <b>Checklist: CLEAN</b> (6 of 6 pass)")
    assert v.record() == {"verdict": "CLEAN", "checks_passed": 6, "checks_total": 6,
                          "checks": {"Insider buy": "ok", "Company risk": "ok", "Entry price": "ok",
                                     "Trend": "ok", "Liquidity": "ok", "Volatility": "ok"},
                          "vs_sector_1m": None}


def test_sector_line_is_shown_but_not_counted():
    r = rep()
    r.stats.ret_1m = -0.20
    r.sector = ("KRE", "regional banks", NS(ret_1m=-0.05))
    v = decide(r)
    assert v.call == "CLEAN" and v.passed == 6 and len(v.counted) == 6 and v.sector == "worse"
    assert "ℹ️ Sector: 1m -20% vs regional banks (KRE) -5%: falling behind its sector" in format_verdict(v)
    assert "Sector" not in v.record()["checks"] and v.record()["vs_sector_1m"] == "worse"

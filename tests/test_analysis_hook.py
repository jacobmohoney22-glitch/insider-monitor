from datetime import datetime, timezone

import pytest

from insider_monitor import analysis_hook
from insider_monitor.clusters import Cluster
from insider_monitor.config import Config
from insider_monitor.form4 import Purchase
from insider_monitor.runner import run_once
from insider_monitor.state import State
from tests.helpers import FakeNotifier
from tests.test_monitor import NOW, cfg, make_world


def P(insider, key, usd, *, ticker="ACME", cik="111", name="Acme Corp", date="2026-11-04", shares=1000, role="CEO"):
    return Purchase(f"u-{insider}-{usd}", "acc", "http://x", cik, name, ticker, insider, key, role, date, shares, usd / shares, usd)


def cluster(*purchases):
    p0 = purchases[0]
    return Cluster("k", p0.issuer_cik, p0.ticker, p0.issuer_name, tuple(purchases), len({p.insider_key for p in purchases}),
                   sum(p.value for p in purchases), min(p.tx_date for p in purchases), max(p.tx_date for p in purchases))


# ---------- turning alerts into analysis signals ----------
def test_signals_merge_people_and_prefer_clusters():
    alerts = [("cluster", cluster(P("Jane", "1", 100_000), P("Jane", "1", 50_000, date="2026-11-05"), P("Bob", "2", 40_000))),
              ("large", P("Jane", "1", 150_000)),                              # same company: the cluster wins
              ("large", P("Zed", "9", 900_000, ticker="BIG", cik="222", name="Big Co"))]
    sigs = analysis_hook.signals_from_alerts(alerts)
    assert [s.ticker for s in sigs] == ["BIG", "ACME"]                         # biggest first
    acme = sigs[1]
    assert acme.kind == "cluster" and len(acme.buyers) == 2                    # Jane's two buys become one buyer
    jane = next(b for b in acme.buyers if b.name == "Jane")
    assert (jane.usd, jane.shares, jane.date) == (150_000, 2000, "2026-11-05") and jane.price == pytest.approx(75.0)
    assert acme.cik == "111" and acme.issuer_name == "Acme Corp"


@pytest.mark.parametrize("ticker", ["N/A", "NONE", ""])
def test_unusable_tickers_are_skipped(ticker):
    assert analysis_hook.signals_from_alerts([("large", P("Zed", "9", 900_000, ticker=ticker))]) == []


def test_run_analysis_caps_and_isolates_failures():
    alerts = [("large", P(f"P{i}", str(i), 100_000 * (i + 1), ticker=f"T{i}", cik=str(i))) for i in range(5)]
    seen, n = [], FakeNotifier()

    def analyzer(sig, today):
        seen.append(sig.ticker)
        if sig.ticker == "T4":
            raise RuntimeError("boom")                                        # the biggest one blows up
        return f"REPORT {sig.ticker}"
    sent = analysis_hook.run_analysis(Config(analysis_max_per_run=3), n, alerts, NOW, analyzer)
    assert seen == ["T4", "T3", "T2"] and sent == 2 and n.sent == ["REPORT T3", "REPORT T2"]
    assert analysis_hook.run_analysis(Config(), n, [], NOW, analyzer) == 0


def test_config_flags():
    assert Config.from_env({}).analysis_enabled is False                       # ships off
    assert Config.from_env({"ANALYSIS_ENABLED": "TRUE", "ANALYSIS_MAX_PER_RUN": "5"}).analysis_max_per_run == 5
    assert Config.from_env({"ANALYSIS_ENABLED": "yes"}).analysis_enabled is True
    assert Config.from_env({"ANALYSIS_ENABLED": "no"}).analysis_enabled is False


# ---------- inside the real run loop ----------
CLUSTER = [("0001-26-000002", dict(owners=(("Jane Doe", "10"),), tx=(("P", "A", 5000, 20.0, "2026-11-04"),))),
           ("0001-26-000003", dict(owners=(("John Roe", "11"),), title="Chief Financial Officer",
                                   tx=(("P", "A", 3000, 20.0, "2026-11-05"),)))]


def baseline(tmp_path, **kw):
    c, n = cfg(tmp_path, **kw), FakeNotifier()
    run_once(c, make_world([]), n, now=NOW)
    return c, n


def test_analysis_follows_the_alert_after_state_is_saved(tmp_path):
    c, n = baseline(tmp_path, analysis_enabled=True)
    calls = []

    def analyzer(sig, today):
        # by the time analysis runs, the alert must already be recorded as sent
        calls.append((sig.ticker, len(State.load(c.state_path).alerted)))
        return f"REPORT {sig.ticker} ({len(sig.buyers)} buyers, ${sig.total_usd:,.0f})"
    s = run_once(c, make_world(CLUSTER), n, now=NOW, analyzer=analyzer)
    assert s["cluster_alerts"] == 1 and s["analyses_sent"] == 1
    assert "insider" in n.sent[1].lower() and n.sent[2] == "REPORT ACME (2 buyers, $160,000)"   # alert first, analysis second
    assert calls == [("ACME", 1)]


def test_a_crashing_analysis_never_affects_alerts(tmp_path):
    c, n = baseline(tmp_path, analysis_enabled=True)

    def analyzer(sig, today):
        raise RuntimeError("analysis exploded")
    s = run_once(c, make_world(CLUSTER), n, now=NOW, analyzer=analyzer)
    assert s["cluster_alerts"] == 1 and s["analyses_sent"] == 0 and len(n.sent) == 2
    assert len(State.load(c.state_path).alerted) == 1                           # the alert is remembered


def test_broken_analysis_package_cannot_break_the_monitor(tmp_path, monkeypatch):
    c, n = baseline(tmp_path, analysis_enabled=True)
    monkeypatch.setattr(analysis_hook, "make_analyzer", lambda: (_ for _ in ()).throw(ImportError("stock_analysis missing")))
    s = run_once(c, make_world(CLUSTER), n, now=NOW)
    assert s["cluster_alerts"] == 1 and s["analyses_sent"] == 0 and len(n.sent) == 2


def test_analysis_is_skipped_when_disabled_or_on_baseline(tmp_path):
    called = []
    c, n = baseline(tmp_path)                                                    # analysis_enabled defaults to False
    run_once(c, make_world(CLUSTER), n, now=NOW, analyzer=lambda s, t: called.append(1) or "x")
    assert called == [] and len(n.sent) == 2
    c2 = cfg(tmp_path / "b", analysis_enabled=True)
    run_once(c2, make_world(CLUSTER), FakeNotifier(), now=NOW, analyzer=lambda s, t: called.append(1) or "x")
    assert called == []                                                          # first run = silent baseline


def test_failed_alert_send_means_no_analysis(tmp_path):
    c, _ = baseline(tmp_path, analysis_enabled=True)
    called = []
    bad = FakeNotifier(ok=False)
    run_once(c, make_world(CLUSTER), bad, now=NOW, analyzer=lambda s, t: called.append(1) or "x")
    assert called == []                                                          # nothing delivered, nothing to analyse

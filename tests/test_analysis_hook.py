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
    pre = "📊 <b>Analysis</b> (alert sent earlier)\n"
    assert seen == ["T4", "T3", "T2"] and sent == 2 and n.sent == [pre + "REPORT T3", pre + "REPORT T2"]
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


def test_alert_and_analysis_arrive_as_one_message(tmp_path):
    c, n = baseline(tmp_path, analysis_enabled=True)
    calls = []

    def analyzer(sig, today):
        calls.append(sig.ticker)
        return f"REPORT {sig.ticker} ({len(sig.buyers)} buyers, ${sig.total_usd:,.0f})"
    s = run_once(c, make_world(CLUSTER), n, now=NOW, analyzer=analyzer)
    assert s["cluster_alerts"] == 1 and s["analyses_sent"] == 1 and calls == ["ACME"]
    assert len(n.sent) == 2 and n.sent[1].startswith("REPORT ACME (2 buyers, $160,000)")    # baseline + ONE message
    assert "Form 4:" in n.sent[1] and "CLUSTER" not in n.sent[1]                             # no separate plain alert
    assert len(State.load(c.state_path).alerted) == 1


def test_more_companies_than_the_cap_get_plain_alerts_then_follow_ups(tmp_path):
    c, n = baseline(tmp_path, analysis_enabled=True, analysis_max_per_run=0)
    s = run_once(c, make_world(CLUSTER), n, now=NOW, analyzer=lambda sig, today: f"REPORT {sig.ticker}")
    assert s["cluster_alerts"] == 1 and "CLUSTER" in n.sent[1]                 # plain alert goes out at once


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


def test_failed_send_is_not_marked_and_retried(tmp_path):
    c, _ = baseline(tmp_path, analysis_enabled=True)
    bad = FakeNotifier(ok=False)
    run_once(c, make_world(CLUSTER), bad, now=NOW, analyzer=lambda s, t: "x")
    assert len(State.load(c.state_path).alerted) == 0                            # not sent, so not remembered
    good = FakeNotifier()
    assert run_once(c, make_world(CLUSTER), good, now=NOW, analyzer=lambda s, t: "x")["cluster_alerts"] == 1


# ---------- analysis log and carry-over queue (live runs only) ----------
import json
from datetime import timedelta


def _log(c):
    path = c.state_path.replace("state.json", "analysis_log.jsonl")
    try:
        return [json.loads(l) for l in open(path)]
    except FileNotFoundError:
        return []


def _queue(c):
    return json.load(open(c.state_path.replace("state.json", "analysis_queue.json")))


def _alerts(n):
    return [("large", P(f"P{i}", str(i), 100_000 * (i + 1), ticker=f"T{i}", cik=str(i))) for i in range(n)]


def test_every_result_is_logged_with_scores(tmp_path):
    c = Config(state_path=str(tmp_path / "state.json"), analysis_max_per_run=3)
    rec = {"conviction_score": 55, "conviction_band": "Moderate", "risk_score": 30, "risk_band": "Moderate",
           "price": 12.5, "stop": 10.0, "targets": [[1.5, 16.25, 0.3]]}
    sent = analysis_hook.run_analysis(c, FakeNotifier(), _alerts(2), NOW,
                                      lambda s, t: (f"REPORT {s.ticker}", rec), persist=True)
    log = _log(c)
    assert sent == 2 and [e["ticker"] for e in log] == ["T1", "T0"]
    e = log[0]
    assert e["status"] == "analysed" and e["telegram_sent"] is True and e["kind"] == "large"
    assert e["analysis"]["conviction_score"] == 55 and e["total_usd"] == 200_000 and e["alert_at"].startswith("2026")
    assert _queue(c) == []


def test_alerts_over_the_cap_wait_for_the_next_run(tmp_path):
    c = Config(state_path=str(tmp_path / "state.json"), analysis_max_per_run=2)
    seen = []
    an = lambda s, t: seen.append(s.ticker) or (f"R {s.ticker}", {"conviction_score": 1})
    analysis_hook.run_analysis(c, FakeNotifier(), _alerts(5), NOW, an, persist=True)
    assert seen == ["T4", "T3"] and [e["signal"]["ticker"] for e in _queue(c)] == ["T2", "T1", "T0"]
    analysis_hook.run_analysis(c, FakeNotifier(), [], NOW + timedelta(minutes=10), an, persist=True)
    assert seen == ["T4", "T3", "T2", "T1"]
    first_alert = _log(c)[2]["alert_at"]
    assert first_alert == NOW.astimezone(timezone.utc).isoformat(timespec="seconds")   # keeps the original alert time
    analysis_hook.run_analysis(c, FakeNotifier(), [], NOW + timedelta(minutes=20), an, persist=True)
    assert seen[-1] == "T0" and _queue(c) == [] and len(_log(c)) == 5


def test_queued_alerts_expire_after_two_days(tmp_path):
    c = Config(state_path=str(tmp_path / "state.json"), analysis_max_per_run=1)
    an = lambda s, t: (f"R {s.ticker}", {})
    analysis_hook.run_analysis(c, FakeNotifier(), _alerts(2), NOW, an, persist=True)
    analysis_hook.run_analysis(c, FakeNotifier(), [], NOW + timedelta(days=3), an, persist=True)
    assert [(e["ticker"], e["status"]) for e in _log(c)] == [("T1", "analysed"), ("T0", "expired")]
    assert _queue(c) == []


def test_newer_alert_replaces_a_waiting_one_for_the_same_company(tmp_path):
    c = Config(state_path=str(tmp_path / "state.json"), analysis_max_per_run=1)
    an = lambda s, t: (f"R {s.ticker}", {})
    analysis_hook.run_analysis(c, FakeNotifier(), _alerts(2), NOW, an, persist=True)       # T0 waits
    newer = [("large", P("New", "77", 50_000, ticker="T0", cik="0"))]
    analysis_hook.run_analysis(c, FakeNotifier(), newer, NOW + timedelta(minutes=10), an, persist=True)
    log = _log(c)
    assert [e["ticker"] for e in log] == ["T1", "T0"] and log[1]["total_usd"] == 50_000
    assert _queue(c) == []


def test_failures_are_logged_and_out_of_time_stops_early(tmp_path):
    c = Config(state_path=str(tmp_path / "state.json"), analysis_max_per_run=5)
    calls = []

    def an(s, t):
        calls.append(s.ticker)
        if s.ticker == "T2":
            raise RuntimeError("boom")
        return f"R {s.ticker}", {}
    an.out_of_time = lambda: len(calls) >= 2
    analysis_hook.run_analysis(c, FakeNotifier(), _alerts(3), NOW, an, persist=True)
    assert calls == ["T2", "T1"]
    assert [(e["ticker"], e["status"]) for e in _log(c)] == [("T2", "failed"), ("T1", "analysed")]
    assert "boom" in _log(c)[0]["error"] and [e["signal"]["ticker"] for e in _queue(c)] == ["T0"]


def test_dry_runs_and_direct_calls_write_nothing(tmp_path):
    c = Config(state_path=str(tmp_path / "state.json"), analysis_max_per_run=1)
    analysis_hook.run_analysis(c, FakeNotifier(), _alerts(3), NOW, lambda s, t: ("x", {}))
    assert not (tmp_path / "analysis_log.jsonl").exists() and not (tmp_path / "analysis_queue.json").exists()


def test_live_run_logs_analysis_and_dry_run_does_not(tmp_path):
    c, n = baseline(tmp_path, analysis_enabled=True)
    s = run_once(c, make_world(CLUSTER), n, now=NOW, analyzer=lambda sig, t: (f"R {sig.ticker}", {"risk_band": "Low"}))
    assert s["analyses_sent"] == 1 and _log(c)[0]["analysis"]["risk_band"] == "Low"
    c2, n2 = baseline(tmp_path / "dry", analysis_enabled=True)
    run_once(c2, make_world(CLUSTER), n2, now=NOW, persist=False, analyzer=lambda sig, t: ("R", {}))
    assert _log(c2) == []


def test_report_record_from_a_real_report():
    from stock_analysis.config import AnalysisConfig
    from stock_analysis.models import Buyer, Signal
    from stock_analysis.report import analyze
    from tests.analysis_helpers import FakeSources
    from datetime import date
    sig = Signal("ACME", "Acme", "123", "cluster", [Buyer("Jane", "1", "CEO", 1000, 10.0, 10_000, "2026-11-02")])
    rec = analysis_hook.report_record(analyze(FakeSources(), sig, AnalysisConfig(), date(2026, 11, 5)))
    json.dumps(rec, default=str)                                                  # must be loggable
    assert rec["conviction_band"] in ("Low", "Moderate", "High") and rec["risk_band"]
    assert rec["price"] and rec["stop"] and rec["targets"]
    assert rec["verdict"] in ("CLEAN", "MIXED", "RED FLAGS") and rec["checks_total"] == len(rec["checks"]) > 0

"""Fund/ETF filter and the 'filed -> alerted' timing line."""
from dataclasses import asdict
from datetime import datetime, timedelta, timezone

import pytest

from insider_monitor.edgar import FeedEntry
from insider_monitor.form4 import Purchase, parse_form4
from insider_monitor.issuers import _duration, classify_issuer, timing_line
from insider_monitor.runner import run_once
from insider_monitor.state import State
from tests.helpers import FakeClient, FakeNotifier, form4_xml
from tests.test_monitor import NOW, cfg

OPERATING = {"name": "Acme Corp", "sic": "3571", "forms": ["10-K", "10-Q", "8-K", "4"]}
ETF = {"name": "Some ETF Trust", "sic": "", "forms": ["NPORT-P", "N-CSR", "485BPOS", "4"]}


class ProfileClient(FakeClient):
    """FakeClient plus the SEC issuer lookup."""

    def __init__(self, entries, xmls, profiles=None, fail=False):
        super().__init__(entries, xmls)
        self.profiles, self.fail, self.lookups = profiles or {}, fail, []

    def issuer_profile(self, cik):
        self.lookups.append(cik)
        if self.fail:
            raise TimeoutError("sec slow")
        return self.profiles.get(cik, OPERATING)


def world(specs, **kw):
    """specs: (accession, feed 'updated' time, form4 kwargs)."""
    entries, xmls = [], {}
    for acc, updated, f4 in specs:
        entries.append(FeedEntry(acc, "4 - X", f"https://www.sec.gov/Archives/{acc}-index.htm", updated))
        xmls[acc] = form4_xml(**f4)
    return ProfileClient(entries, xmls, **kw)


CLUSTER = [("0001-26-000002", "2026-11-05T09:56:00-05:00",
            dict(owners=(("Jane Doe", "10"),), tx=(("P", "A", 5000, 20.0, "2026-11-04"),))),
           ("0001-26-000003", "2026-11-05T09:58:00-05:00",
            dict(owners=(("John Roe", "11"),), tx=(("P", "A", 3000, 20.0, "2026-11-05"),)))]


def baseline(tmp_path):
    c = cfg(tmp_path)
    run_once(c, world([]), FakeNotifier(), now=NOW)
    return c


# ================= classification =================
@pytest.mark.parametrize("profile, fund", [
    (ETF, True),
    ({"name": "SPDR Gold Trust", "sic": "6221", "forms": ["10-K", "10-Q"]}, True),        # commodity trust
    ({"name": "Example Bitcoin ETF", "sic": "", "forms": ["10-K", "S-1"]}, True),
    ({"name": "Some Closed-End Fund", "sic": "", "forms": ["N-CSR", "N-2"]}, True),
    ({"name": "Starwood Property Trust, Inc.", "sic": "6798", "forms": ["10-K", "10-Q"]}, False),   # REIT
    ({"name": "Permian Basin Royalty Trust", "sic": "6792", "forms": ["10-K"]}, False),
    ({"name": "Ares Capital Corp", "sic": "", "forms": ["10-K", "10-Q", "N-2"]}, False),     # BDC
    (OPERATING, False), ({}, False)])
def test_classify_issuer(profile, fund):
    assert classify_issuer(profile)[0] is fund


# ================= filter in the run loop =================
def test_fund_alerts_are_skipped_and_not_retried(tmp_path):
    c, n = baseline(tmp_path), FakeNotifier()
    w = world(CLUSTER, profiles={"0000111111": ETF})
    s = run_once(c, w, n, now=NOW)
    assert s["fund_skipped"] == 1 and s["cluster_alerts"] == 0 and n.sent == []
    assert any(k.startswith("cluster:") for k in State.load(c.state_path).alerted)     # remembered, not retried
    run_once(c, w, n, now=NOW)
    assert n.sent == [] and w.lookups == ["0000111111"]                                # one SEC lookup, cached


def test_operating_company_alert_still_goes_out_and_is_cached(tmp_path):
    c, n = baseline(tmp_path), FakeNotifier()
    w = world(CLUSTER)
    s = run_once(c, w, n, now=NOW)
    assert s["cluster_alerts"] == 1 and "ACME" in n.sent[0]
    assert State.load(c.state_path).issuers["0000111111"]["fund"] is False


def test_lookup_failure_never_blocks_an_alert(tmp_path):
    c, n = baseline(tmp_path), FakeNotifier()
    w = world(CLUSTER, fail=True)
    assert run_once(c, w, n, now=NOW)["cluster_alerts"] == 1 and len(n.sent) == 1
    assert "0000111111" not in State.load(c.state_path).issuers                        # not cached: retried later


def test_issuer_cache_expires(tmp_path):
    st = State()
    st.issuers = {"1": {"fund": True, "why": "x", "checked": (NOW - timedelta(days=31)).isoformat()},
                  "2": {"fund": False, "why": "y", "checked": NOW.isoformat()}}
    st.prune(NOW, 7)
    assert list(st.issuers) == ["2"]


# ================= timing line =================
def test_alert_carries_filed_and_sent_times(tmp_path):
    c, n = baseline(tmp_path), FakeNotifier()
    run_once(c, world(CLUSTER), n, now=NOW)                                             # NOW = 10:00 AM ET
    assert n.sent[0].endswith("⏱ SEC accepted the newest filing 9:58 AM ET · alert sent 10:00 AM ET (2 min later)")


def test_timing_line_across_days_and_missing_times():
    p = parse_form4(form4_xml(), "a", "u", "2026-11-04T16:40:00-05:00")[0]
    line, secs = timing_line([p], datetime(2026, 11, 5, 14, 5, tzinfo=timezone.utc))      # 9:05 AM ET next day
    assert line == "⏱ SEC accepted the filing Nov 4, 4:40 PM ET · alert sent Nov 5, 9:05 AM ET (16 h 25 min later)"
    assert secs == pytest.approx(16 * 3600 + 25 * 60)
    assert timing_line([parse_form4(form4_xml(), "a", "u")[0]], NOW) == ("", None)        # no time known: no line
    assert (_duration(90), _duration(3 * 86400)) == ("2 min", "3 days")


def test_old_state_without_filing_times_still_loads(tmp_path):
    d = asdict(parse_form4(form4_xml(), "a", "u")[0])
    d.pop("filed_at")
    st = State({"started": NOW.isoformat(), "purchases": {d["uid"]: d}})
    assert st.all_purchases()[0].filed_at == "" and isinstance(st.all_purchases()[0], Purchase)


def test_edgar_issuer_profile_reads_submissions_json(monkeypatch):
    from insider_monitor.edgar import EdgarClient

    class R:
        def json(self):
            return {"name": "Some ETF Trust", "sic": "", "entityType": "other",
                    "filings": {"recent": {"form": ["NPORT-P", "4", "NPORT-P", "N-CSR"]}}}
    c, urls = EdgarClient("t t@example.com"), []
    monkeypatch.setattr(c, "_get", lambda url: urls.append(url) or R())
    prof = c.issuer_profile("123")
    assert urls == ["https://data.sec.gov/submissions/CIK0000000123.json"]
    assert prof == {"name": "Some ETF Trust", "sic": "", "entity_type": "other", "forms": ["4", "N-CSR", "NPORT-P"]}
    assert classify_issuer(prof)[0] is True

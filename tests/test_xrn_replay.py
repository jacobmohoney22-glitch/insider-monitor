"""Replays the real XRN (Chiron Real Estate) Form 4s from Dec 2026 through the monitor.

What happened live: alerts went out Dec 4 (twice, as filings arrived) and Dec 7 (Hawkins joined), all
within minutes of SEC acceptance. Then on Dec 9 at 7 PM ET a fourth alert went out with no new filing:
the Dec 2 buys had aged out of the 7-day window, the cluster's insider set shrank, its key changed, and
it looked new. That alert showed Fitzgerald at $299K (his $1.0M Dec 2 buy had dropped out) and a
"2 days later" timing line.
"""
from datetime import datetime, timezone
from pathlib import Path

from insider_monitor.config import Config
from insider_monitor.edgar import FeedEntry
from insider_monitor.notify import format_cluster
from insider_monitor.runner import run_once
from tests.helpers import FakeClient, FakeNotifier

FIX = Path(__file__).parent / "fixtures" / "xrn"
# accession, SEC acceptance time (UTC)
FILINGS = [("0001628280-26-077478", "2026-12-04T21:35:02+00:00"),   # Decker (CEO) Dec 2, $96.6K
           ("0001628280-26-077486", "2026-12-04T21:40:25+00:00"),   # Fitzgerald Dec 2-3, 3 rows, $1.30M
           ("0001628280-26-077496", "2026-12-04T21:47:02+00:00"),   # Whitlock (CIO) Dec 4, $33.5K
           ("0001628280-26-077715", "2026-12-07T21:16:25+00:00")]   # Hawkins Dec 3, $99.4K


def at(s):
    return datetime.fromisoformat(s).astimezone(timezone.utc)


def world(upto):
    entries = [FeedEntry(a, "4 - Chiron", f"https://www.sec.gov/Archives/{a}-index.htm", t)
               for a, t in reversed(FILINGS[:upto])]
    return FakeClient(entries, {a: (FIX / f"{a}.xml").read_bytes() for a, _ in FILINGS})


def test_xrn_timeline_no_repeat_alert_when_old_buys_age_out(tmp_path):
    c = Config(sec_name="t", sec_email="t@example.com", state_path=str(tmp_path / "s.json"))
    n = FakeNotifier()
    run_once(c, FakeClient([], {}), n, now=at("2026-12-04T21:00:00+00:00"))          # baseline
    s = run_once(c, world(2), n, now=at("2026-12-04T21:45:14+00:00"))
    assert s["cluster_alerts"] == 1 and s["large_alerts"] == 1                       # Decker+Fitzgerald; Fitzgerald $1.3M
    large = [m for m in n.sent if "LARGE BUY" in m][-1]
    assert "Fitzgerald Charles: $1,304,440 in 3 buys</b> (2026-12-02 to 2026-12-03)" in large
    cluster = [m for m in n.sent if "CLUSTER" in m][-1]
    assert "2 insiders bought $1,400,992" in cluster
    assert "Fitzgerald Charles: $1,304,440 in 3 buys" in cluster
    s = run_once(c, world(3), n, now=at("2026-12-04T21:50:14+00:00"))
    assert s["cluster_alerts"] == 1 and s["large_alerts"] == 0                       # Whitlock joined
    s = run_once(c, world(4), n, now=at("2026-12-07T21:20:17+00:00"))
    assert s["cluster_alerts"] == 1 and s["large_alerts"] == 0                       # Hawkins joined
    assert "4 insiders bought $1,533,925" in n.sent[-1]
    sent = len(n.sent)
    # Dec 10 00:00 UTC (Dec 9, 7 PM ET): the Dec 2 buys leave the window. Before the fix this sent a
    # 4th alert with Fitzgerald at $299K. Now nothing is sent.
    s = run_once(c, world(4), n, now=at("2026-12-10T00:00:24+00:00"))
    assert s["cluster_alerts"] == 0 and s["large_alerts"] == 0 and len(n.sent) == sent


def test_split_large_buy_is_added_up(tmp_path):
    """Two $150K rows by one insider are one $300K large buy (each row alone is under $250K)."""
    from tests.helpers import form4_xml
    c = Config(sec_name="t", sec_email="t@example.com", state_path=str(tmp_path / "s.json"))
    n = FakeNotifier()
    now = at("2026-11-05T15:00:00+00:00")
    run_once(c, FakeClient([], {}), n, now=now)
    xml = form4_xml(owners=(("Jane Doe", "10"),), tx=(("P", "A", 7500, 20.0, "2026-11-03"),
                                                      ("P", "A", 7500, 20.0, "2026-11-04")))
    T = "2026-11-05T14:50:00+00:00"
    w = FakeClient([FeedEntry("acc-1", "4 - X", "https://www.sec.gov/Archives/acc-1-index.htm", T)], {"acc-1": xml})
    s = run_once(c, w, n, now=now)
    assert s["large_alerts"] == 1 and "Jane Doe: $300,000 in 2 buys" in n.sent[-1]
    # a later small buy by the same person does not re-alert; a later big one does
    xml2 = form4_xml(owners=(("Jane Doe", "10"),), tx=(("P", "A", 500, 20.0, "2026-11-05"),))
    xml3 = form4_xml(owners=(("Jane Doe", "10"),), tx=(("P", "A", 20000, 20.0, "2026-11-05"),))
    w2 = FakeClient([FeedEntry("acc-2", "4 - X", "https://www.sec.gov/Archives/acc-2-index.htm", T)] + w.entries,
                    {"acc-1": xml, "acc-2": xml2})
    assert run_once(c, w2, n, now=now)["large_alerts"] == 0
    w3 = FakeClient([FeedEntry("acc-3", "4 - X", "https://www.sec.gov/Archives/acc-3-index.htm", T)] + w2.entries,
                    {"acc-1": xml, "acc-2": xml2, "acc-3": xml3})
    assert run_once(c, w3, n, now=now)["large_alerts"] == 1


def test_old_unalerted_rows_do_not_fire_after_upgrade(tmp_path):
    """Rows saved before the upgrade (each under $250K, filed days ago) don't suddenly alert."""
    from tests.helpers import form4_xml
    c = Config(sec_name="t", sec_email="t@example.com", state_path=str(tmp_path / "s.json"))
    n = FakeNotifier()
    run_once(c, FakeClient([], {}), n, now=at("2026-11-05T15:00:00+00:00"))
    xml = form4_xml(owners=(("Jane Doe", "10"),), tx=(("P", "A", 7500, 20.0, "2026-11-01"),
                                                      ("P", "A", 7500, 20.0, "2026-11-02")))
    old = FakeClient([FeedEntry("acc-1", "4 - X", "https://www.sec.gov/Archives/acc-1-index.htm",
                                "2026-11-02T20:00:00+00:00")], {"acc-1": xml})      # filed 2.8 days ago
    assert run_once(c, old, n, now=at("2026-11-05T15:00:00+00:00"))["large_alerts"] == 0


def test_upgrade_run_is_quiet_then_normal(tmp_path):
    """The first run on the new code remembers existing rows without alerting; later runs alert normally."""
    import json
    from tests.helpers import form4_xml
    c = Config(sec_name="t", sec_email="t@example.com", state_path=str(tmp_path / "s.json"))
    n = FakeNotifier()
    run_once(c, FakeClient([], {}), n, now=at("2026-11-05T15:00:00+00:00"))
    s = json.loads((tmp_path / "s.json").read_text())
    s["upgrades"] = {}                      # as if saved by the old version
    (tmp_path / "s.json").write_text(json.dumps(s))
    xml = form4_xml(owners=(("Jane Doe", "10"),), tx=(("P", "A", 7500, 20.0, "2026-11-04"),
                                                      ("P", "A", 7500, 20.0, "2026-11-05")))
    T0 = "2026-11-05T09:00:00+00:00"                      # filed hours ago (saved by the old version)
    w = FakeClient([FeedEntry("acc-1", "4 - X", "https://www.sec.gov/Archives/acc-1-index.htm", T0)], {"acc-1": xml})
    assert run_once(c, w, n, now=at("2026-11-05T15:00:00+00:00"))["large_alerts"] == 0     # upgrade run: quiet
    T = "2026-11-05T15:05:00+00:00"
    xml2 = form4_xml(owners=(("John Roe", "11"),), tx=(("P", "A", 7500, 20.0, "2026-11-05"),
                                                       ("P", "A", 7600, 20.0, "2026-11-05")))
    w2 = FakeClient([FeedEntry("acc-2", "4 - X", "https://www.sec.gov/Archives/acc-2-index.htm", T)] + w.entries,
                    {"acc-1": xml, "acc-2": xml2})
    assert run_once(c, w2, n, now=at("2026-11-05T15:10:00+00:00"))["large_alerts"] == 1    # next run: normal

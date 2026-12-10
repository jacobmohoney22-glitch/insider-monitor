"""Synthetic SEC / price data for the analysis tests, shaped like the real payloads."""
from __future__ import annotations

import random
from datetime import date, timedelta

import requests

from stock_analysis.models import Bar

TODAY = date(2026, 11, 13)


def make_bars(n=300, start=100.0, step=0.0, noise=1.0, seed=1, volume=1_000_000, end=TODAY):
    rnd, price, out = random.Random(seed), start, []
    d0 = end - timedelta(days=n - 1)
    for i in range(n):
        price = max(1.0, price + step + rnd.uniform(-noise, noise))
        out.append(Bar((d0 + timedelta(days=i)).isoformat(), price, price + rnd.uniform(0.2, 1.0) * noise,
                       price - rnd.uniform(0.2, 1.0) * noise, price, volume))
    return out


def fact(end, val, *, start=None, fp="FY", form="10-K", filed=None):
    e = {"end": end, "val": val, "accn": "0001-26-000001", "fy": int(end[:4]), "fp": fp, "form": form,
         "filed": filed or end}
    if start:
        e["start"] = start
    return e


def make_facts(name="Acme Corp"):
    def usd(*entries):
        return {"units": {"USD": list(entries)}}
    us = {
        "Revenues": usd(fact("2025-12-31", 1100e6, start="2025-01-01"), fact("2024-12-31", 1000e6, start="2024-01-01"),
                        fact("2026-09-30", 300e6, start="2026-07-01", fp="Q3", form="10-Q", filed="2026-11-01"),
                        fact("2025-09-30", 270e6, start="2025-07-01", fp="Q3", form="10-Q", filed="2025-11-01")),
        "NetIncomeLoss": usd(fact("2025-12-31", 100e6, start="2025-01-01"), fact("2024-12-31", 80e6, start="2024-01-01")),
        "OperatingIncomeLoss": usd(fact("2025-12-31", 150e6, start="2025-01-01")),
        "NetCashProvidedByUsedInOperatingActivities": usd(fact("2025-12-31", 150e6, start="2025-01-01")),
        "PaymentsToAcquirePropertyPlantAndEquipment": usd(fact("2025-12-31", 50e6, start="2025-01-01")),
        "CashAndCashEquivalentsAtCarryingValue": usd(fact("2026-09-30", 200e6, fp="Q3", form="10-Q", filed="2026-11-01")),
        "Assets": usd(fact("2026-09-30", 2000e6, fp="Q3", form="10-Q", filed="2026-11-01")),
        "Liabilities": usd(fact("2026-09-30", 1200e6, fp="Q3", form="10-Q", filed="2026-11-01")),
        "StockholdersEquity": usd(fact("2026-09-30", 800e6, fp="Q3", form="10-Q", filed="2026-11-01")),
        "LongTermDebtNoncurrent": usd(fact("2026-09-30", 500e6, fp="Q3", form="10-Q", filed="2026-11-01")),
        "LongTermDebtCurrent": usd(fact("2026-09-30", 50e6, fp="Q3", form="10-Q", filed="2026-11-01")),
        "WeightedAverageNumberOfSharesOutstandingBasic": {"units": {"shares": [
            fact("2025-12-31", 105e6, start="2025-01-01"), fact("2024-12-31", 100e6, start="2024-01-01")]}},
    }
    dei = {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
        {"end": "2026-10-25", "val": 106e6, "form": "10-Q", "filed": "2026-11-01"}]}}}
    return {"entityName": name, "facts": {"us-gaap": us, "dei": dei}}


def make_subs(name="Acme Corp", eight_ks=(), other_forms=(), form4=(), sic="3571",
              reports=(("2026-11-01", "10-Q"),)):
    """eight_ks: (date, 'items,csv'); other_forms: (date, form); form4: (date, accession);
    reports: (date, '10-K' | '10-Q'), read by the going-concern check."""
    rows = [(d, "8-K", it, f"0001-26-9{i:05d}", "x.htm") for i, (d, it) in enumerate(eight_ks)]
    rows += [(d, f, "", f"0001-26-7{i:05d}", "report.htm") for i, (d, f) in enumerate(reports)]
    rows += [(d, f, "", f"0001-26-8{i:05d}", "x.htm") for i, (d, f) in enumerate(other_forms)]
    rows += [(d, "4", "", acc, "xslF345X05/form4.xml") for d, acc in form4]
    return {"name": name, "sic": sic, "filings": {"recent": {
        "filingDate": [r[0] for r in rows], "form": [r[1] for r in rows], "items": [r[2] for r in rows],
        "accessionNumber": [r[3] for r in rows], "primaryDocument": [r[4] for r in rows]}}}


def form4_xml(owner="Jane Doe", cik="111", title="Chief Executive Officer", director=False, ten_pct=False,
              plan=False, tx=(("P", "A", 5000, 20.0, "2026-11-05", 25000),)):
    rows = ""
    for code, ad, shares, price, d, post in tx:
        rows += f"""<nonDerivativeTransaction><transactionDate><value>{d}</value></transactionDate>
          <transactionCoding><transactionCode>{code}</transactionCode></transactionCoding>
          <transactionAmounts><transactionShares><value>{shares}</value></transactionShares>
          <transactionPricePerShare><value>{price}</value></transactionPricePerShare>
          <transactionAcquiredDisposedCode><value>{ad}</value></transactionAcquiredDisposedCode></transactionAmounts>
          <postTransactionAmounts><sharesOwnedFollowingTransaction><value>{post}</value></sharesOwnedFollowingTransaction></postTransactionAmounts>
          </nonDerivativeTransaction>"""
    return f"""<?xml version="1.0"?><ownershipDocument>{'<aff10b5One>1</aff10b5One>' if plan else ''}
      <reportingOwner><reportingOwnerId><rptOwnerCik>{cik}</rptOwnerCik><rptOwnerName>{owner}</rptOwnerName></reportingOwnerId>
      <reportingOwnerRelationship><isDirector>{1 if director else 0}</isDirector><isOfficer>{1 if title else 0}</isOfficer>
      <isTenPercentOwner>{1 if ten_pct else 0}</isTenPercentOwner><officerTitle>{title}</officerTitle></reportingOwnerRelationship></reportingOwner>
      <nonDerivativeTable>{rows}</nonDerivativeTable>
      <derivativeTable><derivativeTransaction><transactionCoding><transactionCode>P</transactionCode></transactionCoding></derivativeTransaction></derivativeTable>
    </ownershipDocument>""".encode()


class Resp:
    def __init__(self, status=200, text="", data=None, content=b""):
        self.status_code, self.text, self._data, self.content = status, text, data, content

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class FakeHttp:
    """routes: list of (url_prefix, Resp | Exception)."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def get(self, url, **kw):
        self.calls.append(url)
        for prefix, r in self.routes:
            if url.startswith(prefix):
                if isinstance(r, Exception):
                    raise r
                return r
        raise requests.ConnectionError("no route for " + url)


class FakeSources:
    def __init__(self, subs=None, facts="default", bars="default", spy="default", form4=None, cik="123", fail=(),
                 report_text="<p>The Company had a good year.</p>"):
        self.subs = subs if subs is not None else make_subs()
        self.facts = make_facts() if facts == "default" else facts
        self.bars = make_bars() if bars == "default" else bars
        self.spy = make_bars(seed=9, step=0.05) if spy == "default" else spy
        self.form4, self.cik, self.fail = form4 or {}, cik, set(fail)
        self.report_text = report_text
        self.press: dict = {}

    def _maybe(self, what):
        if what in self.fail:
            raise requests.ConnectionError(f"{what} down")

    def cik_for_ticker(self, t):
        self._maybe("cik")
        return self.cik

    def submissions(self, cik):
        self._maybe("subs")
        return self.subs

    def companyfacts(self, cik):
        self._maybe("facts")
        return self.facts

    def form4_xml(self, cik, acc, fname):
        self._maybe("form4")
        if acc not in self.form4:
            raise requests.ConnectionError("missing " + acc)
        return self.form4[acc]

    def filing_text(self, cik, acc, fname):
        self._maybe("report")
        return self.press.get((acc, fname), self.report_text)

    def filing_index(self, cik, acc):
        """File names in a filing: press releases registered with add_press()."""
        return [name for (a, name) in self.press if a == acc]

    def add_press(self, acc, name, html):
        self.press[(acc, name)] = html

    def prices(self, sym):
        self._maybe("prices")
        bars = self.spy if sym == "SPY" else self.bars
        return (bars, "fake", []) if bars else ([], "", ["fake: no data"])

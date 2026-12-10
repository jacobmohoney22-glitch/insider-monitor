from __future__ import annotations

from .prices import fetch_prices


class Sources:
    """All network access for the analysis, in one place (easy to fake in tests)."""

    def __init__(self, http):
        self.http = http
        self._tickers: dict[str, str] | None = None
        self._blocked: set[str] = set()          # price providers that refused us this run

    def cik_for_ticker(self, ticker: str) -> str | None:
        if self._tickers is None:
            r = self.http.get("https://www.sec.gov/files/company_tickers.json")
            r.raise_for_status()
            self._tickers = {str(v["ticker"]).upper(): str(v["cik_str"]) for v in r.json().values()}
        t = ticker.upper()
        return self._tickers.get(t) or self._tickers.get(t.replace(".", "-"))

    def submissions(self, cik: str) -> dict:
        r = self.http.get(f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json")
        r.raise_for_status()
        return r.json()

    def companyfacts(self, cik: str) -> dict | None:
        r = self.http.get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json")
        if r.status_code == 404:
            return None                      # no XBRL financials on file (funds, trusts, new filers)
        r.raise_for_status()
        return r.json()

    def form4_xml(self, cik: str, accession: str, filename: str) -> bytes:
        url = (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
               f"{accession.replace('-', '')}/{filename}")
        r = self.http.get(url)
        r.raise_for_status()
        return r.content

    def filing_text(self, cik: str, accession: str, filename: str, max_bytes: int = 25_000_000) -> str:
        """Text of one filing document (used for the going-concern check)."""
        url = (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
               f"{accession.replace('-', '')}/{filename}")
        r = self.http.get(url)
        r.raise_for_status()
        return r.content[:max_bytes].decode("utf-8", errors="replace")

    def filing_index(self, cik: str, accession: str) -> list[str]:
        """File names inside one filing (to find press-release exhibits)."""
        url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/index.json"
        r = self.http.get(url)
        r.raise_for_status()
        return [i.get("name", "") for i in (r.json().get("directory") or {}).get("item", [])]

    def prices(self, symbol: str):
        return fetch_prices(self.http, symbol, skip=self._blocked)

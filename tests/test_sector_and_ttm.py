from stock_analysis.fundamentals import extract_fundamentals, shares_year_ago, ttm
from stock_analysis.report import sector_line
from stock_analysis.sector import compare, sector_for, sub_industry
from types import SimpleNamespace as NS


def _ni(start, end, val, form="10-Q", fp="Q3"):
    return {"start": start, "end": end, "val": val, "form": form, "fp": fp, "filed": end}


def facts(ni, shares):
    return {"facts": {"us-gaap": {"NetIncomeLoss": {"units": {"USD": ni}},
                                  "Assets": {"units": {"USD": [{"end": "2026-09-30", "val": 1e9, "form": "10-Q", "filed": "2026-11-01"}]}}},
                      "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": shares}}}}}


# CVBF-like: all-stock merger in April 2026 (shares 137M -> 175M), FY2025 profit 209M
NI = [_ni("2025-01-01", "2025-12-31", 209e6, "10-K", "FY"),
      _ni("2025-01-01", "2025-09-30", 154e6), _ni("2025-07-01", "2025-09-30", 53e6),
      _ni("2026-01-01", "2026-09-30", 177e6), _ni("2026-07-01", "2026-09-30", 78e6)]
SH = [{"end": d, "val": v, "form": "10-Q", "filed": d} for d, v in
      (("2025-11-06", 136.8e6), ("2026-02-20", 135.8e6), ("2026-10-30", 174.5e6))]


def test_last_twelve_months_profit():
    assert ttm(facts(NI, SH), ["NetIncomeLoss"]) == (209e6 + 177e6 - 154e6, "2026-09-30")


def test_ttm_falls_back_to_fiscal_year_without_newer_10q():
    assert ttm(facts(NI[:1], SH), ["NetIncomeLoss"]) == (209e6, "2025-12-31")


def test_share_count_change_catches_a_merger_this_year():
    f = extract_fundamentals(facts(NI, SH))
    assert shares_year_ago(facts(NI, SH), "2026-10-30") == 136.8e6
    assert round(f.share_growth, 2) == 0.28 and f.ni_q == 78e6 and f.ni_ttm == 232e6


def test_sector_mapping():
    assert sector_for("6022") == ("XLF", "financials") and sub_industry("6022")[:2] == ("KRE", "regional banks")
    assert sector_for("2836") == ("XLV", "health care") and sub_industry("2836")[:2] == ("XBI", "biotech")
    assert sector_for("3674") == ("XLK", "technology") and sub_industry("3674")[:2] == ("SMH", "semiconductors")
    assert sub_industry("6798", "healthcare", "WELL")[2] == ["VTR", "OHI", "DOC", "SBRA", "CTRE", "NHI"]
    assert sub_industry("6798", "mortgage")[0] == "REM" and sub_industry("6798") is None
    assert sector_for("6770") is None and sector_for("") is None and sector_for("0100") is None


def test_sector_compare_and_line():
    assert compare(-0.11, -0.10) == "with" and compare(-0.20, -0.05) == "worse" and compare(0.10, -0.02) == "better"
    assert compare(None, 0.1) is None
    s = NS(ret_1m=-0.11, ret_3m=-0.08, ret_1y=0.04)
    e = NS(ret_1m=-0.10, ret_3m=-0.11, ret_1y=0.05)
    line = sector_line(s, ("KRE", "regional banks", e))
    assert line.startswith("Sector (regional banks, KRE): 1m -11% vs -10%") and "moving with its group" in line
    peers = sector_line(s, ("peers: WELL, VTR", "healthcare REITs", e))
    assert peers.startswith("Peers (healthcare REITs, avg of WELL, VTR): 1m -11%")
    assert sector_line(s, ("XLRE", "real estate", e), prefix="Broad sector").startswith("Broad sector (real estate, XLRE)")

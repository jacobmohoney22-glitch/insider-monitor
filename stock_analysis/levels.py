from __future__ import annotations

from dataclasses import dataclass, field
from math import floor

from .config import AnalysisConfig
from .indicators import StockStats

CONVICTION_MULT = {"High": 1.25, "Moderate": 1.0, "Low": 0.5}
RISK_MULT = {"Low": 1.0, "Moderate": 1.0, "Elevated": 0.75, "High": 0.5}


@dataclass
class Levels:
    entry: float
    atr: float
    stop: float
    stop_pct: float
    stop_basis: str
    risk_per_share: float
    targets: list[tuple[float, float, float]] = field(default_factory=list)   # (R multiple, price, % gain)
    resistance: float = 0.0
    size_mult: float = 1.0
    shares: int | None = None
    position_usd: float | None = None
    risk_usd: float | None = None
    notes: list[str] = field(default_factory=list)


def compute_levels(s: StockStats, conviction: str, risk: str, cfg: AnalysisConfig) -> Levels | None:
    """Mechanical stop / target levels from volatility and recent support. Not a prediction."""
    if not s.atr14 or s.atr14 <= 0:
        return None
    p, a = s.price, s.atr14
    atr_stop = p - cfg.atr_stop_mult * a
    support_stop = s.low20 - 0.25 * a
    stop, basis = (support_stop, "just below the 20-day low") if support_stop >= atr_stop else \
                  (atr_stop, f"{cfg.atr_stop_mult:g} x average daily range below price")
    if p - stop < cfg.min_atr_mult * a:
        stop, basis = p - cfg.min_atr_mult * a, f"minimum {cfg.min_atr_mult:g} x average daily range"
    cap = p * (1 - cfg.max_loss_pct / 100)
    if stop < cap:
        stop, basis = cap, f"capped at {cfg.max_loss_pct:g}% maximum loss"
    risk_ps = p - stop
    lv = Levels(entry=p, atr=a, stop=stop, stop_pct=stop / p - 1, stop_basis=basis, risk_per_share=risk_ps,
                targets=[(m, p + m * risk_ps, m * risk_ps / p) for m in cfg.tp_multiples], resistance=s.hi52)
    lv.size_mult = max(0.25, min(1.5, CONVICTION_MULT.get(conviction, 1.0) * RISK_MULT.get(risk, 1.0)))
    above = [f"{m:g}R" for m, price, _ in lv.targets if price > s.hi52]
    if above:
        lv.notes.append(f"{' and '.join(above)} target{'s are' if len(above) > 1 else ' is'} above the 52-week high "
                        f"(${s.hi52:,.2f}): untested price territory")
    if cfg.account_size > 0 and risk_ps > 0:
        budget = cfg.account_size * cfg.risk_per_trade_pct / 100 * lv.size_mult
        n = floor(budget / risk_ps)
        cap_n = floor(cfg.account_size * cfg.max_position_pct / 100 / p)
        if n > cap_n:
            n = cap_n
            lv.notes.append(f"size limited to {cfg.max_position_pct:g}% of account")
        lv.shares, lv.position_usd, lv.risk_usd = n, n * p, n * risk_ps
    return lv

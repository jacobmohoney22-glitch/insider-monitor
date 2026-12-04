from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from math import floor

from .config import AnalysisConfig
from .indicators import StockStats

# Only used when AnalysisConfig.size_by_score is True. Off by default: the scores are not
# validated yet, so they should not change how much money goes into a trade.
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
    too_volatile: bool = False          # the volatility stop is wider than MAX_LOSS_PCT
    time_exit: str = ""                 # review / exit date if neither the stop nor a target is hit
    notes: list[str] = field(default_factory=list)


def compute_levels(s: StockStats, conviction: str, risk: str, cfg: AnalysisConfig) -> Levels | None:
    """Mechanical stop / target levels from volatility. Not a prediction.

    The stop is always ATR_STOP_MULT x ATR(14) below the price, so ordinary daily swings don't trigger it.
    MAX_LOSS_PCT never moves the stop closer (that only puts it inside normal noise and, with risk-based
    sizing, makes the position BIGGER); instead the report warns that the stock is too volatile for it."""
    if not s.atr14 or s.atr14 <= 0:
        return None
    p, a = s.price, s.atr14
    stop = p - cfg.atr_stop_mult * a
    basis = f"{cfg.atr_stop_mult:g} x average daily range below price"
    notes: list[str] = []
    if stop <= 0.01 * p:
        stop, basis = 0.01 * p, "volatility stop would be below zero"
    risk_ps = p - stop
    loss_pct = risk_ps / p * 100
    lv = Levels(entry=p, atr=a, stop=stop, stop_pct=stop / p - 1, stop_basis=basis, risk_per_share=risk_ps,
                targets=[(m, p + m * risk_ps, m * risk_ps / p) for m in cfg.tp_multiples], resistance=s.hi52)
    if loss_pct > cfg.max_loss_pct:
        lv.too_volatile = True
        size_hint = ("the share count below is already reduced for it" if cfg.account_size > 0
                     else "set ACCOUNT_SIZE to see a position size that allows for it")
        notes.append(f"Too volatile for your {cfg.max_loss_pct:g}% max-loss setting: the stop needs {loss_pct:.0f}% "
                     f"room. Skip it, or accept a small position ({size_hint})")
    try:
        lv.time_exit = (date.fromisoformat(s.price_date) + timedelta(days=cfg.hold_days)).isoformat()
    except ValueError:
        lv.time_exit = ""
    if cfg.size_by_score:
        lv.size_mult = max(0.25, min(1.5, CONVICTION_MULT.get(conviction, 1.0) * RISK_MULT.get(risk, 1.0)))
    above = [f"{m:g}R" for m, price, _ in lv.targets if price > s.hi52]
    if above:
        notes.append(f"{' and '.join(above)} target{'s are' if len(above) > 1 else ' is'} above the 52-week high "
                     f"(${s.hi52:,.2f}): untested price territory")
    if cfg.account_size > 0 and risk_ps > 0:
        budget = cfg.account_size * cfg.risk_per_trade_pct / 100 * lv.size_mult
        n = floor(budget / risk_ps)
        cap_n = floor(cfg.account_size * cfg.max_position_pct / 100 / p)
        if n > cap_n:
            n = cap_n
            notes.append(f"size limited to {cfg.max_position_pct:g}% of account")
        lv.shares, lv.position_usd, lv.risk_usd = n, n * p, n * risk_ps
    lv.notes = notes
    return lv

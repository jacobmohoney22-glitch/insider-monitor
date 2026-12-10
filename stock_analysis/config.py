from __future__ import annotations

import os
from dataclasses import dataclass


def _num(env, key, default, cast=float):
    v = env.get(key)
    return default if v is None or str(v).strip() == "" else cast(str(v).strip())


@dataclass(frozen=True)
class AnalysisConfig:
    sec_name: str = ""
    sec_email: str = ""
    # stop-loss / take-profit rules (mechanical risk management, not predictions)
    atr_stop_mult: float = 2.5       # stop = price - this x ATR(14), always (outside normal daily swings)
    max_loss_pct: float = 15.0       # if that stop is farther than this % below price: warn "too volatile"
    tp_multiples: tuple = (1.5, 3.0) # reference levels as multiples of the risk (R), not predictions
    hold_days: int = 182             # time limit: review / exit after about 6 months (insider-buy studies use months)
    size_by_score: bool = False      # scale position size by signal and risk band (off until a backtest supports it)
    # optional position sizing; 0 = just report levels in R terms
    account_size: float = 0.0
    risk_per_trade_pct: float = 1.0
    max_position_pct: float = 20.0
    # data limits
    history_months: int = 12
    history_cap: int = 120           # max Form 4 filings read per company
    window_days: int = 30            # every open-market buy at the company in this many days is analysed
    detail: str = "compact"          # compact: one ~12-line message; full: the long report (debugging)
    deadline_s: float = 240.0        # total time budget for all analyses in one run

    @classmethod
    def from_env(cls, env=None) -> "AnalysisConfig":
        env = os.environ if env is None else env
        s = lambda k: (env.get(k) or "").strip()
        return cls(
            sec_name=s("SEC_NAME"), sec_email=s("SEC_EMAIL"),
            atr_stop_mult=_num(env, "ATR_STOP_MULT", 2.5),
            max_loss_pct=_num(env, "MAX_LOSS_PCT", 15.0),
            account_size=_num(env, "ACCOUNT_SIZE", 0.0),
            risk_per_trade_pct=_num(env, "RISK_PER_TRADE_PCT", 1.0),
            deadline_s=_num(env, "ANALYSIS_DEADLINE_S", 240.0),
            window_days=_num(env, "ANALYSIS_WINDOW_DAYS", 30, int),
            detail="full" if s("DETAIL").lower() == "full" else "compact",
        )

    @property
    def user_agent(self) -> str:
        return f"{self.sec_name} ({self.sec_email})"

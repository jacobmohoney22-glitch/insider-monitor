from __future__ import annotations

import argparse
import os
import re
from datetime import datetime, timezone

from .config import AnalysisConfig
from .http import Deadline, Http
from .models import Signal
from .report import analyze, format_report
from .sources import Sources
from .telegram import send


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Analyze one stock using free SEC and price data")
    ap.add_argument("ticker")
    ap.add_argument("--dry-run", action="store_true", help="print the report instead of sending it")
    args = ap.parse_args(argv)
    acfg = AnalysisConfig.from_env()
    if not (acfg.sec_name and acfg.sec_email):
        raise SystemExit("SEC_NAME and SEC_EMAIL are required (SEC fair-access policy).")
    src = Sources(Http(acfg.user_agent, Deadline(acfg.deadline_s)))
    rep = analyze(src, Signal(ticker=args.ticker.upper().strip()), acfg, datetime.now(timezone.utc).date())
    text = format_report(rep, label="ANALYSIS")
    if args.dry_run:
        print(re.sub(r"<[^>]+>", "", text))
        return
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN", ""), os.environ.get("TELEGRAM_CHAT_ID", "")
    if not (token and chat):
        raise SystemExit("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required (or use --dry-run).")
    send(token, chat, text)


if __name__ == "__main__":
    main()

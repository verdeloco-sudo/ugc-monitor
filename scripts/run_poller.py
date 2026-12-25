"""Standalone poller for cron / GitHub Actions (no server required).

    python scripts/run_poller.py --once                 # one cycle, exit
    python scripts/run_poller.py --interval-min 5       # loop forever
    python scripts/run_poller.py --once --pages 1 --db data/ugc_monitor.db

Exit code is non-zero only when the search itself fails; enrichment
failures are reported inside the JSON summary's ``errors`` list.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.db.database import Database  # noqa: E402
from src.poller.client import RobloxClient  # noqa: E402
from src.poller.monitor import Monitor  # noqa: E402


def run_cycle(db: Database, pages: int, client: RobloxClient) -> dict:
    db.ensure_seed_watchlist()
    webhook = db.get_setting("discord_webhook_url") or os.environ.get(
        "DISCORD_WEBHOOK_URL"
    )
    monitor = Monitor(db=db, client=client, pages=pages, webhook_url=webhook)
    return monitor.poll_once().to_dict()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="data/ugc_monitor.db")
    parser.add_argument("--pages", type=int, default=2, help="search pages per cycle (120 items each)")
    parser.add_argument("--once", action="store_true", help="run a single cycle and exit")
    parser.add_argument("--interval-min", type=float, default=5.0, help="minutes between cycles (loop mode)")
    args = parser.parse_args()

    db = Database(args.db)
    client = RobloxClient()
    try:
        while True:
            summary = run_cycle(db, args.pages, client)
            print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
            if args.once:
                return 1 if any(e.startswith("search failed") for e in summary["errors"]) else 0
            time.sleep(max(60.0, args.interval_min * 60.0))
    finally:
        client.close()
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())

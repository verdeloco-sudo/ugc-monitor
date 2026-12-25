"""Insert the five researched brand accounts into watchlist_creators.

Idempotent: safe to run repeatedly. Usage:
    python scripts/seed_watchlist.py [--db data/ugc_monitor.db]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.db.database import Database  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="data/ugc_monitor.db")
    args = parser.parse_args()

    db = Database(args.db)
    inserted = db.ensure_seed_watchlist()
    rows = db.list_watchlist()
    print(f"inserted {inserted} new row(s); watchlist now has {len(rows)} creator(s):")
    for row in rows:
        print(
            f"  id={row['id']} creator_id={row['creator_id']} "
            f"name={row['creator_name']!r} reason={row['reason']} note={row['note']}"
        )
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

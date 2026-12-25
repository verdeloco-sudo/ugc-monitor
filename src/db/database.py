"""SQLite storage layer for the Roblox Free-UGC Event Monitor.

Uses only the Python standard library (``sqlite3``) so the project runs
anywhere Python 3.10+ runs. Schema follows the project specification, with
three deliberate, documented additions:

* ``items.thumbnail_url``, ``items.collectible_item_id``,
  ``items.off_sale_deadline``, ``items.universe_id`` and ``items.brand``
  cache fields recovered from the live catalog/games/thumbnails payloads.
* ``watchlist_creators`` keeps a surrogate ``id`` primary key and a nullable
  UNIQUE ``creator_id``. Reason: the seeded brand accounts are known by
  *name* first; their numeric creator IDs are resolved/backfilled later when
  a matching item appears in the catalog feed. A plain
  ``creator_id INTEGER PRIMARY KEY`` cannot hold several name-only seeds.
* a ``settings`` key/value table for poll interval and the Discord webhook.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY,
  name TEXT,
  description TEXT,
  price INTEGER,
  sale_location_type INTEGER,
  total_quantity INTEGER,
  units_remaining INTEGER,
  root_place_id INTEGER,
  universe_name TEXT,
  creator_name TEXT,
  creator_id INTEGER,
  creator_verified INTEGER,
  is_officially_licensed INTEGER,
  is_community_licensed INTEGER,
  favorite_count INTEGER,
  is_off_sale INTEGER,
  item_created_utc TEXT,
  first_seen TEXT,
  last_checked TEXT,
  status TEXT,
  thumbnail_url TEXT,
  collectible_item_id TEXT,
  off_sale_deadline TEXT,
  universe_id INTEGER,
  brand INTEGER DEFAULT 0,
  resolved_via TEXT,
  brand_tier TEXT
);

CREATE TABLE IF NOT EXISTS creator_defaults (
  creator_id INTEGER PRIMARY KEY,
  root_place_id INTEGER,
  universe_id INTEGER,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS watchlist_creators (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  creator_id INTEGER UNIQUE,
  creator_name TEXT NOT NULL UNIQUE,
  reason TEXT,
  note TEXT
);

CREATE TABLE IF NOT EXISTS events_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  item_id INTEGER,
  event_type TEXT,
  payload TEXT,
  created_at TEXT
);

CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT
);

CREATE INDEX IF NOT EXISTS idx_items_status ON items(status);
CREATE INDEX IF NOT EXISTS idx_items_first_seen ON items(first_seen);
"""

# Seed watchlist from the December 2026 brand research (spec section 4).
# Creator IDs are filled in automatically when a matching creator appears
# in the catalog feed (see Monitor.poll_once); experience/item references
# are kept in `note` for humans.
SEED_WATCHLIST: list[dict[str, Any]] = [
    {
        "creator_name": "Crunchyroll LLC",
        "reason": "manual",
        "note": "A Returner's Magic x Crunchyroll, experience 95517353097886",
    },
    {
        "creator_name": "ONE PIECE official",
        "reason": "manual",
        "note": "ONE PIECE GRAND ARENA, experience 18139069423; "
        "Luffy's Axe catalog item 74371500385095",
    },
    {
        "creator_name": "Красный Октябрь | Фабрика",
        "reason": "manual",
        "note": "4 items, 750 copies each (December 2026 research)",
    },
    {
        "creator_name": "Золотое Яблоко TEENS",
        "reason": "manual",
        "note": "2 items, 40 and 490 copies (December 2026 research)",
    },
    {
        "creator_name": "Medal.tv",
        "reason": "manual",
        "note": "Medal Hub, experience 97365084040300",
    },
]


class Database:
    """Thread-safe SQLite wrapper. One instance per process."""

    def __init__(self, path: str | Path = "data/ugc_monitor.db") -> None:
        self.path = Path(path)
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(SCHEMA)
            self._migrate()
            self._conn.commit()

    # ------------------------------------------------------------------
    # schema helpers
    # ------------------------------------------------------------------
    def _migrate(self) -> None:
        """Additive migrations for databases created by older builds."""
        cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(items)").fetchall()
        }
        additions = {
            "thumbnail_url": "TEXT",
            "collectible_item_id": "TEXT",
            "off_sale_deadline": "TEXT",
            "universe_id": "INTEGER",
            "brand": "INTEGER DEFAULT 0",
            "resolved_via": "TEXT",
            "brand_tier": "TEXT",
        }
        for name, decl in additions.items():
            if name not in cols:
                self._conn.execute(f"ALTER TABLE items ADD COLUMN {name} {decl}")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------
    # items
    # ------------------------------------------------------------------
    _ITEM_COLUMNS = [
        "id", "name", "description", "price", "sale_location_type",
        "total_quantity", "units_remaining", "root_place_id",
        "universe_name", "creator_name", "creator_id", "creator_verified",
        "is_officially_licensed", "is_community_licensed", "favorite_count",
        "is_off_sale", "item_created_utc", "first_seen", "last_checked",
        "status", "thumbnail_url", "collectible_item_id",
        "off_sale_deadline", "universe_id", "brand", "resolved_via",
        "brand_tier",
    ]

    def get_item(self, item_id: int) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM items WHERE id = ?", (item_id,)
            ).fetchone()
        return dict(row) if row else None

    def get_all_ids(self) -> set[int]:
        with self._lock:
            rows = self._conn.execute("SELECT id FROM items").fetchall()
        return {int(r["id"]) for r in rows}

    def upsert_item(
        self, item: dict[str, Any], now_iso: str
    ) -> tuple[bool, Optional[dict[str, Any]]]:
        """Insert or update an item.

        Returns ``(inserted, previous_row_or_None)``. ``first_seen`` is set
        only on insert and preserved on update.
        """
        previous = self.get_item(int(item["id"]))
        inserted = previous is None
        values: dict[str, Any] = {}
        for col in self._ITEM_COLUMNS:
            if col in ("first_seen", "last_checked"):
                continue
            if col in item:
                values[col] = item[col]
        if inserted:
            values["first_seen"] = now_iso
        values["last_checked"] = now_iso
        columns = list(values.keys())
        placeholders = ", ".join("?" for _ in columns)
        updates = ", ".join(
            f"{c} = excluded.{c}" for c in columns if c != "id"
        )
        sql = (
            f"INSERT INTO items ({', '.join(columns)}) VALUES ({placeholders}) "
            f"ON CONFLICT(id) DO UPDATE SET {updates}"
        )
        with self._lock:
            self._conn.execute(sql, [values[c] for c in columns])
            self._conn.commit()
        return inserted, previous

    def get_items(
        self,
        tab: str = "feed",
        limit: int = 120,
        offset: int = 0,
        query: Optional[str] = None,
        tier: Optional[str] = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """Return (rows, total) for a UI tab.

        Tabs: ``feed`` (live, newest first), ``new``, ``almost_gone``
        (ascending remaining stock), ``sold_out`` (sold_out/ended in the
        last 72h by last_checked), ``watchlist`` (brand/watchlist creators),
        ``all``.
        """
        where: list[str] = []
        params: list[Any] = []
        order = "first_seen DESC, id DESC"
        _not_generic = "(brand_tier IS NULL OR brand_tier != 'generic')"
        if tab == "new":
            where.append(f"status = 'new' AND {_not_generic}")
        elif tab == "almost_gone":
            where.append(f"status = 'almost_gone' AND {_not_generic}")
            order = "units_remaining ASC, first_seen DESC"
        elif tab == "sold_out":
            where.append(f"status IN ('sold_out', 'ended') AND {_not_generic}")
            order = "last_checked DESC"
        elif tab == "feed":
            where.append(f"status IN ('new', 'active', 'almost_gone') AND {_not_generic}")
        elif tab == "unverified":
            where.append("brand_tier = 'brand_unverified'")
            order = "favorite_count DESC, first_seen DESC"
        elif tab == "watchlist":
            ids, names = self.watchlist_sets()
            # brand flag covers verified/licensed; watchlist match is
            # evaluated in Python because it is name-or-id based.
            rows, _total = self.get_items("all", limit=100000, offset=0, query=query)
            matched = [
                r
                for r in rows
                if int(r.get("brand") or 0) == 1
                or (r.get("creator_id") in ids if r.get("creator_id") is not None else False)
                or ((r.get("creator_name") or "").strip().lower() in names)
            ]
            matched.sort(key=lambda r: (r.get("first_seen") or ""), reverse=True)
            return matched[offset : offset + limit], len(matched)
        elif tab == "all":
            if tier:
                tier_map = {
                    "confirmed": "brand_confirmed",
                    "unverified": "brand_unverified",
                    "generic": "generic",
                }
                mapped = tier_map.get(tier, tier)
                if mapped not in ("brand_confirmed", "brand_unverified", "generic"):
                    raise ValueError(f"unknown tier: {tier!r}")
                where.append("brand_tier = ?")
                params.append(mapped)
        else:
            raise ValueError(f"unknown tab: {tab!r}")
        if query:
            where.append(
                "(lower(name) LIKE ? OR lower(coalesce(creator_name,'')) LIKE ? "
                "OR lower(coalesce(universe_name,'')) LIKE ?)"
            )
            like = f"%{query.strip().lower()}%"
            params += [like, like, like]
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        with self._lock:
            total = self._conn.execute(
                f"SELECT COUNT(*) AS c FROM items{clause}", params
            ).fetchone()["c"]
            rows = self._conn.execute(
                f"SELECT * FROM items{clause} ORDER BY {order} LIMIT ? OFFSET ?",
                [*params, int(limit), int(offset)],
            ).fetchall()
        return [dict(r) for r in rows], int(total)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT status, COUNT(*) AS c FROM items GROUP BY status"
            ).fetchall()
            total = self._conn.execute("SELECT COUNT(*) AS c FROM items").fetchone()["c"]
        by_status = {(r["status"] or "unknown"): int(r["c"]) for r in rows}
        with self._lock:
            tier_rows = self._conn.execute(
                "SELECT brand_tier, COUNT(*) AS c FROM items GROUP BY brand_tier"
            ).fetchall()
        by_tier = {(r["brand_tier"] or "unknown"): int(r["c"]) for r in tier_rows}
        return {
            "total_items": int(total),
            "by_status": by_status,
            "by_tier": by_tier,
            "watchlist_count": len(self.list_watchlist()),
            "last_poll_at": self.get_setting("last_poll_at"),
            "last_poll_summary": json.loads(self.get_setting("last_poll_summary") or "null"),
        }

    # ------------------------------------------------------------------
    # events
    # ------------------------------------------------------------------
    def log_event(
        self, item_id: Optional[int], event_type: str, payload: dict[str, Any], now_iso: str
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO events_log (item_id, event_type, payload, created_at) "
                "VALUES (?, ?, ?, ?)",
                (item_id, event_type, json.dumps(payload, ensure_ascii=False), now_iso),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def list_events(
        self, item_id: Optional[int] = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        with self._lock:
            if item_id is None:
                rows = self._conn.execute(
                    "SELECT * FROM events_log ORDER BY id DESC LIMIT ?", (int(limit),)
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM events_log WHERE item_id = ? ORDER BY id DESC LIMIT ?",
                    (int(item_id), int(limit)),
                ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["payload"] = json.loads(d["payload"] or "{}")
            except (TypeError, ValueError):
                pass
            out.append(d)
        return out

    # ------------------------------------------------------------------
    # watchlist
    # ------------------------------------------------------------------
    def ensure_seed_watchlist(self) -> int:
        """Insert the five researched brand accounts if missing."""
        inserted = 0
        for seed in SEED_WATCHLIST:
            existing = self._watchlist_by_name(seed["creator_name"])
            if existing is None:
                self.add_creator(
                    creator_id=seed.get("creator_id"),
                    creator_name=seed["creator_name"],
                    reason=seed["reason"],
                    note=seed.get("note"),
                )
                inserted += 1
        return inserted

    def _watchlist_by_name(self, name: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM watchlist_creators WHERE lower(creator_name) = lower(?)",
                (name,),
            ).fetchone()
        return dict(row) if row else None

    def add_creator(
        self,
        creator_id: Optional[int],
        creator_name: str,
        reason: str = "manual",
        note: Optional[str] = None,
    ) -> dict[str, Any]:
        """Add a watchlist creator, backfilling the ID on a name match."""
        creator_name = (creator_name or "").strip()
        if not creator_name and creator_id is None:
            raise ValueError("creator_name or creator_id is required")
        existing = None
        if creator_id is not None:
            with self._lock:
                row = self._conn.execute(
                    "SELECT * FROM watchlist_creators WHERE creator_id = ?",
                    (int(creator_id),),
                ).fetchone()
            existing = dict(row) if row else None
        if existing is None and creator_name:
            existing = self._watchlist_by_name(creator_name)
        if existing is not None:
            # Backfill a missing numeric ID; never duplicate the row.
            if existing.get("creator_id") is None and creator_id is not None:
                with self._lock:
                    self._conn.execute(
                        "UPDATE watchlist_creators SET creator_id = ? WHERE id = ?",
                        (int(creator_id), int(existing["id"])),
                    )
                    self._conn.commit()
                existing = self._watchlist_by_name(existing["creator_name"])
            return existing  # type: ignore[return-value]
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO watchlist_creators (creator_id, creator_name, reason, note) "
                "VALUES (?, ?, ?, ?)",
                (
                    int(creator_id) if creator_id is not None else None,
                    creator_name,
                    reason,
                    note,
                ),
            )
            self._conn.commit()
            row_id = int(cur.lastrowid)
        return self.get_watchlist_creator(row_id)  # type: ignore[return-value]

    def get_watchlist_creator(self, row_id: int) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM watchlist_creators WHERE id = ?", (int(row_id),)
            ).fetchone()
        return dict(row) if row else None

    def remove_creator(self, creator_key: Any) -> bool:
        """Remove by surrogate id, creator_id, or exact (case-insensitive) name."""
        with self._lock:
            deleted = 0
            if isinstance(creator_key, int):
                cur = self._conn.execute(
                    "DELETE FROM watchlist_creators WHERE id = ? OR creator_id = ?",
                    (creator_key, creator_key),
                )
                deleted = cur.rowcount
            else:
                cur = self._conn.execute(
                    "DELETE FROM watchlist_creators WHERE lower(creator_name) = lower(?)",
                    (str(creator_key),),
                )
                deleted = cur.rowcount
            self._conn.commit()
        return bool(deleted)

    def list_watchlist(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM watchlist_creators ORDER BY creator_name"
            ).fetchall()
        return [dict(r) for r in rows]

    def watchlist_sets(self) -> tuple[set[int], set[str]]:
        rows = self.list_watchlist()
        ids = {int(r["creator_id"]) for r in rows if r.get("creator_id") is not None}
        names = {(r["creator_name"] or "").strip().lower() for r in rows}
        return ids, names

    def backfill_creator_id(self, creator_name: str, creator_id: int) -> bool:
        existing = self._watchlist_by_name(creator_name)
        if existing is None or existing.get("creator_id") is not None:
            return False
        with self._lock:
            self._conn.execute(
                "UPDATE watchlist_creators SET creator_id = ? WHERE id = ?",
                (int(creator_id), int(existing["id"])),
            )
            self._conn.commit()
        return True

    # ------------------------------------------------------------------
    # creator defaults (games-bridge cache, Fix 1 step 3)
    # ------------------------------------------------------------------
    def get_creator_default(self, creator_id: int) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM creator_defaults WHERE creator_id = ?",
                (int(creator_id),),
            ).fetchone()
        return dict(row) if row else None

    def upsert_creator_default(
        self,
        creator_id: int,
        root_place_id: Optional[int],
        universe_id: Optional[int],
        updated_at: str,
    ) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO creator_defaults "
                "(creator_id, root_place_id, universe_id, updated_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(creator_id) DO UPDATE SET "
                "root_place_id = excluded.root_place_id, "
                "universe_id = excluded.universe_id, "
                "updated_at = excluded.updated_at",
                (
                    int(creator_id),
                    int(root_place_id) if root_place_id is not None else None,
                    int(universe_id) if universe_id is not None else None,
                    updated_at,
                ),
            )
            self._conn.commit()

    def list_creator_defaults(self) -> dict[int, dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM creator_defaults"
            ).fetchall()
        return {int(r["creator_id"]): dict(r) for r in rows}

    # ------------------------------------------------------------------
    # settings
    # ------------------------------------------------------------------
    def get_setting(self, key: str) -> Optional[str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
        return row["value"] if row else None

    def set_setting(self, key: str, value: Any) -> None:
        text = value if isinstance(value, str) else json.dumps(value)
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, text),
            )
            self._conn.commit()

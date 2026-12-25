"""Poll cycle: search -> filter -> diff -> enrich -> store -> notify.

Cadence and politeness (spec section 5):
* The free-Limited search runs every cycle (default: every 5 minutes via
  the API background loop or ``scripts/run_poller.py``).
* Item *details* are fetched in one batch POST **only for newly seen
  items**. Thumbnails are fetched only for new items. Games metadata is
  fetched only when an item carries a ``rootPlaceId``/``universeId``.
  Polling details for the entire historical set every cycle is exactly
  how clients earn HTTP 429s, so this code never does it.

New-item detection is a set diff by asset ID against SQLite (spec 2.4) —
never a creation-timestamp comparison, because ``itemCreatedUtc`` is the
authoring time and search results lag. The "went limited" transition
(``totalQuantity`` going from null/absent to a finite number) on an
already-tracked item is detected separately and logged as an event.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx

from src.db.database import Database
from src.poller.client import RobloxAPIError, RobloxClient
from src.poller.filtering import (
    classify_brand_tier,
    extract_place_id_from_description,
    filter_items,
    is_brand_target,
)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_iso(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def stock_fraction(item: dict[str, Any]) -> Optional[float]:
    total = item.get("total_quantity")
    remaining = item.get("units_remaining")
    if total is None or remaining is None or not total:
        return None
    return max(0.0, min(1.0, remaining / total))


def derive_status(item: dict[str, Any], now: Optional[datetime] = None) -> str:
    """Derived status per spec section 3:

    ``ended`` (offSaleDeadline passed) > ``sold_out`` (0 remaining or off
    sale) > ``almost_gone`` (<=20% left or <=10 copies) > ``new``
    (first seen < 1 hour ago) > ``active``.
    """
    now = now or now_utc()
    deadline = parse_iso(item.get("off_sale_deadline"))
    if deadline is not None and deadline < now:
        return "ended"
    remaining = item.get("units_remaining")
    if item.get("is_off_sale") in (1, True) or remaining == 0:
        return "sold_out"
    if remaining is not None:
        frac = stock_fraction(item)
        if remaining <= 10 or (frac is not None and frac <= 0.20):
            return "almost_gone"
    first_seen = parse_iso(item.get("first_seen"))
    if first_seen is not None and (now - first_seen) < timedelta(hours=1):
        return "new"
    return "active"


@dataclass
class PollSummary:
    fetched: int = 0
    kept: int = 0
    rejected: int = 0
    inserted: int = 0
    updated: int = 0
    new_item_ids: list[int] = field(default_factory=list)
    brand_new_ids: list[int] = field(default_factory=list)
    events_created: int = 0
    errors: list[str] = field(default_factory=list)
    started_at: str = ""
    finished_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "fetched": self.fetched,
            "kept": self.kept,
            "rejected": self.rejected,
            "inserted": self.inserted,
            "updated": self.updated,
            "new_item_ids": self.new_item_ids,
            "brand_new_ids": self.brand_new_ids,
            "events_created": self.events_created,
            "errors": self.errors,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


def send_discord_webhook(url: Optional[str], text: str, timeout: float = 10.0) -> bool:
    """Best-effort Discord notification. Returns False (never raises) on
    any transport/HTTP failure so a bad webhook can never break polling."""
    if not url:
        return False
    try:
        response = httpx.post(
            url, json={"content": text[:1900]}, timeout=timeout
        )
        return response.status_code < 300
    except Exception:
        return False


class Monitor:
    """One poll cycle against injected DB + client (both fully fakeable in tests)."""

    def __init__(
        self,
        db: Database,
        client: Optional[RobloxClient] = None,
        pages: int = 2,
        fetch_details: bool = True,
        resolve_games: bool = True,
        webhook_url: Optional[str] = None,
        notify: bool = True,
        details_resolve_max: int = 6,
        creator_bridge_max: int = 3,
        creator_bridge_refresh_minutes: int = 30,
    ) -> None:
        self.db = db
        self.client = client or RobloxClient()
        self.pages = pages
        self.fetch_details = fetch_details
        self.resolve_games = resolve_games
        self.webhook_url = webhook_url
        self.notify = notify
        # Fix 1 resolver budgets. The single-item details GET bucket was
        # measured live at 7/min, creator-scoped search shares the 10/min
        # search bucket with the main poll — caps keep a cycle polite and
        # let the remaining items fall through to bridge/description.
        self.details_resolve_max = details_resolve_max
        self.creator_bridge_max = creator_bridge_max
        self.creator_bridge_refresh_minutes = creator_bridge_refresh_minutes

    # ------------------------------------------------------------------
    def poll_once(self) -> PollSummary:
        started = now_utc()
        summary = PollSummary(started_at=to_iso(started))
        notify_messages: list[str] = []
        try:
            raw_items = self.client.search_pages(max_pages=self.pages, limit=120)
        except RobloxAPIError as exc:
            summary.errors.append(f"search failed: {exc}")
            summary.finished_at = to_iso(now_utc())
            self._save_run_status(summary)
            return summary
        summary.fetched = len(raw_items)

        watch_ids, watch_names = self.db.watchlist_sets()
        kept, rejected = filter_items(raw_items, watch_ids, watch_names)
        summary.kept = len(kept)
        summary.rejected = len(rejected)

        known_ids = self.db.get_all_ids()
        new_items: list[dict[str, Any]] = [it for it in kept if it["id"] not in known_ids]

        # --- enrichment for NEW items only: details batch + thumbnails ---
        if new_items and self.fetch_details:
            self._enrich_new_items(new_items, summary)

        # --- Fix 1 step 3: creator->place bridge (cached, <=30min/creator) ---
        creator_defaults = self._refresh_creator_defaults(kept, summary, started)

        # --- games-metadata bridge (licensed flags), cached per cycle ---
        universe_cache: dict[int, dict[str, Any]] = {}
        place_cache: dict[int, int] = {}

        for item in kept:
            self._enrich_games_metadata(item, universe_cache, place_cache, summary)
            # re-evaluate brand now that licensed flags may be known
            item["brand"] = (
                1
                if is_brand_target(item, watch_ids, watch_names)
                else int(item.get("brand") or 0)
            )
            # tier recomputed with the (possibly just-grown) watchlist sets
            item["brand_tier"] = classify_brand_tier(item, watch_ids, watch_names)
            previous = self.db.get_item(int(item["id"]))
            self._finalize_resolution(item, previous, creator_defaults)
            item_for_status = dict(item)
            item_for_status["first_seen"] = (
                previous.get("first_seen") if previous else to_iso(started)
            )
            item["status"] = derive_status(item_for_status, now=started)
            inserted, previous = self.db.upsert_item(item, to_iso(started))
            if inserted:
                summary.inserted += 1
                summary.new_item_ids.append(int(item["id"]))
                if item["brand"]:
                    summary.brand_new_ids.append(int(item["id"]))
            else:
                summary.updated += 1

            self._record_transitions(item, previous, inserted, summary, notify_messages)

            # watchlist bookkeeping: backfill seed IDs by name match and
            # remember verified creators (reason='verified') for tab 2.
            creator_id = item.get("creator_id")
            creator_name = (item.get("creator_name") or "").strip()
            if creator_name and creator_id is not None:
                if self.db.backfill_creator_id(creator_name, int(creator_id)):
                    watch_ids, watch_names = self.db.watchlist_sets()
            if item.get("creator_verified") and creator_id is not None and creator_name:
                self.db.add_creator(int(creator_id), creator_name, reason="verified")
                watch_ids, watch_names = self.db.watchlist_sets()

        if self.notify and self.webhook_url and notify_messages:
            text = "\n".join(notify_messages[:10])
            if not send_discord_webhook(self.webhook_url, text):
                summary.errors.append("discord webhook delivery failed")

        summary.finished_at = to_iso(now_utc())
        self._save_run_status(summary)
        return summary

    # ------------------------------------------------------------------
    def _save_run_status(self, summary: PollSummary) -> None:
        self.db.set_setting("last_poll_at", summary.finished_at or to_iso(now_utc()))
        self.db.set_setting("last_poll_summary", json.dumps(summary.to_dict()))

    def _enrich_new_items(
        self, new_items: list[dict[str, Any]], summary: PollSummary
    ) -> None:
        by_id = {int(it["id"]): it for it in new_items}
        ids = list(by_id.keys())
        try:
            details = self.client.fetch_item_details(ids)
        except Exception as exc:  # best-effort enrichment, search data suffices
            summary.errors.append(f"details batch failed (continuing): {exc}")
            details = []
        for detail in details or []:
            if not isinstance(detail, dict):
                continue
            key = detail.get("id") or detail.get("assetId") or detail.get("itemId")
            if key is None or int(key) not in by_id:
                continue
            target = by_id[int(key)]
            if detail.get("collectibleItemId"):
                target["collectible_item_id"] = detail["collectibleItemId"]
            # Only adopt detail stock figures when search had none, so a
            # partial detail payload can never wipe known stock numbers.
            if target.get("total_quantity") is None and detail.get("totalQuantity") is not None:
                target["total_quantity"] = detail["totalQuantity"]
            if (
                target.get("units_remaining") is None
                and detail.get("unitsAvailableForConsumption") is not None
            ):
                target["units_remaining"] = detail["unitsAvailableForConsumption"]
        try:
            thumbs = self.client.fetch_thumbnails(ids)
        except Exception as exc:
            summary.errors.append(f"thumbnails failed (continuing): {exc}")
            thumbs = {}
        for item_id, url in (thumbs or {}).items():
            if int(item_id) in by_id:
                by_id[int(item_id)]["thumbnail_url"] = url

        # Fix 1 step 2: single-item GET details fallback for new items
        # still missing a place (capped per cycle — 7/min bucket live).
        fetch_single = getattr(self.client, "fetch_item_place_details", None)
        if fetch_single is not None and self.details_resolve_max > 0:
            candidates = [
                it for it in new_items if it.get("root_place_id") is None
            ]
            candidates.sort(key=lambda it: 0 if it.get("brand") else 1)
            for item in candidates[: self.details_resolve_max]:
                try:
                    payload = fetch_single(int(item["id"]))
                except Exception as exc:
                    summary.errors.append(
                        f"details GET resolver failed for {item['id']} "
                        f"(continuing): {exc}"
                    )
                    continue
                place, universe = self._extract_place_universe(payload)
                if place is not None:
                    item["root_place_id"] = place
                    item["resolved_via"] = "details"
                if universe is not None and item.get("universe_id") is None:
                    item["universe_id"] = universe

    @staticmethod
    def _extract_place_universe(
        payload: Any,
    ) -> tuple[Optional[int], Optional[int]]:
        """Tolerant place/universe extraction from any catalog payload shape."""
        if not isinstance(payload, dict):
            return None, None

        def _int(value: Any) -> Optional[int]:
            try:
                return int(value) if value is not None else None
            except (TypeError, ValueError):
                return None

        place = _int(payload.get("rootPlaceId")) or _int(payload.get("placeId"))
        universe = _int(payload.get("universeId"))
        if universe is None and isinstance(payload.get("universe"), dict):
            universe = _int(payload["universe"].get("id"))
        if place is None and isinstance(payload.get("place"), dict):
            place = _int(payload["place"].get("id"))
        return place, universe

    def _refresh_creator_defaults(
        self,
        kept: list[dict[str, Any]],
        summary: PollSummary,
        started: datetime,
    ) -> dict[int, dict[str, Any]]:
        """Fix 1 step 3: refresh creator->place defaults via creator-scoped
        search. At most ``creator_bridge_max`` creators per cycle, each at
        most once per ``creator_bridge_refresh_minutes``; creators with
        items missing a place in this cycle go first. Negative results
        (no place found) are cached too, so we never hammer the search
        bucket for the same creator every 5 minutes."""
        defaults = self.db.list_creator_defaults()
        search_by_creator = getattr(self.client, "search_by_creator", None)
        if search_by_creator is None or self.creator_bridge_max <= 0:
            return defaults
        numeric = [
            w for w in self.db.list_watchlist() if w.get("creator_id") is not None
        ]
        if not numeric:
            return defaults
        missing_creator_ids = {
            int(it["creator_id"])
            for it in kept
            if it.get("creator_id") is not None and it.get("root_place_id") is None
        }
        epoch = datetime.min.replace(tzinfo=timezone.utc)

        def priority(w: dict[str, Any]):
            cid = int(w["creator_id"])
            row = defaults.get(cid)
            updated = parse_iso(row["updated_at"]) if row else None
            return (0 if cid in missing_creator_ids else 1, updated or epoch)

        refreshed = 0
        for w in sorted(numeric, key=priority):
            if refreshed >= self.creator_bridge_max:
                break
            cid = int(w["creator_id"])
            row = defaults.get(cid)
            updated = parse_iso(row["updated_at"]) if row else None
            if (
                updated is not None
                and (started - updated)
                < timedelta(minutes=self.creator_bridge_refresh_minutes)
            ):
                continue
            try:
                raw_items = search_by_creator(cid)
            except Exception as exc:
                summary.errors.append(
                    f"creator bridge failed for creator {cid} (continuing): {exc}"
                )
                continue
            place: Optional[int] = None
            universe: Optional[int] = None
            for raw in raw_items or []:
                p, u = self._extract_place_universe(raw)
                if place is None and p is not None:
                    place = p
                if universe is None and u is not None:
                    universe = u
            self.db.upsert_creator_default(cid, place, universe, to_iso(started))
            fresh = self.db.get_creator_default(cid)
            if fresh is not None:
                defaults[cid] = fresh
            refreshed += 1
        return defaults

    def _finalize_resolution(
        self,
        item: dict[str, Any],
        previous: Optional[dict[str, Any]],
        creator_defaults: dict[int, dict[str, Any]],
    ) -> None:
        """Fix 1 steps 1/3/4 + carry-over, applied just before upsert.

        Order: payload already resolved (search/details) -> carry previous
        DB resolution -> creator default (games_bridge) -> description
        regex -> unresolved."""
        if item.get("root_place_id") is None and previous is not None:
            if previous.get("root_place_id") is not None:
                item["root_place_id"] = previous["root_place_id"]
                item["resolved_via"] = previous.get("resolved_via") or "search"
                if item.get("universe_id") is None and previous.get("universe_id"):
                    item["universe_id"] = previous["universe_id"]
        if item.get("root_place_id") is None:
            default = creator_defaults.get(int(item.get("creator_id") or 0))
            if default is not None and default.get("root_place_id") is not None:
                item["root_place_id"] = default["root_place_id"]
                item["resolved_via"] = "games_bridge"
            if (
                default is not None
                and item.get("universe_id") is None
                and default.get("universe_id") is not None
            ):
                item["universe_id"] = default["universe_id"]
        if item.get("root_place_id") is None:
            place = extract_place_id_from_description(item.get("description"))
            if place is not None:
                item["root_place_id"] = place
                item["resolved_via"] = "description"
        if item.get("root_place_id") is not None:
            if not item.get("resolved_via"):
                item["resolved_via"] = "search"
        else:
            item["resolved_via"] = "unresolved"

    def _enrich_games_metadata(
        self,
        item: dict[str, Any],
        universe_cache: dict[int, dict[str, Any]],
        place_cache: dict[int, int],
        summary: PollSummary,
    ) -> None:
        if not self.resolve_games:
            return
        universe_id = item.get("universe_id")
        if universe_id is None and item.get("root_place_id") is not None:
            place_id = int(item["root_place_id"])
            if place_id not in place_cache:
                try:
                    place_cache.update(self.client.resolve_place_universes([place_id]))
                except Exception as exc:
                    summary.errors.append(f"place->universe failed (continuing): {exc}")
            universe_id = place_cache.get(place_id)
            if universe_id is not None:
                item["universe_id"] = int(universe_id)
        if universe_id is None:
            return
        universe_id = int(universe_id)
        if universe_id not in universe_cache:
            try:
                universe_cache.update(
                    self.client.fetch_universe_metadata([universe_id])
                )
            except Exception as exc:
                summary.errors.append(f"games metadata failed (continuing): {exc}")
                return
        meta = universe_cache.get(universe_id)
        if not meta:
            return
        item["is_officially_licensed"] = 1 if meta.get("isOfficiallyLicensed") else 0
        item["is_community_licensed"] = 1 if meta.get("isCommunityLicensed") else 0
        if not item.get("universe_name") and meta.get("name"):
            item["universe_name"] = meta["name"]

    def _record_transitions(
        self,
        item: dict[str, Any],
        previous: Optional[dict[str, Any]],
        inserted: bool,
        summary: PollSummary,
        notify_messages: list[str],
    ) -> None:
        now_iso = to_iso(now_utc())
        payload_base = {
            "name": item.get("name"),
            "creator_name": item.get("creator_name"),
            "units_remaining": item.get("units_remaining"),
            "total_quantity": item.get("total_quantity"),
            "sale_location_type": item.get("sale_location_type"),
            "brand": bool(item.get("brand")),
        }
        if inserted:
            self.db.log_event(int(item["id"]), "new_item", payload_base, now_iso)
            summary.events_created += 1
            if item.get("brand"):
                notify_messages.append(
                    f"🆕 Brand drop: {item.get('name')} by {item.get('creator_name')} — "
                    f"{item.get('units_remaining')}/{item.get('total_quantity')} left. "
                    f"https://www.roblox.com/catalog/{item['id']}"
                )
            if item.get("status") == "almost_gone":
                self.db.log_event(int(item["id"]), "stock_low", payload_base, now_iso)
                summary.events_created += 1
            return

        assert previous is not None
        # went-limited transition: finite pool appears where there was none
        if previous.get("total_quantity") is None and item.get("total_quantity") is not None:
            self.db.log_event(int(item["id"]), "went_limited", payload_base, now_iso)
            summary.events_created += 1
        prev_status = previous.get("status")
        new_status = item.get("status")
        if new_status == "almost_gone" and prev_status != "almost_gone":
            self.db.log_event(int(item["id"]), "stock_low", payload_base, now_iso)
            summary.events_created += 1
            notify_messages.append(
                f"⚠️ Almost gone: {item.get('name')} — {item.get('units_remaining')} left. "
                f"https://www.roblox.com/catalog/{item['id']}"
            )
        if new_status in ("sold_out", "ended") and prev_status not in ("sold_out", "ended"):
            self.db.log_event(int(item["id"]), "sold_out", payload_base, now_iso)
            summary.events_created += 1

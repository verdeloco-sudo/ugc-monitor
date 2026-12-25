"""Pure filtering logic for free Limited UGC items.

This module deliberately contains no I/O: every function takes plain dicts
(from the Roblox catalog API) and returns plain values, which makes the
whole filter matrix unit-testable offline (see tests/).

Live-API note (verified 2026-12-25 against catalog.roblox.com): the v2
search endpoint returns ``saleLocationType`` as a *string* enum name
(e.g. ``"ExperiencesDevApiOnly"``), not as the integer from the spec
table. ``normalize_sale_location`` accepts both forms and always returns
the canonical integer used everywhere else in the app.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Optional

# ---------------------------------------------------------------------------
# saleLocationType enum (spec section 2.1)
# ---------------------------------------------------------------------------
SALE_LOCATION_NAMES: dict[int, str] = {
    0: "NotApplicable",
    1: "ShopOnly",
    2: "MyExperiencesOnly",
    3: "ShopAndMyExperiences",
    4: "ExperiencesById",
    5: "ShopAndAllExperiences",
    6: "ExperiencesDevApiOnly",
    7: "ShopAndExperiencesById",
}
SALE_LOCATION_BY_NAME: dict[str, int] = {v: k for k, v in SALE_LOCATION_NAMES.items()}

IN_GAME_VALUES = {2, 4, 6}        # in-game only -> always include
DUAL_VALUES = {3, 5, 7}           # shop + experiences -> include only if free
CATALOG_VALUES = {1}              # shop only -> always exclude


def normalize_sale_location(value: Any) -> int:
    """Accept an int, a string enum name, or None; return the canonical int.

    Unknown values map to 0 (NotApplicable, i.e. excluded) rather than
    guessing an include decision.
    """
    if value is None:
        return 0
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value if value in SALE_LOCATION_NAMES else 0
    if isinstance(value, float) and value.is_integer():
        return int(value) if int(value) in SALE_LOCATION_NAMES else 0
    if isinstance(value, str):
        text = value.strip()
        if text in SALE_LOCATION_BY_NAME:
            return SALE_LOCATION_BY_NAME[text]
        # tolerate numeric strings and case differences from other endpoints
        try:
            as_int = int(text)
        except ValueError:
            lowered = {k.lower(): v for k, v in SALE_LOCATION_BY_NAME.items()}
            return lowered.get(text.lower(), 0)
        return as_int if as_int in SALE_LOCATION_NAMES else 0
    return 0


def sale_location_kind(value: Any) -> str:
    """Classify as 'in_game' | 'dual' | 'catalog' | 'na'."""
    code = normalize_sale_location(value)
    if code in IN_GAME_VALUES:
        return "in_game"
    if code in DUAL_VALUES:
        return "dual"
    if code in CATALOG_VALUES:
        return "catalog"
    return "na"


def is_in_game_sale(value: Any, price: Optional[int]) -> bool:
    """The spec 2.1 decision rule.

    2/4/6 (in-game only) -> include. 3/5/7 (dual) -> include only when the
    item is actually free (``price == 0``). 1 (catalog) and 0 -> exclude.
    Filtering on "not equal to 1" would wrongly include purchasable
    dual-location items, which is exactly what this avoids.
    """
    kind = sale_location_kind(value)
    if kind == "in_game":
        return True
    if kind == "dual":
        return price == 0
    return False


# ---------------------------------------------------------------------------
# Exclusion regexes (spec section 2.2) — hard-coded name patterns
# ---------------------------------------------------------------------------
EXCLUSION_PATTERNS: list[tuple[str, str]] = [
    (r"\bAFK\b", "AFK"),
    (r"\bIdle\b", "Idle"),
    (r"\bObby\b", "Obby"),
    (r"\bSpin\b", "Spin"),
    (r"\bTower\b", "Tower"),
    (r"\bClicker\b", "Clicker"),
    (r"\bSimulator\b", "Simulator"),
    (r"\bTycoon\b", "Tycoon"),
    (r"Giftsplosion", "Giftsplosion"),
    (r"Plus Days", "Plus Days"),
    (r"RIVALS", "RIVALS"),
    (r"Esports Nations Cup", "Esports Nations Cup"),
]
_EXCLUSION_RES = [
    (re.compile(pattern, re.IGNORECASE), label) for pattern, label in EXCLUSION_PATTERNS
]


def find_excluded_term(*texts: Optional[str]) -> Optional[str]:
    """Return the first exclusion label matching any text, else None."""
    for text in texts:
        if not text:
            continue
        for regex, label in _EXCLUSION_RES:
            if regex.search(text):
                return label
    return None


def is_excluded(item: dict[str, Any]) -> bool:
    """True when the item or its experience name hits an exclusion pattern."""
    return (
        find_excluded_term(item.get("name"), item.get("universe_name")) is not None
    )


# ---------------------------------------------------------------------------
# Normalization of raw catalog payloads
# ---------------------------------------------------------------------------
def _as_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None if value is None else int(value)
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_bool_int(value: Any) -> int:
    return 1 if value else 0


def normalize_item(raw: dict[str, Any]) -> dict[str, Any]:
    """Map one raw catalog search/detail dict to the canonical DB shape.

    Handles the field reality of the live v2 search payload: string
    ``saleLocationType``, absent ``rootPlaceId``/``universeName`` keys,
    and ``isOffSale: null``.
    """
    price = _as_int(raw.get("price"))
    return {
        "id": _as_int(raw.get("id")),
        "name": raw.get("name") or "",
        "description": raw.get("description") or "",
        "price": price,
        "sale_location_type": normalize_sale_location(raw.get("saleLocationType")),
        "total_quantity": _as_int(raw.get("totalQuantity")),
        "units_remaining": _as_int(raw.get("unitsAvailableForConsumption")),
        "root_place_id": _as_int(raw.get("rootPlaceId")),
        "universe_name": raw.get("universeName") or None,
        "creator_name": raw.get("creatorName") or "",
        "creator_id": _as_int(raw.get("creatorTargetId")),
        "creator_verified": _as_bool_int(raw.get("creatorHasVerifiedBadge")),
        "is_officially_licensed": _as_bool_int(raw.get("isOfficiallyLicensed")),
        "is_community_licensed": _as_bool_int(raw.get("isCommunityLicensed")),
        "favorite_count": _as_int(raw.get("favoriteCount")),
        "is_off_sale": _as_bool_int(raw.get("isOffSale")),
        "item_created_utc": raw.get("itemCreatedUtc"),
        "collectible_item_id": raw.get("collectibleItemId"),
        "off_sale_deadline": raw.get("offSaleDeadline"),
        "universe_id": _as_int(raw.get("universeId")),
        # Fix 1 step 1: if the search payload ever carries rootPlaceId,
        # that is the free resolution path and wins over all fallbacks.
        "resolved_via": (
            "search" if _as_int(raw.get("rootPlaceId")) is not None else None
        ),
    }


# ---------------------------------------------------------------------------
# Description game-link extraction (Fix 1 step 4)
# ---------------------------------------------------------------------------
GAME_LINK_RE = re.compile(r"roblox\.com/games/(\d+)", re.IGNORECASE)


def extract_place_id_from_description(description: Optional[str]) -> Optional[int]:
    """First ``roblox.com/games/<id>`` link in a creator-written description."""
    if not description:
        return None
    match = GAME_LINK_RE.search(description)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Brand / watchlist filter (spec section 2.3) — two fields, no NLP
# ---------------------------------------------------------------------------
def is_brand_target(
    item: dict[str, Any],
    watchlist_ids: Iterable[int] = (),
    watchlist_names_lower: Iterable[str] = (),
) -> bool:
    """An item is a brand/official target if ANY signal fires:

    verified creator badge, officially licensed experience,
    community licensed experience, or a watchlist creator match
    (by stable creator ID or by name).
    """
    if item.get("creator_verified") or item.get("creatorHasVerifiedBadge"):
        return True
    if item.get("is_officially_licensed") or item.get("isOfficiallyLicensed"):
        return True
    if item.get("is_community_licensed") or item.get("isCommunityLicensed"):
        return True
    creator_id = item.get("creator_id", item.get("creatorTargetId"))
    if creator_id is not None and int(creator_id) in set(watchlist_ids):
        return True
    creator_name = (item.get("creator_name") or item.get("creatorName") or "")
    if creator_name.strip().lower() in set(watchlist_names_lower):
        return True
    return False


# ---------------------------------------------------------------------------
# Three-tier brand classification (Fix 2)
# ---------------------------------------------------------------------------
# brand_confirmed  — verified badge / licensed / watchlist (unchanged signals)
# brand_unverified — passes matrix+exclusions, no confirmed signal, but the
#                    creator or item name looks brand-y (new sponsor without
#                    a verified badge). Surfaced in its own tab, never dropped.
# generic          — passes matrix+exclusions but reads as a hobby item:
#                    no signals, no brand-y tokens. Stored, hidden from
#                    default tabs, visible under All -> Generic.
BRAND_NAME_PATTERN_TEXT = r"(?i)(official|™|®|LLC|Inc\.|Studio|TEENS|×|x\s)"
BRAND_NAME_PATTERNS = [re.compile(BRAND_NAME_PATTERN_TEXT)]


def _brand_y(text) -> bool:
    return any(pat.search(text or "") for pat in BRAND_NAME_PATTERNS)


def is_brand_y_name(item) -> bool:
    """Creator-name or item-name brand-y token heuristic (extendable list)."""
    if _brand_y(item.get("creator_name") or item.get("creatorName")):
        return True
    return _brand_y(item.get("name"))


def classify_brand_tier(item, watchlist_ids=(), watchlist_names_lower=()) -> str:
    if is_brand_target(item, watchlist_ids, watchlist_names_lower):
        return "brand_confirmed"
    if is_brand_y_name(item):
        return "brand_unverified"
    return "generic"


# ---------------------------------------------------------------------------
# Full pass/fail pipeline
# ---------------------------------------------------------------------------
def evaluate_item(
    item: dict[str, Any],
    watchlist_ids: Iterable[int] = (),
    watchlist_names_lower: Iterable[str] = (),
) -> tuple[bool, list[str], bool]:
    """Return ``(keep, rejection_reasons, is_brand)`` for a normalized item."""
    reasons: list[str] = []
    kind = sale_location_kind(item.get("sale_location_type"))
    if kind == "catalog":
        reasons.append("catalog_only_shoponly")
    elif kind == "na":
        reasons.append("sale_location_not_applicable")
    elif kind == "dual" and item.get("price") != 0:
        reasons.append("dual_location_not_free")

    excluded = find_excluded_term(item.get("name"), item.get("universe_name"))
    if excluded:
        reasons.append(f"excluded_pattern:{excluded}")

    brand = is_brand_target(item, watchlist_ids, watchlist_names_lower)
    return (not reasons, reasons, brand)


def filter_items(
    raw_items: Iterable[dict[str, Any]],
    watchlist_ids: Iterable[int] = (),
    watchlist_names_lower: Iterable[str] = (),
) -> tuple[list[dict[str, Any]], list[tuple[dict[str, Any], list[str]]]]:
    """Normalize + filter a batch of raw catalog items.

    Returns ``(kept_normalized_items, rejected)`` where each rejected entry
    is ``(normalized_item, reasons)``. Kept items get a ``brand`` key (0/1).
    """
    ids = set(watchlist_ids)
    names = set(watchlist_names_lower)
    kept: list[dict[str, Any]] = []
    rejected: list[tuple[dict[str, Any], list[str]]] = []
    for raw in raw_items:
        item = normalize_item(raw)
        if item["id"] is None:
            continue
        keep, reasons, brand = evaluate_item(item, ids, names)
        item["brand"] = 1 if brand else 0
        item["brand_tier"] = classify_brand_tier(item, ids, names)
        if keep:
            kept.append(item)
        else:
            rejected.append((item, reasons))
    return kept, rejected


def claim_method(description: Optional[str], limit: int = 220) -> str:
    """Extract claim instructions: first non-empty description lines."""
    if not description:
        return ""
    lines = [ln.strip() for ln in description.splitlines() if ln.strip()]
    text = " ".join(lines[:2]).strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text

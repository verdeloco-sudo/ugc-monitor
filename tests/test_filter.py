"""Sale-location matrix (spec 2.1) and exclusion regexes (spec 2.2)."""

import pytest

from src.poller.filtering import (
    evaluate_item,
    find_excluded_term,
    is_in_game_sale,
    normalize_item,
    normalize_sale_location,
)

# int code -> expected keep decision at price 0 / price 99
MATRIX = {
    0: (False, False),  # NotApplicable
    1: (False, False),  # ShopOnly -> catalog only
    2: (True, True),    # MyExperiencesOnly
    3: (True, False),   # ShopAndMyExperiences (dual)
    4: (True, True),    # ExperiencesById
    5: (True, False),   # ShopAndAllExperiences (dual)
    6: (True, True),    # ExperiencesDevApiOnly
    7: (True, False),   # ShopAndExperiencesById (dual)
}
NAMES = {
    0: "NotApplicable",
    1: "ShopOnly",
    2: "MyExperiencesOnly",
    3: "ShopAndMyExperiences",
    4: "ExperiencesById",
    5: "ShopAndAllExperiences",
    6: "ExperiencesDevApiOnly",
    7: "ShopAndExperiencesById",
}


@pytest.mark.parametrize("code,expected", MATRIX.items())
def test_sale_location_matrix_int(code, expected):
    free, paid = expected
    assert is_in_game_sale(code, 0) is free
    assert is_in_game_sale(code, 99) is paid


@pytest.mark.parametrize("code,name", NAMES.items())
def test_sale_location_matrix_string_names(code, name):
    # The live v2 search API returns string enum names, not ints.
    assert normalize_sale_location(name) == code
    free, paid = MATRIX[code]
    assert is_in_game_sale(name, 0) is free
    assert is_in_game_sale(name, 99) is paid


def test_normalize_unknown_sale_location_is_excluded():
    assert normalize_sale_location("SomethingNew") == 0
    assert normalize_sale_location(None) == 0
    assert normalize_sale_location(42) == 0
    assert is_in_game_sale(None, 0) is False


def test_dual_location_with_unknown_price_is_excluded():
    assert is_in_game_sale(3, None) is False


def _raw(**overrides):
    raw = {
        "id": 111,
        "name": "Golden Crown",
        "description": "Join the event map and touch the statue.",
        "price": 0,
        "saleLocationType": "ExperiencesById",
        "totalQuantity": 1000,
        "unitsAvailableForConsumption": 900,
        "creatorName": "Some Studio",
        "creatorTargetId": 555,
        "creatorHasVerifiedBadge": False,
        "favoriteCount": 12,
        "itemCreatedUtc": "2026-12-25T00:00:00Z",
    }
    raw.update(overrides)
    return raw


def test_normalize_item_maps_live_string_enum_and_null_offsale():
    item = normalize_item(_raw(isOffSale=None))
    assert item["sale_location_type"] == 4
    assert item["is_off_sale"] == 0
    assert item["creator_id"] == 555
    assert item["total_quantity"] == 1000


@pytest.mark.parametrize(
    "name",
    [
        "AFK rewards cave",
        "Idle for gifts",
        "Mega Obby 500 stages",
        "Spin the wheel",
        "Tower of stuff",
        "a Clicker game item",
        "Bee Simulator hat",
        "Space Tycoon crown",
        "Giftsplosion 2026 drop",
        "Roblox Plus Days gift",
        "RIVALS champion cap",
        "Esports Nations Cup scarf",
        "afk lower case",
        "IDLE UPPER CASE",
    ],
)
def test_exclusion_patterns_match(name):
    assert find_excluded_term(name) is not None


@pytest.mark.parametrize(
    "name",
    ["Spinning top hat", "Towering inferno cape", "Idlewood badge", "Golden Crown"],
)
def test_word_boundary_patterns_do_not_false_positive(name):
    # \bSpin\b must not fire inside "Spinning"; \bTower\b not inside "Towering";
    # \bIdle\b must not fire inside "Idlewood".
    assert find_excluded_term(name) is None


def test_exclusion_applies_to_experience_name_too():
    item = normalize_item(_raw(name="Shiny Cape", universeName="AFK Arena"))
    # normalize_item keeps universe_name only when present in payload key
    keep, reasons, _ = evaluate_item({**item, "universe_name": "AFK Arena"})
    assert keep is False
    assert any(r.startswith("excluded_pattern:") for r in reasons)


def test_shoponly_is_rejected_with_reason():
    item = normalize_item(_raw(saleLocationType="ShopOnly"))
    keep, reasons, _ = evaluate_item(item)
    assert keep is False
    assert "catalog_only_shoponly" in reasons


def test_paid_dual_location_is_rejected_with_reason():
    item = normalize_item(_raw(saleLocationType="ShopAndMyExperiences", price=250))
    keep, reasons, _ = evaluate_item(item)
    assert keep is False
    assert "dual_location_not_free" in reasons

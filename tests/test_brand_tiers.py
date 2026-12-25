"""Fix 2: three-tier brand classification (confirmed / unverified / generic)."""

from src.poller.filtering import classify_brand_tier, filter_items, normalize_item


def _raw(**overrides):
    raw = {
        "id": 7101,
        "name": "Some Item",
        "description": "Claim in game.",
        "price": 0,
        "saleLocationType": "ExperiencesById",
        "totalQuantity": 100,
        "unitsAvailableForConsumption": 100,
        "creatorName": "Plain Creator",
        "creatorTargetId": 88,
        "creatorHasVerifiedBadge": False,
        "favoriteCount": 5,
        "itemCreatedUtc": "2026-12-25T00:00:00Z",
    }
    raw.update(overrides)
    return raw


def test_verified_badge_is_brand_confirmed():
    item = normalize_item(_raw(creatorHasVerifiedBadge=True))
    assert classify_brand_tier(item) == "brand_confirmed"


def test_licensed_flag_is_brand_confirmed():
    item = normalize_item(_raw())
    item["is_officially_licensed"] = 1
    assert classify_brand_tier(item) == "brand_confirmed"


def test_watchlist_match_is_brand_confirmed():
    item = normalize_item(_raw(creatorTargetId=1234))
    assert classify_brand_tier(item, watchlist_ids={1234}) == "brand_confirmed"
    item2 = normalize_item(_raw(creatorName="Known Brand"))
    assert (
        classify_brand_tier(item2, watchlist_names_lower={"known brand"})
        == "brand_confirmed"
    )


def test_brand_y_creator_name_is_unverified():
    item = normalize_item(_raw(creatorName="Sour Patch Studio"))  # 'Studio' token
    assert classify_brand_tier(item) == "brand_unverified"


def test_brand_y_item_name_is_unverified():
    item = normalize_item(_raw(name="Vodafone Official Cap", creatorName="Cap Maker 99"))
    assert classify_brand_tier(item) == "brand_unverified"


def test_hobby_creator_low_favorites_is_generic():
    item = normalize_item(
        _raw(creatorName="coolcatfan99", name="My Cool Hat", favoriteCount=3)
    )
    assert classify_brand_tier(item) == "generic"


def test_filter_items_stamps_tier_and_keeps_everything_passing_matrix():
    kept, rejected = filter_items(
        [
            _raw(id=1, creatorHasVerifiedBadge=True),
            _raw(id=2, creatorName="Acme LLC", name="Acme Cap"),
            _raw(id=3, creatorName="hobbyist", name="Hat", favoriteCount=0),
            _raw(id=4, saleLocationType="ShopOnly"),  # rejected by matrix
        ]
    )
    assert rejected and rejected[0][0]["id"] == 4
    tiers = {it["id"]: it["brand_tier"] for it in kept}
    assert tiers == {1: "brand_confirmed", 2: "brand_unverified", 3: "generic"}
    brands = {it["id"]: it["brand"] for it in kept}
    assert brands == {1: 1, 2: 0, 3: 0}  # brand flag == confirmed only

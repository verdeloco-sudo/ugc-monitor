"""Brand filter (spec 2.3): verified badge / licensed flags / watchlist."""

from src.poller.filtering import is_brand_target, normalize_item


def _item(**overrides):
    item = normalize_item(
        {
            "id": 222,
            "name": "Brand Scarf",
            "price": 0,
            "saleLocationType": "ExperiencesById",
            "creatorName": "Acme Corp",
            "creatorTargetId": 42,
            "creatorHasVerifiedBadge": False,
        }
    )
    item.update(overrides)
    return item


def test_verified_badge_is_brand():
    assert is_brand_target(_item(creator_verified=1)) is True


def test_officially_licensed_is_brand():
    assert is_brand_target(_item(is_officially_licensed=1)) is True


def test_community_licensed_is_brand():
    assert is_brand_target(_item(is_community_licensed=1)) is True


def test_watchlist_by_creator_id_is_brand():
    assert is_brand_target(_item(), watchlist_ids={42}) is True
    assert is_brand_target(_item(), watchlist_ids={999}) is False


def test_watchlist_by_name_is_brand_case_insensitive():
    assert is_brand_target(_item(), watchlist_names_lower={"acme corp"}) is True
    seeded = _item(creator_name="Красный Октябрь | Фабрика", creator_id=None)
    assert (
        is_brand_target(seeded, watchlist_names_lower={"красный октябрь | фабрика"})
        is True
    )


def test_plain_creator_without_signals_is_not_brand():
    assert is_brand_target(_item()) is False

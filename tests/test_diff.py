"""New-item diff, went-limited transition and status derivation (spec 2.4, 3).

Runs fully offline against a fake Roblox client with queued search pages.
"""

from datetime import timedelta

import pytest

from src.db.database import Database
from src.poller.client import RobloxClient
from src.poller.monitor import Monitor, derive_status, now_utc, to_iso


def make_raw(item_id: int, **overrides):
    raw = {
        "id": item_id,
        "name": f"Item {item_id}",
        "description": "Play the event and claim at the statue.",
        "price": 0,
        # live API returns the string enum; the fake mirrors production
        "saleLocationType": "ExperiencesDevApiOnly",
        "totalQuantity": 1000,
        "unitsAvailableForConsumption": 800,
        "creatorName": "Event Studio",
        "creatorTargetId": 7001,
        "creatorHasVerifiedBadge": False,
        "favoriteCount": 3,
        "itemCreatedUtc": "2026-12-25T00:00:00Z",
    }
    raw.update(overrides)
    return raw


class FakeClient:
    """Queues one search page per poll; details/thumbs/games are inert."""

    def __init__(self, pages):
        self._pages = [list(p) for p in pages]
        self.detail_calls = []

    def search_pages(self, max_pages=2, limit=120):
        if not self._pages:
            return []
        return self._pages.pop(0)

    def fetch_item_details(self, ids):
        self.detail_calls.append(list(ids))
        return []

    def fetch_thumbnails(self, ids):
        return {i: f"https://tr.rbxcdn.test/{i}.png" for i in ids}

    def fetch_universe_metadata(self, ids):
        return {}

    def resolve_place_universes(self, ids):
        return {}

    def fetch_item_place_details(self, item_id):
        return {}

    def search_by_creator(self, creator_id, creator_type=2, limit=120):
        return []


@pytest.fixture()
def db(tmp_path):
    database = Database(tmp_path / "test.db")
    database.ensure_seed_watchlist()
    yield database
    database.close()


def test_two_polls_detect_new_item_without_duplicates(db):
    fake = FakeClient(
        [
            [make_raw(1), make_raw(2)],
            [make_raw(2), make_raw(3)],  # 2 seen before, 3 is new
        ]
    )
    monitor = Monitor(db=db, client=fake, fetch_details=True, resolve_games=False)

    first = monitor.poll_once()
    assert (first.inserted, first.updated) == (2, 0)
    assert set(first.new_item_ids) == {1, 2}

    second = monitor.poll_once()
    assert set(second.new_item_ids) == {3}
    assert (second.inserted, second.updated) == (1, 1)
    assert db.get_all_ids() == {1, 2, 3}

    events = db.list_events(limit=50)
    new_item_events = [e for e in events if e["event_type"] == "new_item"]
    assert {e["item_id"] for e in new_item_events} == {1, 2, 3}
    # details were requested only for brand-new ids, never for the whole set
    assert fake.detail_calls == [[1, 2], [3]]


def test_excluded_and_shoponly_items_never_reach_db(db):
    fake = FakeClient(
        [
            [
                make_raw(10, name="AFK Spin Tower Simulator"),
                make_raw(11, saleLocationType="ShopOnly"),
                make_raw(12, name="Giftsplosion 2026"),
                make_raw(13),
            ]
        ]
    )
    monitor = Monitor(db=db, client=fake, resolve_games=False)
    summary = monitor.poll_once()
    assert summary.rejected == 3
    assert db.get_all_ids() == {13}


def test_went_limited_transition_is_logged_once(db):
    fake = FakeClient(
        [
            [make_raw(20, totalQuantity=None, unitsAvailableForConsumption=None)],
            [make_raw(20, totalQuantity=500, unitsAvailableForConsumption=500)],
            [make_raw(20, totalQuantity=500, unitsAvailableForConsumption=499)],
        ]
    )
    monitor = Monitor(db=db, client=fake, resolve_games=False)
    monitor.poll_once()
    monitor.poll_once()
    monitor.poll_once()
    kinds = [e["event_type"] for e in db.list_events(item_id=20)]
    assert kinds.count("went_limited") == 1


def test_sold_out_transition_is_logged_once(db):
    fake = FakeClient(
        [
            [make_raw(30, unitsAvailableForConsumption=5)],
            [make_raw(30, unitsAvailableForConsumption=0)],
            [make_raw(30, unitsAvailableForConsumption=0)],
        ]
    )
    monitor = Monitor(db=db, client=fake, resolve_games=False)
    monitor.poll_once()
    assert db.get_item(30)["status"] == "almost_gone"
    monitor.poll_once()
    assert db.get_item(30)["status"] == "sold_out"
    monitor.poll_once()
    sold_out_events = [e for e in db.list_events(item_id=30) if e["event_type"] == "sold_out"]
    assert len(sold_out_events) == 1


def test_verified_creator_is_flagged_brand_and_watchlisted(db):
    fake = FakeClient([[make_raw(40, creatorHasVerifiedBadge=True)]])
    monitor = Monitor(db=db, client=fake, resolve_games=False)
    summary = monitor.poll_once()
    assert summary.brand_new_ids == [40]
    assert db.get_item(40)["brand"] == 1
    _, names = db.watchlist_sets()
    assert "event studio" in names


def test_seed_watchlist_names_match_by_name_before_id_resolution(db):
    fake = FakeClient([[make_raw(50, creatorName="Medal.tv", creatorTargetId=777)]])
    monitor = Monitor(db=db, client=fake, resolve_games=False)
    summary = monitor.poll_once()
    assert summary.brand_new_ids == [50]
    # the seed row got its numeric ID backfilled from the feed
    ids, _ = db.watchlist_sets()
    assert 777 in ids


# ---------------------------------------------------------------------------
# derive_status boundaries (spec section 3)
# ---------------------------------------------------------------------------
def _status(**overrides):
    item = {
        "total_quantity": 1000,
        "units_remaining": 900,
        "is_off_sale": 0,
        "off_sale_deadline": None,
        "first_seen": to_iso(now_utc() - timedelta(hours=5)),
    }
    item.update(overrides)
    return derive_status(item)


def test_status_active_and_new():
    assert _status() == "active"
    assert _status(first_seen=to_iso(now_utc() - timedelta(minutes=30))) == "new"


def test_status_almost_gone_boundaries():
    assert _status(units_remaining=10) == "almost_gone"          # <= 10 copies
    assert _status(units_remaining=200) == "almost_gone"         # exactly 20%
    assert _status(units_remaining=201) == "active"              # just above 20%


def test_status_sold_out_and_ended():
    assert _status(units_remaining=0) == "sold_out"
    assert _status(is_off_sale=1) == "sold_out"
    past = to_iso(now_utc() - timedelta(hours=1))
    assert _status(off_sale_deadline=past) == "ended"


def test_client_rejects_non_discrete_limit():
    client = RobloxClient(max_retries=0)
    try:
        with pytest.raises(ValueError):
            client.search_free_limited(limit=50)
        with pytest.raises(ValueError):
            client.search_free_limited(limit=100)
    finally:
        client.close()

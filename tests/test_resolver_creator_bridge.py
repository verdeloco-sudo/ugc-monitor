"""Fix 1 step 3: creator-scoped search populates creator_defaults and a
later item from the same creator inherits the default place."""

import pytest

from src.db.database import Database
from src.poller.monitor import Monitor

CREATOR_ID = 424242


def make_raw(item_id=9101, **overrides):
    raw = {
        "id": item_id,
        "name": "Bridge Item",
        "description": "Claim in game.",
        "price": 0,
        "saleLocationType": "ExperiencesDevApiOnly",
        "totalQuantity": 250,
        "unitsAvailableForConsumption": 250,
        "creatorName": "Bridge Brand LLC",
        "creatorTargetId": CREATOR_ID,
        "creatorHasVerifiedBadge": False,
        "favoriteCount": 9,
        "itemCreatedUtc": "2026-12-25T00:00:00Z",
    }
    raw.update(overrides)
    return raw


class BridgeFakeClient:
    def __init__(self):
        self.creator_search_calls = []

    def search_pages(self, max_pages=2, limit=120):
        return [make_raw()]

    def fetch_item_details(self, ids):
        return []

    def fetch_thumbnails(self, ids):
        return {}

    def fetch_universe_metadata(self, ids):
        return {}

    def resolve_place_universes(self, ids):
        return {}

    def fetch_item_place_details(self, item_id):
        return {}  # details GET knows nothing (live reality)

    def search_by_creator(self, creator_id, creator_type=2, limit=120):
        self.creator_search_calls.append(creator_id)
        return [
            {"id": 9100, "rootPlaceId": 31337000, "universeId": 555000},
            {"id": 9101},  # no place on the item itself
        ]


@pytest.fixture()
def db(tmp_path):
    database = Database(tmp_path / "t.db")
    database.add_creator(creator_id=CREATOR_ID, creator_name="Bridge Brand LLC", reason="manual")
    yield database
    database.close()


def test_creator_bridge_populates_defaults_and_inherits(db):
    fake = BridgeFakeClient()
    summary = Monitor(db=db, client=fake, resolve_games=False).poll_once()
    assert summary.inserted == 1
    default = db.get_creator_default(CREATOR_ID)
    assert default is not None
    assert default["root_place_id"] == 31337000
    assert default["universe_id"] == 555000

    row = db.get_item(9101)
    assert row["root_place_id"] == 31337000
    assert row["resolved_via"] == "games_bridge"
    assert fake.creator_search_calls == [CREATOR_ID]


def test_creator_bridge_refresh_is_cached_for_30_minutes(db):
    fake = BridgeFakeClient()
    Monitor(db=db, client=fake, resolve_games=False).poll_once()
    Monitor(db=db, client=fake, resolve_games=False).poll_once()
    # second cycle: creator default is fresh (<30min) -> no new search
    assert fake.creator_search_calls == [CREATOR_ID]

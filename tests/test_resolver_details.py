"""Fix 1 step 2: single-item GET details fallback resolves rootPlaceId."""

import pytest

from src.db.database import Database
from src.poller.monitor import Monitor


def make_raw(item_id=9001, **overrides):
    raw = {
        "id": item_id,
        "name": "Detail Resolved Item",
        "description": "Claim at the statue in the event map.",
        "price": 0,
        "saleLocationType": "ExperiencesById",
        "totalQuantity": 500,
        "unitsAvailableForConsumption": 400,
        "creatorName": "Detail Studio",
        "creatorTargetId": 31001,
        "creatorHasVerifiedBadge": False,
        "favoriteCount": 5,
        "itemCreatedUtc": "2026-12-25T00:00:00Z",
        # note: no rootPlaceId in the search payload (the live reality)
    }
    raw.update(overrides)
    return raw


class DetailsFakeClient:
    def __init__(self):
        self.single_get_calls = []

    def search_pages(self, max_pages=2, limit=120):
        return [make_raw()]

    def fetch_item_details(self, ids):  # batch POST stub (enrichment)
        return []

    def fetch_thumbnails(self, ids):
        return {}

    def fetch_universe_metadata(self, ids):
        return {}

    def resolve_place_universes(self, ids):
        return {}

    def fetch_item_place_details(self, item_id):
        self.single_get_calls.append(item_id)
        return {"id": item_id, "rootPlaceId": 777000111, "name": "Detail Resolved Item"}

    def search_by_creator(self, creator_id, creator_type=2, limit=120):
        return []


@pytest.fixture()
def db(tmp_path):
    database = Database(tmp_path / "t.db")
    yield database
    database.close()


def test_details_get_resolves_place(db):
    fake = DetailsFakeClient()
    monitor = Monitor(db=db, client=fake, resolve_games=False)
    summary = monitor.poll_once()
    assert summary.inserted == 1 and not summary.errors
    row = db.get_item(9001)
    assert row["root_place_id"] == 777000111
    assert row["resolved_via"] == "details"
    assert fake.single_get_calls == [9001]


def test_details_get_empty_payload_falls_through_to_unresolved(db):
    class EmptyDetails(DetailsFakeClient):
        def fetch_item_place_details(self, item_id):
            self.single_get_calls.append(item_id)
            return {"id": item_id, "saleLocationType": "ExperiencesById"}  # no place keys

    fake = EmptyDetails()
    Monitor(db=db, client=fake, resolve_games=False).poll_once()
    row = db.get_item(9001)
    assert row["root_place_id"] is None
    assert row["resolved_via"] == "unresolved"

"""Fix 1 step 4: roblox.com/games/<id> in the description is extracted."""

import pytest

from src.db.database import Database
from src.poller.filtering import extract_place_id_from_description
from src.poller.monitor import Monitor


def make_raw(item_id=9201, **overrides):
    raw = {
        "id": item_id,
        "name": "Linked Item",
        "description": "Claim your prize in the event game: "
        "https://www.roblox.com/games/123456789 — good luck!",
        "price": 0,
        "saleLocationType": "ExperiencesDevApiOnly",
        "totalQuantity": 100,
        "unitsAvailableForConsumption": 100,
        "creatorName": "Link Studio",
        "creatorTargetId": 32002,
        "creatorHasVerifiedBadge": False,
        "favoriteCount": 2,
        "itemCreatedUtc": "2026-12-25T00:00:00Z",
    }
    raw.update(overrides)
    return raw


class DescriptionFakeClient:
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
        return {}

    def search_by_creator(self, creator_id, creator_type=2, limit=120):
        return []


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Play at roblox.com/games/424242 now", 424242),
        ("https://www.roblox.com/games/987654321?ref=ugc", 987654321),
        ("No link here at all", None),
        ("", None),
        (None, None),
        ("roblox.com/games/ notanumber", None),
    ],
)
def test_extract_place_id_from_description(text, expected):
    assert extract_place_id_from_description(text) == expected


@pytest.fixture()
def db(tmp_path):
    database = Database(tmp_path / "t.db")
    yield database
    database.close()


def test_description_link_resolves_place(db):
    fake = DescriptionFakeClient()
    Monitor(db=db, client=fake, resolve_games=False).poll_once()
    row = db.get_item(9201)
    assert row["root_place_id"] == 123456789
    assert row["resolved_via"] == "description"

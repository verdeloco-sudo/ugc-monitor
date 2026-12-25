"""Fix 1 terminal state: no signals anywhere -> NULL place, 'unresolved',
and the UI contract (gray button + tooltip + via badge) is present."""

from pathlib import Path

import pytest

from src.api.app import serialize_item
from src.db.database import Database
from src.poller.monitor import Monitor

INDEX_HTML = Path(__file__).resolve().parents[1] / "src" / "ui" / "index.html"


def make_raw(item_id=9301, **overrides):
    raw = {
        "id": item_id,
        "name": "Mystery Item",
        "description": "Claim somehow, somewhere.",
        "price": 0,
        "saleLocationType": "ExperiencesDevApiOnly",
        "totalQuantity": 50,
        "unitsAvailableForConsumption": 50,
        "creatorName": "Quiet Creator",
        "creatorTargetId": 33003,
        "creatorHasVerifiedBadge": False,
        "favoriteCount": 0,
        "itemCreatedUtc": "2026-12-25T00:00:00Z",
    }
    raw.update(overrides)
    return raw


class UnresolvedFakeClient:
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


@pytest.fixture()
def db(tmp_path):
    database = Database(tmp_path / "t.db")
    yield database
    database.close()


def test_unresolved_item_stays_null(db):
    Monitor(db=db, client=UnresolvedFakeClient(), resolve_games=False).poll_once()
    row = db.get_item(9301)
    assert row["root_place_id"] is None
    assert row["resolved_via"] == "unresolved"


def test_unresolved_serializes_without_game_url(db):
    Monitor(db=db, client=UnresolvedFakeClient(), resolve_games=False).poll_once()
    payload = serialize_item(db.get_item(9301), set(), set())
    assert payload["game_url"] is None
    assert payload["resolved_via"] == "unresolved"
    assert payload["catalog_url"].endswith("/9301")  # catalog stays primary


def test_ui_contract_for_unresolved_cards():
    html = INDEX_HTML.read_text(encoding="utf-8")
    # gray disabled button carries the exact tooltip from the patch spec
    assert "game not resolved — open catalog" in html
    assert '"No game link"' in html
    # resolved cards get a "via ..." badge
    assert "via-badge" in html
    assert "via creator" in html and "via details" in html and "via description" in html

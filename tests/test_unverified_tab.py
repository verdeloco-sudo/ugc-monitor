"""Fix 2: /api/items?tab=unverified returns only brand_unverified rows,
favorite_count descending; generic rows hidden from default tabs but
visible under tab=all&tier=generic."""

import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.db.database import Database
from src.poller.monitor import to_iso, now_utc


def _seed(db: Database) -> None:
    now = to_iso(now_utc())
    rows = [
        # id, tier, favorites, status
        (101, "brand_unverified", 10, "active"),
        (102, "brand_unverified", 500, "active"),
        (103, "brand_unverified", 100, "active"),
        (201, "brand_confirmed", 9999, "active"),
        (301, "generic", 5000, "active"),
    ]
    for item_id, tier, favs, status in rows:
        db.upsert_item(
            {
                "id": item_id,
                "name": f"Item {item_id}",
                "description": "Claim in game.",
                "price": 0,
                "sale_location_type": 4,
                "total_quantity": 1000,
                "units_remaining": 900,
                "creator_name": f"Creator {item_id}",
                "creator_id": 9000 + item_id,
                "creator_verified": 1 if tier == "brand_confirmed" else 0,
                "is_officially_licensed": 0,
                "is_community_licensed": 0,
                "favorite_count": favs,
                "is_off_sale": 0,
                "brand": 1 if tier == "brand_confirmed" else 0,
                "brand_tier": tier,
                "status": status,
            },
            now,
        )


@pytest.fixture()
def client(tmp_path):
    db_path = str(tmp_path / "tab.db")
    db = Database(db_path)
    _seed(db)
    db.close()
    app = create_app(db_path=db_path, start_background=False)
    with TestClient(app) as c:
        yield c


def test_unverified_tab_only_unverified_sorted_by_favorites(client):
    resp = client.get("/api/items", params={"tab": "unverified", "limit": 50})
    assert resp.status_code == 200
    body = resp.json()
    ids = [it["id"] for it in body["items"]]
    assert ids == [102, 103, 101]  # 500, 100, 10 favorites desc
    assert all(it["brand_tier"] == "brand_unverified" for it in body["items"])
    assert body["total"] == 3


def test_generic_hidden_from_feed_but_present_in_all(client):
    feed = client.get("/api/items", params={"tab": "feed", "limit": 50}).json()
    feed_ids = {it["id"] for it in feed["items"]}
    assert 301 not in feed_ids  # generic hidden from default tabs
    assert {101, 102, 103, 201} <= feed_ids  # unverified + confirmed surfaced

    all_generic = client.get(
        "/api/items", params={"tab": "all", "tier": "generic", "limit": 50}
    ).json()
    assert [it["id"] for it in all_generic["items"]] == [301]

    all_items = client.get("/api/items", params={"tab": "all", "limit": 50}).json()
    assert {it["id"] for it in all_items["items"]} == {101, 102, 103, 201, 301}

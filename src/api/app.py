"""Local HTTP API + static UI server.

Run it with ``python run.py`` (repo root) or
``uvicorn src.api.app:app --host 0.0.0.0 --port 8000``.

Endpoints
---------
GET  /                         Stud-port web UI (Live Feed / Watchlist /
                               Almost Gone / Sold Out / Settings)
GET  /api/items?tab=&q=&limit=&offset=   item cards for a tab (JSON)
GET  /api/stats                counts, watchlist size, last poll info
POST /api/poll                 run one poll cycle now (synchronous)
GET  /api/watchlist            list watchlist creators
POST /api/watchlist            add creator by id and/or name
DELETE /api/watchlist/{key}    remove by row id, creator id or name
GET/POST /api/settings         poll interval minutes + Discord webhook URL
GET  /api/export?format=json|csv&tab=all   export items
GET  /api/health               liveness + last Roblox rate-limit snapshot

The server also runs the poller in the background (default every
5 minutes; interval stored in the DB settings table wins after the
first cycle). Binding: ``0.0.0.0`` so the app works in sandboxed
previews as well as locally.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from src.db.database import Database
from src.poller.client import RobloxClient
from src.poller.filtering import claim_method
from src.poller.monitor import Monitor, derive_status, now_utc, stock_fraction, to_iso

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "src" / "ui"


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


class WatchlistIn(BaseModel):
    creator_id: Optional[int] = None
    creator_name: Optional[str] = None
    note: Optional[str] = None


class SettingsIn(BaseModel):
    poll_interval_minutes: Optional[int] = Field(default=None, ge=1, le=1440)
    discord_webhook_url: Optional[str] = None


def serialize_item(
    row: dict[str, Any],
    watch_ids: set[int],
    watch_names: set[str],
    now=None,
) -> dict[str, Any]:
    """DB row -> UI card payload with a *live* derived status."""
    now = now or now_utc()
    status = derive_status(row, now=now)
    brand = bool(row.get("brand"))
    if not brand:
        if row.get("creator_id") is not None and int(row["creator_id"]) in watch_ids:
            brand = True
        elif (row.get("creator_name") or "").strip().lower() in watch_names:
            brand = True
    root_place_id = row.get("root_place_id")
    frac = stock_fraction(row)
    tier = row.get("brand_tier")
    if brand:
        tier = "brand_confirmed"
    elif not tier:
        tier = "brand_unverified"
    return {
        "id": row.get("id"),
        "name": row.get("name"),
        "creator_name": row.get("creator_name"),
        "creator_id": row.get("creator_id"),
        "creator_verified": bool(row.get("creator_verified")),
        "brand": brand,
        "brand_tier": tier,
        "description": row.get("description") or "",
        "claim_method": claim_method(row.get("description")),
        "price": row.get("price"),
        "sale_location_type": row.get("sale_location_type"),
        "total_quantity": row.get("total_quantity"),
        "units_remaining": row.get("units_remaining"),
        "stock_fraction": frac,
        "status": status,
        "stored_status": row.get("status"),
        "root_place_id": root_place_id,
        "resolved_via": row.get("resolved_via")
        or ("search" if root_place_id else "unresolved"),
        "universe_id": row.get("universe_id"),
        "universe_name": row.get("universe_name"),
        "is_officially_licensed": bool(row.get("is_officially_licensed")),
        "is_community_licensed": bool(row.get("is_community_licensed")),
        "favorite_count": row.get("favorite_count"),
        "is_off_sale": bool(row.get("is_off_sale")),
        "off_sale_deadline": row.get("off_sale_deadline"),
        "item_created_utc": row.get("item_created_utc"),
        "first_seen": row.get("first_seen"),
        "last_checked": row.get("last_checked"),
        "thumbnail_url": row.get("thumbnail_url"),
        "collectible_item_id": row.get("collectible_item_id"),
        "catalog_url": f"https://www.roblox.com/catalog/{row.get('id')}",
        "game_url": (
            f"https://www.roblox.com/games/{root_place_id}" if root_place_id else None
        ),
    }


def create_app(
    db_path: Optional[str] = None,
    start_background: Optional[bool] = None,
    poll_pages: Optional[int] = None,
) -> FastAPI:
    db_path = db_path or os.environ.get(
        "UGC_DB_PATH", str(REPO_ROOT / "data" / "ugc_monitor.db")
    )
    if start_background is None:
        start_background = os.environ.get("UGC_NO_BACKGROUND", "") not in ("1", "true")
    pages = poll_pages or _env_int("UGC_PAGES", 2)
    if not os.environ.get("UGC_POLL_INTERVAL_MIN"):
        pass  # interval lives in DB settings; env is only the first-run default

    db = Database(db_path)
    db.ensure_seed_watchlist()
    client = RobloxClient()

    def build_monitor() -> Monitor:
        webhook = db.get_setting("discord_webhook_url") or os.environ.get(
            "DISCORD_WEBHOOK_URL"
        )
        return Monitor(db=db, client=client, pages=pages, webhook_url=webhook)

    def current_interval_seconds() -> float:
        raw = db.get_setting("poll_interval_minutes")
        try:
            minutes = float(raw) if raw else _env_int("UGC_POLL_INTERVAL_MIN", 5)
        except ValueError:
            minutes = 5
        return max(60.0, minutes * 60.0)

    async def background_loop() -> None:
        # Poll immediately on boot so the UI is never empty on a fresh DB,
        # then re-read the (possibly user-changed) interval each cycle.
        while True:
            try:
                await run_in_threadpool(build_monitor().poll_once)
            except Exception as exc:  # background loop must never die
                db.set_setting("last_poll_error", f"{type(exc).__name__}: {exc}")
            try:
                await asyncio.sleep(current_interval_seconds())
            except asyncio.CancelledError:
                return

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        task = None
        if start_background:
            task = asyncio.create_task(background_loop())
        try:
            yield
        finally:
            if task is not None:
                task.cancel()

    app = FastAPI(title="UGC Monitor", version="1.0.0", lifespan=lifespan)
    app.state.db = db
    app.state.client = client
    app.state.pages = pages

    # ------------------------------------------------------------------
    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(UI_DIR / "index.html")

    if UI_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(UI_DIR)), name="static")

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        rl = client.last_rate_limit
        return {
            "ok": True,
            "time": to_iso(now_utc()),
            "roblox_rate_limit": {
                "limit_raw": rl.limit_raw,
                "remaining": rl.remaining,
                "reset": rl.reset,
            },
        }

    @app.get("/api/items")
    async def list_items(
        tab: str = Query("feed"),
        q: Optional[str] = Query(None),
        tier: Optional[str] = Query(None),
        limit: int = Query(120, ge=1, le=500),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        if tab not in (
            "feed", "new", "almost_gone", "watchlist", "unverified",
            "sold_out", "all",
        ):
            raise HTTPException(status_code=400, detail=f"unknown tab {tab!r}")
        try:
            rows, total = db.get_items(
                tab=tab, limit=limit, offset=offset, query=q, tier=tier
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        watch_ids, watch_names = db.watchlist_sets()
        return {
            "tab": tab,
            "tier": tier,
            "total": total,
            "items": [serialize_item(r, watch_ids, watch_names) for r in rows],
        }

    @app.get("/api/stats")
    async def stats() -> dict[str, Any]:
        out = db.stats()
        out["poll_interval_minutes"] = current_interval_seconds() / 60.0
        return out

    @app.post("/api/poll")
    async def poll_now() -> dict[str, Any]:
        summary = await run_in_threadpool(build_monitor().poll_once)
        return summary.to_dict()

    @app.get("/api/watchlist")
    async def list_watchlist() -> dict[str, Any]:
        return {"items": db.list_watchlist()}

    @app.post("/api/watchlist")
    async def add_watchlist(body: WatchlistIn) -> dict[str, Any]:
        if body.creator_id is None and not (body.creator_name or "").strip():
            raise HTTPException(
                status_code=400, detail="creator_id or creator_name is required"
            )
        try:
            row = db.add_creator(
                creator_id=body.creator_id,
                creator_name=(body.creator_name or "").strip(),
                reason="manual",
                note=body.note,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"item": row}

    @app.delete("/api/watchlist/{key}")
    async def delete_watchlist(key: str) -> dict[str, Any]:
        try:
            numeric = int(key)
        except ValueError:
            numeric = None
        removed = db.remove_creator(numeric if numeric is not None else key)
        if not removed:
            raise HTTPException(status_code=404, detail="watchlist creator not found")
        return {"removed": True}

    @app.get("/api/settings")
    async def get_settings() -> dict[str, Any]:
        return {
            "poll_interval_minutes": current_interval_seconds() / 60.0,
            "discord_webhook_url": db.get_setting("discord_webhook_url")
            or os.environ.get("DISCORD_WEBHOOK_URL")
            or "",
        }

    @app.post("/api/settings")
    async def post_settings(body: SettingsIn) -> dict[str, Any]:
        if body.poll_interval_minutes is not None:
            db.set_setting("poll_interval_minutes", str(int(body.poll_interval_minutes)))
        if body.discord_webhook_url is not None:
            db.set_setting("discord_webhook_url", body.discord_webhook_url.strip())
        return await get_settings()

    @app.get("/api/export")
    async def export(
        format: str = Query("json"),
        tab: str = Query("all"),
    ):
        rows, _total = db.get_items(tab=tab, limit=100000, offset=0)
        watch_ids, watch_names = db.watchlist_sets()
        items = [serialize_item(r, watch_ids, watch_names) for r in rows]
        if format == "csv":
            buffer = io.StringIO()
            fields = [
                "id", "name", "creator_name", "creator_id", "status", "brand",
                "price", "total_quantity", "units_remaining", "sale_location_type",
                "root_place_id", "universe_name", "catalog_url", "game_url",
                "claim_method", "first_seen",
            ]
            writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            for it in items:
                writer.writerow(it)
            return PlainTextResponse(
                buffer.getvalue(),
                media_type="text/csv",
                headers={"Content-Disposition": "attachment; filename=ugc_items.csv"},
            )
        if format != "json":
            raise HTTPException(status_code=400, detail="format must be json or csv")
        return JSONResponse(
            content=items,
            headers={"Content-Disposition": "attachment; filename=ugc_items.json"},
        )

    return app


# uvicorn entry point: uvicorn src.api.app:app
app = create_app()

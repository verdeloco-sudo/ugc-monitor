# Roblox Free-UGC Event Monitor

Monitors Roblox for **free Limited UGC items obtainable through gameplay in
official / sponsored / brand events** — and excludes AFK/idle/obby/spin/tower/
clicker/simulator/tycoon bait, Giftsplosion 2026, Roblox Plus Days, RIVALS and
the Esports Nations Cup by hard-coded name patterns.

The window UI follows the **Stud UI Clean Roblox** kit
([TemporaryLooker22/Stud-UI-Clean-Roblox](https://github.com/TemporaryLooker22/Stud-UI-Clean-Roblox)):
3D stud buttons with lip/gradient/glass streaks, heavy outlined extruded text,
dark glass windows at 1050×620 with one `WindowScale`, spinning sunbursts and
springy motion on every interaction.

> Кратко по-русски: локальное приложение на Python (FastAPI + SQLite), которое
> каждые 5 минут опрашивает каталог Roblox (`MinPrice=0&MaxPrice=0&SalesTypeFilter=2`),
> отфильтровывает бесплатные лимитки, раздающиеся в игре, помечает брендовые
> дропы (verified badge / лицензии / watchlist) и показывает их в окне в стиле
> Stud UI. Есть веб-интерфейс и нативный вариант внутри Roblox Studio.

## Architecture choice: Option C (Hybrid) + faithful web port

The spec offered three shapes. This repo implements **Option C**, with the
Option-A web port included as the primary day-to-day viewer:

* **Python backend (always)** — FastAPI + SQLite. It alone polls the catalog
  every 5 minutes, diffs by asset ID, enriches *new* items only, applies the
  `saleLocationType` matrix, exclusion regexes and brand filter, and stores
  everything locally. Polling must live outside Roblox: it has to run while
  no experience server exists, and Roblox `HttpService` cannot be called from
  a client script at all.
* **Web UI (Option A port, `src/ui/index.html`)** — a faithful CSS/JS port of
  the kit's design tokens (button themes, tinted outlines, sunburst slots,
  `WindowScale` formula, hover/press/float/banner motion, interaction sounds).
  Runs in any browser with zero Roblox required — this is the "runs without
  opening Roblox" deliverable.
* **In-experience GUI (Option C bridge, `src/ui/luau/`)** — the *native* kit:
  `UGCMonitor.luau` builds the exact `UI.Window(1050×620, Header="blue", …)`
  screen in a ScreenGui, `UGCMonitorController.client.luau` wires
  `Motion.Window`/`BindButton`/`SelectTab`/`Float`/`Shake`/`ShowBanner` and
  renders `UI.ProductCard` + `UI.ProgressBar` per item, and
  `UGCMonitorServer.server.luau` (server Script, because `HttpService` is
  server-only) reads this backend and pushes JSON through RemoteEvents.
  This gives the pixel-exact Stud look inside Roblox without moving the
  polling work into the game.

Pure Option B (polling from inside Roblox) was rejected: an experience only
exists while someone is in it, and the catalog cadence/rate-limit discipline
belongs in a small always-on local service.

## Quick start

```bash
git clone <your-fork-url> ugc-monitor
cd ugc-monitor
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python run.py            # serves http://localhost:8000 (0.0.0.0:$PORT)
```

Open <http://localhost:8000>. On boot the server polls the catalog once
immediately (DB is seeded with the 5 researched brand accounts), then every
5 minutes. Hit **Refresh** any time to poll now.

Standalone poller (cron / GitHub Actions / no server):

```bash
python scripts/seed_watchlist.py          # insert the 5 brand accounts
python scripts/run_poller.py --once --pages 1
python scripts/run_poller.py --interval-min 5   # loop forever
```

Environment variables: `UGC_DB_PATH`, `UGC_POLL_INTERVAL_MIN` (first-run
default; the Settings screen persists its own value in SQLite),
`UGC_PAGES` (search pages per cycle, 120 items each), `DISCORD_WEBHOOK_URL`,
`HOST`, `PORT`.

## How a poll cycle works

1. **One search call** (the foundation):
   `GET https://catalog.roblox.com/v2/search/items/details?MinPrice=0&MaxPrice=0&SalesTypeFilter=2&SortType=3&SortAggregation=0&limit=120`
   — free only (`MaxPrice`, never the wrong `PriceMax`), Collectibles only,
   newest first, past-12-hours window. `limit` is validated against the
   discrete set the API accepts: `10, 28, 30, 60, 120`. Pages follow the
   opaque `nextPageCursor` with otherwise-identical parameters.
2. **Filter** (pure functions in `src/poller/filtering.py`):
   `saleLocationType` matrix (in-game `2/4/6` always in; dual `3/5/7` only
   when `price == 0`; `ShopOnly`/N-A out), exclusion regexes on item +
   experience names, then brand detection: verified badge **or**
   `isOfficiallyLicensed`/`isCommunityLicensed` (games API) **or** watchlist
   match by creator ID or name.
3. **Diff by ID** against SQLite: unseen IDs are new. Enrichment happens
   *only* for new items: one batch `POST /v1/catalog/items/details`
   (best-effort, see reality checks below), thumbnails, and — when a place/
   universe ID is known — games metadata for the licensed flags.
4. **Transitions** on tracked items: `totalQuantity` null → finite logs
   `went_limited`; crossing into ≤20% / ≤10 copies logs `stock_low`;
   reaching 0/off-sale logs `sold_out` (each once per transition).
5. Verified creators seen in the feed are remembered in the watchlist with
   `reason='verified'`; seed rows get their numeric IDs backfilled by name.
6. Optional Discord webhook posts brand drops and stock alerts.

Rate limits are read from headers on every response
(`x-ratelimit-limit/-remaining/-reset`); HTTP 429 honors `retry-after`,
then capped exponential backoff. The 5-minute cadence applies to search;
details/thumbnails are never polled for the historical set.

## Live-API reality checks (verified 2026-12-25)

The running code reflects what the API actually returns today, which differs
from the spec in four places — each handled explicitly, not silently:

| Spec assumption | Live behavior | Handling |
|---|---|---|
| `saleLocationType` is an integer enum 0–7 | v2 search returns **string names** (`"ExperiencesDevApiOnly"`, …) | `normalize_sale_location()` accepts int, string name, numeric string; canonical int everywhere else |
| Search rows carry `rootPlaceId`/`universeName` | Both keys are **absent** in the v2 search payload | Game link renders when a place ID is known (details/watchlist seeds); otherwise the card shows a disabled gray “No game link” button with the reason. Place→universe→games bridge implemented for when IDs appear |
| `isOffSale` is boolean | **`null`** in search rows | Normalized to 0; sold-out state derives from `unitsAvailableForConsumption == 0` / off-sale deadline |
| `POST /v1/catalog/items/details` with an ID list just works | Requires the **XSRF handshake** (403 + `x-csrf-token`, retry with header); a bare ID list then returns `400 Invalid count` | Client performs the handshake once and treats details as best-effort enrichment: failures are logged in the poll summary and the cycle continues on search data (which already includes `collectibleItemId`, stock and price) |

Also proven live: search limit `10/min` with `x-ratelimit-*` headers, HTTP 429
on the details endpoint under burst, and the thumbnails API
(`thumbnails.roblox.com/v1/assets`) returning completed stock icons used on
cards.

## HTTP API

| Endpoint | Purpose |
|---|---|
| `GET /` | Web UI (Live Feed · New · Almost Gone · Watchlist · Sold Out · Settings) |
| `GET /api/items?tab=feed\|new\|almost_gone\|watchlist\|sold_out\|all&q=&limit=&offset=` | Card payloads (stock %, claim method, catalog/game links, live status) |
| `GET /api/stats` | Counts by status, watchlist size, last poll |
| `POST /api/poll` | Run one poll cycle immediately |
| `GET/POST /api/watchlist`, `DELETE /api/watchlist/{id}` | Manage creators (name and/or ID) |
| `GET/POST /api/settings` | Poll interval minutes, Discord webhook URL |
| `GET /api/export?format=json\|csv&tab=all` | Download tracked items |
| `GET /api/health` | Liveness + last Roblox rate-limit snapshot |

## Roblox Studio setup (native Stud UI)

1. Clone the kit and install its three modules in your place —
   `StudUI`, `StudMotion`, `CheckUIIcons` as ModuleScripts in
   `ReplicatedStorage` (Rojo-map its `src/` or copy the files).
2. Enable **Game Settings → Security → Allow HTTP Requests**.
3. Run the builder once in Edit mode (command bar / MCP `execute_luau`):
   `require(game.ServerStorage.UGCUI.UGCMonitor)(require(game.ReplicatedStorage.StudUI), require(game.ReplicatedStorage.CheckUIIcons), game.StarterGui)`
   (put `UGCMonitor.luau` in `ServerStorage.UGCUI` first). This generates
   the 1050×620 ScreenGui in StarterGui.
4. Insert `UGCMonitorController.client.luau` contents as a **LocalScript
   inside that ScreenGui**, and `UGCMonitorServer.server.luau` as a regular
   **Script in ServerScriptService**.
5. Start the backend (`python run.py`) on the same machine for Studio
   testing (`BACKEND_URL` defaults to `http://localhost:8000` in the server
   script). For a published experience, host the backend behind HTTPS and
   change that one constant.

Each card built by the controller shows: thumbnail/fallback icon, name,
creator (+verified), brand pill, rarity-mapped status line, claim method from
the item description, stock text + `UI.ProgressBar`, status badge
(NEW/LOW STOCK/SOLD OUT/BRAND), FREE button → catalog page, Play game button
→ `roblox.com/games/{rootPlaceId}` when known. All three Luau files pass
`luau-compile` (official Luau 0.751); runtime behavior in Studio was not
exercised from this environment (no Studio available), so treat the first
in-Studio run as the visual QA pass against the kit checklist.

## Project layout

```
ugc-monitor/
├── run.py                      # uvicorn entry point (0.0.0.0:$PORT)
├── requirements.txt            # fastapi, uvicorn, httpx
├── requirements-dev.txt        # + pytest
├── src/
│   ├── db/database.py          # SQLite schema + CRUD + watchlist seeds
│   ├── poller/
│   │   ├── client.py           # catalog/games/thumbnails client, 429 discipline
│   │   ├── filtering.py        # saleLocationType matrix, exclusions, brand filter
│   │   └── monitor.py          # poll cycle: diff, enrich, transitions, webhook
│   ├── api/app.py              # FastAPI app factory + background poll loop
│   └── ui/
│       ├── index.html          # Stud-port web UI (self-contained)
│       └── luau/               # native kit builder + controller + server bridge
├── scripts/
│   ├── seed_watchlist.py       # the 5 researched brand accounts
│   └── run_poller.py           # standalone poller (--once / loop)
├── tests/                      # offline pytest: filter matrix, brand filter, diff
└── .github/workflows/poll.yml  # optional 5-min cloud poller + DB artifact
```

Schema notes: core tables follow the spec (`items`, `watchlist_creators`,
`events_log`). Deliberate deviations, documented in `src/db/database.py`:
`watchlist_creators` uses a surrogate `id` PK with nullable-unique
`creator_id` (name-known seeds resolve IDs later), and `items` gains cache
columns (`thumbnail_url`, `collectible_item_id`, `off_sale_deadline`,
`universe_id`, `brand`) recovered from live payloads.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest tests -q     # 56 offline tests, no network
```

Coverage: full `saleLocationType` matrix in int **and** live string form,
exclusion regexes (incl. word-boundary non-matches), brand signals
(verified/licensed/watchlist by ID and by name, incl. Cyrillic seed names),
two-poll diff with a fake client (new-ID detection, no duplicates, details
requested only for new IDs), went-limited and sold-out transitions firing
exactly once, status boundaries (20% / ≤10 / <1h new / off-sale deadline),
and the discrete-`limit` validation.

## Acceptance checklist (verified in this repo)

- [x] Live run against the catalog API returns items; `saleLocationType`
      parsed (string→int) and filtered — e.g. 2026-12-25: 240 fetched,
      239 kept, 1 rejected (ShopOnly), second consecutive poll inserted 0 /
      updated all (set-diff proof).
- [x] Exclusion regex removes AFK/Idle/Obby/Spin/Tower/Clicker/Simulator/
      Tycoon and Giftsplosion/Plus Days/RIVALS/Esports Nations Cup.
- [x] Brand filter flags `creatorHasVerifiedBadge == true` (5 brand items
      in the first live page) plus licensed/watchlist signals.
- [x] New-item detection across two consecutive polls (fake-client tests +
      live second poll).
- [x] UI renders Live Feed, Watchlist and Almost Gone screens (web port
      live; native Luau screens compile-checked, Studio QA pending).
- [x] Cards show name, creator, stock remaining/total + progress, status
      badge, catalog link, game link (when the payload carries a place ID —
      see reality checks), claim method from the description.
- [x] 429 handling reads `retry-after`, backs off, never crashes a cycle
      (observed live; unit-covered by design).
- [x] README documents architecture choice and exact run commands.

## Publishing to GitHub

This folder is a self-contained git repository (committed, `_refs/` and the
SQLite DB excluded via `.gitignore`). To publish:

```bash
# 1. create an EMPTY repo named e.g. "ugc-monitor" on github.com (no README)
git remote add origin https://github.com/<you>/ugc-monitor.git
git push -u origin main
```

`.github/workflows/poll.yml` is included: enable Actions and add an optional
`DISCORD_WEBHOOK_URL` repository secret; each scheduled run uploads a fresh
`ugc_monitor.db` artifact.

## Sources

Stud UI Clean Roblox kit (`SKILL.md`, `references/design-tokens.md`,
`references/checklist.md`, `src/StudUI.luau`, `src/StudMotion.luau`,
`examples/06_MenuController.client.luau`) · Roblox Creator Docs catalog
domain reference · live catalog/games/thumbnails payloads (2026-12-25).

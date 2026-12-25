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
| Search rows carry `rootPlaceId`/`universeName` | Both keys are **absent** in the v2 search payload (verified live again after the resolver patch: single-item GET and creator-scoped search also omit them) | Four-step resolver, cached per item in `resolved_via`: `search` (payload, if ever present) → `details` (single-item GET, new items only) → `games_bridge` (creator default) → `description` (`roblox.com/games/<id>` regex) → `unresolved`. Live after the patch: 10+ items resolved via description; creator defaults cached (see below) |
| `isOffSale` is boolean | **`null`** in search rows | Normalized to 0; sold-out state derives from `unitsAvailableForConsumption == 0` / off-sale deadline |
| `POST /v1/catalog/items/details` with an ID list just works | Requires the **XSRF handshake** (403 + `x-csrf-token`, retry with header); a bare ID list then returns `400 Invalid count` | Batch POST is used only as best-effort enrichment for new items (handshake once, failures logged, cycle continues on search data). The **resolver** uses the single-item GET instead — `GET /v1/catalog/items/{id}/details?itemType=Asset` (200 without XSRF; live payloads carry no place keys either — measured bucket 7/min, so the resolver caps at 6 calls per cycle, brand items first) |

Also proven live: search limit `10/min` with `x-ratelimit-*` headers, HTTP 429
on the details endpoint under burst, and the thumbnails API
(`thumbnails.roblox.com/v1/assets`) returning completed stock icons used on
cards.

### Game-link resolution & brand tiers

Every kept item gets `resolved_via` (first path that produced
`root_place_id`): **search** payload → **details** single-item GET (new
items only, capped at 6/cycle against the measured 7/min bucket, brand
first) → **games_bridge** (creator default from creator-scoped search,
cached in `creator_defaults`, refreshed ≤1×/30 min per creator, ≤3
creators/cycle, missing-place creators first) → **description**
(`roblox.com/games/<id>` regex) → **unresolved**. Previous resolutions are
carried over between polls. Cards show a `via …` badge; unresolved cards
render the gray disabled button (tooltip: `game not resolved — open catalog`).

Brand classification is three-tier (`BRAND_NAME_PATTERNS` in
`src/poller/filtering.py`): `brand_confirmed` (verified/licensed/watchlist)
behaves as before; `brand_unverified` (passes the matrix + exclusions,
brand-y creator/item name, no confirmed signal) is stored and shown in the
**Unverified** tab (yellow pill, favorites desc) instead of being dropped;
`generic` (hobby items) is stored but hidden from default tabs — visible
only under **All** with the tier chips.

## HTTP API

| Endpoint | Purpose |
|---|---|
| `GET /` | Web UI (Live Feed · New · Almost Gone · Watchlist · Sold Out · Settings) |
| `GET /api/items?tab=feed\|new\|watchlist\|unverified\|almost_gone\|sold_out\|all&q=&tier=&limit=&offset=` | Card payloads (stock %, claim method, catalog/game links, live status, `resolved_via`, `brand_tier`). `tab=unverified` = brand_unverified by favorites desc; `tab=all&tier=confirmed\|unverified\|generic` filters tiers; generic rows are hidden from default tabs |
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
├── tests/                      # offline pytest: matrix, tiers, resolvers, diff
├── docs/studio-qa.md           # in-Studio QA checklist for the Luau variant
└── .github/workflows/poll.yml  # optional 5-min cloud poller + DB artifact
```

Schema notes: core tables follow the spec (`items`, `watchlist_creators`,
`events_log`). Deliberate deviations, documented in `src/db/database.py`:
`watchlist_creators` uses a surrogate `id` PK with nullable-unique
`creator_id` (name-known seeds resolve IDs later), and `items` gains cache
columns (`thumbnail_url`, `collectible_item_id`, `off_sale_deadline`,
`universe_id`, `brand`) recovered from live payloads, plus `resolved_via`
(`search|details|games_bridge|description|unresolved`), `brand_tier`
(`brand_confirmed|brand_unverified|generic`) and the `creator_defaults`
cache table (30-min refresh, ≤3 creators/cycle) for the games bridge.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest tests -q     # 79 offline tests, no network
```

Coverage: full `saleLocationType` matrix in int **and** live string form,
exclusion regexes (incl. word-boundary non-matches), brand signals
(verified/licensed/watchlist by ID and by name, incl. Cyrillic seed names),
two-poll diff with a fake client (new-ID detection, no duplicates, details
requested only for new IDs), went-limited and sold-out transitions firing
exactly once, status boundaries (20% / ≤10 / <1h new / off-sale deadline),
the discrete-`limit` validation, three-tier brand classification, the Unverified tab ordering, and all four game-link resolver paths (details GET, creator bridge + 30-min cache, description regex, unresolved UI contract).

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
- [x] UI renders Live Feed, New, Watchlist, **Unverified**, Almost Gone,
      Sold Out, All (with tier chips) and Settings screens (web port live;
      native Luau screens compile-checked + statically audited — first
      in-Studio run still pending, see `docs/studio-qa.md`).
- [x] Cards show name, creator, stock remaining/total + progress, status
      badge, catalog link, game link from the 4-step resolver with a
      `via details|creator|description|search` badge (gray “No game link”
      with tooltip `game not resolved — open catalog` when unresolved),
      claim method from the description.
- [x] 429 handling reads `retry-after`, backs off, never crashes a cycle
      (observed live; unit-covered by design).
- [x] README documents architecture choice and exact run commands.

## Publishing to GitHub

Published: **https://github.com/verdeloco-sudo/ugc-monitor**
(public, `main` branch; commits per fix: base app → game-link resolver →
brand tiers → studio audit → this README).

```bash
git push -u origin main   # already configured; gh auth is set up with
                          # repo + workflow scopes for .github/workflows/
```

`.github/workflows/poll.yml` is active on the remote: enable Actions and
add an optional `DISCORD_WEBHOOK_URL` repository secret; each scheduled
run uploads a fresh `ugc_monitor.db` artifact. The SQLite DB and the
cloned Stud UI kit (`_refs/`) are gitignored and never pushed.

## Sources

Stud UI Clean Roblox kit (`SKILL.md`, `references/design-tokens.md`,
`references/checklist.md`, `src/StudUI.luau`, `src/StudMotion.luau`,
`examples/06_MenuController.client.luau`) · Roblox Creator Docs catalog
domain reference · live catalog/games/thumbnails payloads (2026-12-25).

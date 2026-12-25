"""HTTP client for the Roblox catalog / games / thumbnails APIs.

Design rules from the spec, implemented for real:

* The whole monitor is built on ONE search call:
  ``GET /v2/search/items/details`` with ``MinPrice=0&MaxPrice=0``
  (free only — never ``PriceMax``, the old wrong parameter name),
  ``SalesTypeFilter=2`` (Collectibles/Limited only), ``SortType=3``
  (newest first), ``SortAggregation=0`` (past 12 hours), ``limit=120``.
  The API only accepts discrete limits ``10, 28, 30, 60, 120`` — anything
  else (e.g. 50 or 100) is rejected client-side with ``ValueError``.
* Rate-limit headers are read on every response
  (``x-ratelimit-limit/-remaining/-reset``). On HTTP 429 the client honors
  ``retry-after`` and falls back to capped exponential backoff. It never
  loops forever and never raises on 429 after exhausting retries — it
  raises :class:`RobloxAPIError`, which callers handle without crashing
  the poll cycle.
* Item details are fetched in ONE batch POST for new items only — never
  one GET per item, and never for the whole historical set. The POST
  endpoint requires an XSRF token handshake (403 + ``x-csrf-token``
  response header, then retry once with the header). Detail fetching is
  best-effort: the search payload already carries ``totalQuantity``,
  ``unitsAvailableForConsumption`` and ``collectibleItemId``.
* No cookies / account credentials are used anywhere.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

import httpx

CATALOG_BASE = "https://catalog.roblox.com"
GAMES_BASE = "https://games.roblox.com"
THUMBNAILS_BASE = "https://thumbnails.roblox.com"

ALLOWED_LIMITS = {10, 28, 30, 60, 120}
DEFAULT_USER_AGENT = "UGC-Monitor/1.0 (+https://github.com/) local event monitor"


class RobloxAPIError(RuntimeError):
    def __init__(self, status: int, message: str, payload: Any = None) -> None:
        super().__init__(f"Roblox API HTTP {status}: {message}")
        self.status = status
        self.payload = payload


@dataclass
class RateLimitInfo:
    limit_raw: Optional[str] = None
    remaining: Optional[int] = None
    reset: Optional[int] = None

    @classmethod
    def from_headers(cls, headers: httpx.Headers) -> "RateLimitInfo":
        def _int(name: str) -> Optional[int]:
            raw = headers.get(name)
            if raw is None:
                return None
            try:
                return int(raw)
            except ValueError:
                return None

        return cls(
            limit_raw=headers.get("x-ratelimit-limit"),
            remaining=_int("x-ratelimit-remaining"),
            reset=_int("x-ratelimit-reset"),
        )


class RobloxClient:
    """Synchronous client built on httpx (safe to call from a worker thread)."""

    def __init__(
        self,
        timeout: float = 20.0,
        max_retries: int = 4,
        backoff_base: float = 1.0,
        backoff_cap: float = 60.0,
        user_agent: str = DEFAULT_USER_AGENT,
        sleep: Callable[[float], None] = time.sleep,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        self._client = httpx.Client(
            timeout=timeout,
            headers={"User-Agent": user_agent},
            transport=transport,
            follow_redirects=True,
        )
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.backoff_cap = backoff_cap
        self._sleep = sleep
        self.last_rate_limit = RateLimitInfo()
        self._csrf_token: Optional[str] = None

    def close(self) -> None:
        self._client.close()

    # ------------------------------------------------------------------
    # low-level request with 429 handling
    # ------------------------------------------------------------------
    def _backoff_seconds(self, headers: httpx.Headers, attempt: int) -> float:
        retry_after = headers.get("retry-after")
        if retry_after is not None:
            try:
                return min(float(retry_after), self.backoff_cap)
            except ValueError:
                pass
        return min(self.backoff_base * (2 ** attempt), self.backoff_cap)

    def _request(
        self,
        method: str,
        url: str,
        params: Any = None,
        json_body: Any = None,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> tuple[Any, httpx.Headers]:
        """One logical request. Retries only on 429; raises RobloxAPIError
        on any other HTTP error or after exhausting 429 retries."""
        last_error: Optional[RobloxAPIError] = None
        for attempt in range(self.max_retries + 1):
            try:
                response = self._client.request(
                    method, url, params=params, json=json_body, headers=extra_headers
                )
            except httpx.HTTPError as exc:  # network-level failure: no retry storm
                raise RobloxAPIError(0, f"network error: {exc}") from exc
            self.last_rate_limit = RateLimitInfo.from_headers(response.headers)
            if response.status_code == 429 and attempt < self.max_retries:
                self._sleep(self._backoff_seconds(response.headers, attempt))
                continue
            if response.status_code >= 400:
                payload: Any = None
                try:
                    payload = response.json()
                except Exception:
                    payload = response.text[:500]
                raise RobloxAPIError(
                    response.status_code,
                    f"{method} {url} failed",
                    payload,
                )
            try:
                return response.json(), response.headers
            except Exception as exc:
                raise RobloxAPIError(
                    response.status_code, f"invalid JSON from {url}"
                ) from exc
        # only reached when the final attempt was also a 429
        raise RobloxAPIError(429, f"{method} {url} rate limited after retries") from last_error

    # ------------------------------------------------------------------
    # primary search (the one call the monitor is built on)
    # ------------------------------------------------------------------
    def search_free_limited(
        self, limit: int = 120, cursor: Optional[str] = None
    ) -> dict[str, Any]:
        if limit not in ALLOWED_LIMITS:
            raise ValueError(
                f"limit must be one of {sorted(ALLOWED_LIMITS)}, got {limit!r}"
            )
        params: dict[str, Any] = {
            "MinPrice": 0,
            "MaxPrice": 0,
            "SalesTypeFilter": 2,
            "SortType": 3,
            "SortAggregation": 0,
            "limit": limit,
        }
        if cursor:
            params["cursor"] = cursor
        data, _ = self._request(
            "GET", f"{CATALOG_BASE}/v2/search/items/details", params=params
        )
        return data if isinstance(data, dict) else {"data": []}

    def search_pages(
        self, max_pages: int = 2, limit: int = 120
    ) -> list[dict[str, Any]]:
        """Fetch up to ``max_pages`` pages, following ``nextPageCursor``
        while every other parameter stays identical."""
        items: list[dict[str, Any]] = []
        cursor: Optional[str] = None
        for _ in range(max(1, max_pages)):
            page = self.search_free_limited(limit=limit, cursor=cursor)
            batch = page.get("data") or []
            items.extend(batch)
            cursor = page.get("nextPageCursor") or None
            if not cursor or not batch:
                break
        return items

    # ------------------------------------------------------------------
    # batch item details (new items only; best-effort)
    # ------------------------------------------------------------------
    def fetch_item_details(self, item_ids: list[int]) -> list[dict[str, Any]]:
        """POST /v1/catalog/items/details with a bare ID list (per spec),
        batched at 50 IDs. Performs the XSRF handshake once:
        POST -> 403 with ``x-csrf-token`` header -> retry with the header.
        Raises RobloxAPIError on failure; callers treat details as optional
        enrichment because search already returns the stock fields."""
        results: list[dict[str, Any]] = []
        for start in range(0, len(item_ids), 50):
            chunk = [int(i) for i in item_ids[start : start + 50]]
            payload = self._post_details_chunk(chunk)
            if isinstance(payload, list):
                results.extend(payload)
            elif isinstance(payload, dict) and isinstance(payload.get("data"), list):
                results.extend(payload["data"])
            elif isinstance(payload, dict):
                results.append(payload)
        return results

    def _post_details_chunk(self, chunk: list[int]) -> Any:
        url = f"{CATALOG_BASE}/v1/catalog/items/details"
        headers = {"Content-Type": "application/json"}
        if self._csrf_token:
            headers["X-CSRF-TOKEN"] = self._csrf_token
        try:
            return self._request("POST", url, json_body=chunk, extra_headers=headers)[0]
        except RobloxAPIError as exc:
            # The 429-aware _request raises a generic error; inspect whether
            # this was the XSRF challenge by retrying the handshake properly:
            # _request consumed the 403 body, so re-issue one raw probe.
            token = self._probe_csrf_token(url, chunk)
            if token:
                self._csrf_token = token
                return self._request(
                    "POST",
                    url,
                    json_body=chunk,
                    extra_headers={**headers, "X-CSRF-TOKEN": token},
                )[0]
            raise

    def _probe_csrf_token(self, url: str, chunk: list[int]) -> Optional[str]:
        try:
            response = self._client.post(url, json=chunk)
        except httpx.HTTPError:
            return None
        self.last_rate_limit = RateLimitInfo.from_headers(response.headers)
        return response.headers.get("x-csrf-token")

    # ------------------------------------------------------------------
    # single-item GET details (Fix 1 step 2 — resolver fallback)
    # ------------------------------------------------------------------
    def fetch_item_place_details(self, item_id: int) -> dict[str, Any]:
        """GET /v1/catalog/items/{id}/details?itemType=Asset (single-item GET).

        Deliberately NOT the batch POST (XSRF + 400 Invalid count, verified
        live). Returns the raw payload dict ({} on unexpected shapes);
        callers extract place/universe IDs tolerantly because the live
        payload currently carries neither — the path stays wired for when
        the API includes them. Rate limit observed live: 7/min bucket,
        so callers must cap calls per poll cycle.
        """
        data, _ = self._request(
            "GET",
            f"{CATALOG_BASE}/v1/catalog/items/{int(item_id)}/details",
            params={"itemType": "Asset"},
        )
        return data if isinstance(data, dict) else {}

    def search_by_creator(
        self, creator_id: int, creator_type: int = 2, limit: int = 120
    ) -> list[dict[str, Any]]:
        """Creator-scoped search (Fix 1 step 3, games bridge source).

        GET /v2/search/items/details?CreatorTargetId=..&CreatorType=2&limit=120
        Verified live: returns exactly that creator's items. Place IDs are
        read per item by the caller when present.
        """
        if limit not in ALLOWED_LIMITS:
            raise ValueError(
                f"limit must be one of {sorted(ALLOWED_LIMITS)}, got {limit!r}"
            )
        params: dict[str, Any] = {
            "CreatorTargetId": int(creator_id),
            "CreatorType": int(creator_type),
            "limit": limit,
        }
        data, _ = self._request(
            "GET", f"{CATALOG_BASE}/v2/search/items/details", params=params
        )
        if isinstance(data, dict):
            return data.get("data") or []
        return []

    # ------------------------------------------------------------------
    # thumbnails
    # ------------------------------------------------------------------
    def fetch_thumbnails(self, asset_ids: list[int]) -> dict[int, str]:
        """Return {assetId: imageUrl} for assets whose thumbnail completed."""
        out: dict[int, str] = {}
        deduped = list(dict.fromkeys(int(i) for i in asset_ids))
        for start in range(0, len(deduped), 100):
            chunk = deduped[start : start + 100]
            params = {
                "assetIds": ",".join(str(i) for i in chunk),
                "size": "150x150",
                "format": "Png",
                "isOnlyVerified": "false",
            }
            data, _ = self._request(
                "GET", f"{THUMBNAILS_BASE}/v1/assets", params=params
            )
            for entry in (data or {}).get("data") or []:
                if entry.get("state") == "Completed" and entry.get("imageUrl"):
                    out[int(entry["targetId"])] = entry["imageUrl"]
        return out

    # ------------------------------------------------------------------
    # games metadata (the catalog <-> experience bridge)
    # ------------------------------------------------------------------
    def fetch_universe_metadata(
        self, universe_ids: list[int]
    ) -> dict[int, dict[str, Any]]:
        """GET /v1/games?universeIds=... -> {universeId: raw universe dict}.

        The raw dicts carry ``isOfficiallyLicensed`` /
        ``isCommunityLicensed`` — the automated brand signal — plus
        ``name``, ``description``, ``creator``, ``playing``, ``visits``
        and ``canonicalUrlPath``.
        """
        out: dict[int, dict[str, Any]] = {}
        deduped = list(dict.fromkeys(int(i) for i in universe_ids))
        if not deduped:
            return out
        params = [("universeIds", str(i)) for i in deduped]
        data, _ = self._request("GET", f"{GAMES_BASE}/v1/games", params=params)
        for entry in (data or {}).get("data") or []:
            uid = entry.get("id")
            if uid is not None:
                out[int(uid)] = entry
        return out

    def resolve_place_universes(self, place_ids: list[int]) -> dict[int, int]:
        """Map placeId -> universeId via games/multiget-place-details.

        The v2 catalog search payload does not include ``rootPlaceId`` for
        most items (verified live), so in practice this bridge is fed from
        item details / watchlist seeds that do carry a place ID.
        """
        out: dict[int, int] = {}
        deduped = list(dict.fromkeys(int(i) for i in place_ids))
        if not deduped:
            return out
        params = [("placeIds", str(i)) for i in deduped]
        data, _ = self._request(
            "GET", f"{GAMES_BASE}/v1/games/multiget-place-details", params=params
        )
        for entry in (data or {}).get("data") or []:
            place_id, universe_id = entry.get("placeId"), entry.get("universeId")
            if place_id is not None and universe_id is not None:
                out[int(place_id)] = int(universe_id)
        return out

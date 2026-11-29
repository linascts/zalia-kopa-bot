"""Read-only client for the Guesty Open API.

Two Guesty limits shape this module:

* Each client ID may create only 5 access tokens per 24 hours, and a token
  lives 24 hours. We therefore cache the token on disk and reuse it, refresh it
  about an hour before it expires, and refuse to request a fourth token inside
  24 hours so a bug can never lock the account out.
* The account shares 15 requests/second, 120/minute and 5,000/hour across all
  tokens (the website uses the same pool). On HTTP 429 we wait for Retry-After
  and try again a few times.

This client only issues GET requests against Guesty data. It never changes
anything in Guesty.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

import httpx

TOKEN_URL = "https://open-api.guesty.com/oauth2/token"
API_BASE = "https://open-api.guesty.com/v1"

REFRESH_MARGIN_SECONDS = 60 * 60  # refresh one hour before expiry
MAX_TOKENS_PER_DAY = 3  # Guesty allows 5; keep two spare for manual use
DAY = 24 * 60 * 60
PAGE_SIZE = 100


class TokenBudgetExceeded(RuntimeError):
    """Raised instead of asking Guesty for a token we can't afford."""


@dataclass
class TokenCache:
    path: Path

    def load(self) -> dict[str, Any]:
        try:
            return json.loads(self.path.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)


class GuestyClient:
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        token_cache_path: Path,
        *,
        http: httpx.Client | None = None,
        clock=time.time,
        sleep=time.sleep,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._cache = TokenCache(token_cache_path)
        self._http = http or httpx.Client(timeout=30)
        self._clock = clock
        self._sleep = sleep

    # ---- authentication -------------------------------------------------

    def access_token(self) -> str:
        data = self._cache.load()
        now = self._clock()
        token = data.get("access_token")
        if token and data.get("expires_at", 0) - REFRESH_MARGIN_SECONDS > now:
            return token

        recent = [t for t in data.get("issued_at", []) if now - t < DAY]
        if len(recent) >= MAX_TOKENS_PER_DAY:
            # Still usable? Prefer an almost-expired token over a lockout.
            if token and data.get("expires_at", 0) > now + 60:
                return token
            raise TokenBudgetExceeded(
                f"Already requested {len(recent)} Guesty tokens in the last 24h; "
                "refusing to request another. Check for a bug or a deleted token cache."
            )

        resp = self._http.post(
            TOKEN_URL,
            data={
                "grant_type": "client_credentials",
                "scope": "open-api",
                "client_id": self._client_id,
                "client_secret": self._client_secret,
            },
            headers={"Accept": "application/json"},
        )
        resp.raise_for_status()
        body = resp.json()
        new = {
            "access_token": body["access_token"],
            "expires_at": now + int(body.get("expires_in", DAY)),
            "issued_at": recent + [now],
        }
        self._cache.save(new)
        return new["access_token"]

    # ---- requests -------------------------------------------------------

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        for attempt in range(5):
            resp = self._http.get(
                f"{API_BASE}{path}",
                params=params,
                headers={
                    "Authorization": f"Bearer {self.access_token()}",
                    "Accept": "application/json",
                },
            )
            if resp.status_code == 429:
                wait = float(resp.headers.get("Retry-After", 2 ** attempt))
                self._sleep(min(wait, 60))
                continue
            resp.raise_for_status()
            return resp.json()
        resp.raise_for_status()
        raise RuntimeError("Guesty kept answering 429 Too Many Requests")

    def _paged(self, path: str, params: dict[str, Any]) -> Iterator[dict[str, Any]]:
        skip = 0
        while True:
            body = self.get(path, {**params, "limit": PAGE_SIZE, "skip": skip})
            results = body.get("results", [])
            yield from results
            skip += len(results)
            if not results or skip >= body.get("count", skip):
                return

    # ---- data -----------------------------------------------------------

    def listings(self) -> list[dict[str, Any]]:
        fields = "_id nickname title address.city timezone defaultCheckInTime defaultCheckOutTime active"
        return list(self._paged("/listings", {"fields": fields}))

    def reservations_between(self, field: str, start: str, end: str) -> list[dict[str, Any]]:
        """Reservations whose `field` ("checkIn" or "checkOut") falls in [start, end].

        start/end are ISO dates (YYYY-MM-DD).
        """
        fields = (
            "_id listingId status confirmationCode checkIn checkOut "
            "checkInDateLocalized checkOutDateLocalized plannedArrival plannedDeparture "
            "guestsCount source"
        )
        filters = [{"field": field, "operator": "$between", "from": start, "to": end}]
        return list(
            self._paged(
                "/reservations",
                {"fields": fields, "filters": json.dumps(filters), "sort": field},
            )
        )

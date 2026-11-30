"""Dispatch API v2 client (sites, workers and shift postings). Read-only.

Two things make this API awkward:

  * OAuth 2.0 client-credentials tokens that expire after `expires_in`
    seconds (300 in practice). A full ingestion can outlive a token, so the
    client renews it shortly before it expires, and if a request still comes
    back 401 "invalid_token" (clock skew, server restart) it renews once and
    repeats that request.
  * Cursor pagination with a silent page cap: asking for limit=50 returns 20
    items. We therefore follow `next_cursor` until it is empty and never infer
    "last page" from a short page.

Rate limiting (429) is handled by the shared retry helper. Every call here is
a read, so every call may be retried.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Iterator

import httpx

from app.clients.http import Sleep, raise_for_status, send

SYSTEM = "dispatch"

# Renew the token this many seconds before it expires, so a request never
# leaves with a token that dies in flight.
TOKEN_RENEWAL_MARGIN = 30.0

# Largest page the API accepts (documented as 1 to 50).
PAGE_LIMIT = 50


class DispatchClient:
    def __init__(
        self,
        base_url: str,
        client_id: str,
        client_secret: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Sleep = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        timeout: float = 30.0,
    ):
        self._http = httpx.Client(base_url=base_url, transport=transport, timeout=timeout)
        self._client_id = client_id
        self._client_secret = client_secret
        self._sleep = sleep
        self._clock = clock  # injectable so tests can move time forward
        self._token: str | None = None
        self._token_expires_at = 0.0

    @classmethod
    def from_settings(cls, settings) -> "DispatchClient":
        return cls(settings.dispatch_url, settings.dispatch_client_id,
                   settings.dispatch_client_secret)

    # --- authentication ------------------------------------------------------

    def _access_token(self, *, force_renew: bool = False) -> str:
        """Current bearer token, fetching a new one when needed."""
        if (not force_renew and self._token is not None
                and self._clock() < self._token_expires_at - TOKEN_RENEWAL_MARGIN):
            return self._token

        response = send(
            self._http, SYSTEM, "POST", "/oauth/token",
            data={
                "grant_type": "client_credentials",
                "client_id": self._client_id,
                "client_secret": self._client_secret,
            },
            sleep=self._sleep,
        )
        raise_for_status(SYSTEM, response)
        body = response.json()
        self._token = body["access_token"]
        self._token_expires_at = self._clock() + float(body.get("expires_in", 0))
        return self._token

    def _get(self, path: str, params: dict | None = None) -> Any:
        """Authenticated GET. Renews the token once on 401 invalid_token."""
        for attempt in (1, 2):
            token = self._access_token(force_renew=attempt == 2)
            response = send(self._http, SYSTEM, "GET", path, params=params,
                            headers={"Authorization": f"Bearer {token}"},
                            sleep=self._sleep)
            if response.status_code == 401 and attempt == 1 and _is_invalid_token(response):
                continue  # token died early: renew and repeat once
            raise_for_status(SYSTEM, response)
            return response.json()
        raise AssertionError("unreachable")

    # --- pagination ----------------------------------------------------------

    def _paginate(self, path: str, params: dict | None = None) -> Iterator[dict]:
        """Yield every item across pages by following next_cursor."""
        cursor: str | None = None
        seen_cursors: set[str] = set()
        while True:
            query = {**(params or {}), "limit": PAGE_LIMIT}
            if cursor:
                query["cursor"] = cursor
            body = self._get(path, query)
            yield from body.get("data", [])
            cursor = body.get("next_cursor")
            if not cursor:
                return
            # Defensive: a server bug that repeats a cursor would loop forever.
            if cursor in seen_cursors:
                raise RuntimeError(f"dispatch returned cursor {cursor!r} twice for {path}")
            seen_cursors.add(cursor)

    # --- endpoints -----------------------------------------------------------

    def sites(self) -> list[dict]:
        """All sites, including inactive ones (site_id, name, timezone, active)."""
        return list(self._paginate("/v2/sites"))

    def workers(self) -> list[dict]:
        """Everyone with a dispatch login (worker_id, display_name, hr_employee_no, ...)."""
        return list(self._paginate("/v2/workers"))

    def worker(self, worker_id: str) -> dict:
        return self._get(f"/v2/workers/{worker_id}")

    def postings(
        self,
        *,
        updated_since: str | None = None,
        site_id: str | None = None,
        status: str | None = None,
    ) -> list[dict]:
        """Shift postings with their full event history.

        updated_since: ISO 8601 UTC timestamp, for incremental refreshes.
        """
        params = {k: v for k, v in
                  {"updated_since": updated_since, "site_id": site_id, "status": status}.items()
                  if v is not None}
        return list(self._paginate("/v2/postings", params))

    def posting(self, posting_id: str) -> dict:
        return self._get(f"/v2/postings/{posting_id}")


def _is_invalid_token(response: httpx.Response) -> bool:
    try:
        return response.json().get("error") == "invalid_token"
    except ValueError:
        return False

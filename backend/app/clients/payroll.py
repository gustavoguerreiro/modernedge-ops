"""Payroll Absence API client (system of record for absences).

Reads are retried freely. Writes are not, because of what probing showed
(docs/decisions_log.md, D-003):

  * payroll does NOT deduplicate: two identical POSTs create two submissions
  * a POST answered with 429 was never stored, so it is safe to repeat
  * a POST answered with 503 was usually stored anyway (6 of 8 in one test),
    so repeating it would create a duplicate
  * a dropped connection leaves the same doubt as a 503

So create_absence() retries only 429. On a 503 or a lost connection it raises
PayrollWriteUncertain, and the caller (the payroll writer) must look the
absence up before deciding whether to try again. Keeping that decision out of
this client keeps the client honest: it never claims to know what it does not.

Payroll also accepts weekend dates and unknown employee IDs (the latter end
up REJECTED with reason EMPLOYEE_NOT_FOUND after batch processing), so
validating an absence before writing it is the caller's job too.
"""

from __future__ import annotations

import time
from typing import Any

import httpx

from app.clients.http import (
    ApiError,
    RetryPolicy,
    Sleep,
    raise_for_status,
    send,
)

SYSTEM = "payroll"

# Writes: repeat only when payroll certainly did not store the request.
WRITE_POLICY = RetryPolicy(
    retry_statuses=frozenset({429}),
    retry_transport_errors=False,
)


class PayrollValidationError(ApiError):
    """Payroll refused the absence (HTTP 422). Nothing was stored.

    `error_code` is payroll's code, e.g. INVALID_DATE, PERIOD_CLOSED,
    INVALID_CODE, INVALID_HOURS, or "SCHEMA" for a malformed body.
    """

    def __init__(self, error_code: str, *args):
        self.error_code = error_code
        super().__init__(*args)


class PayrollWriteUncertain(Exception):
    """The absence MAY have been stored. Look it up before trying again."""

    def __init__(self, payload: dict, cause: str):
        self.payload = payload
        self.cause = cause
        super().__init__(f"payroll write outcome unknown ({cause}) for {payload}")


class PayrollClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Sleep = time.sleep,
        timeout: float = 30.0,
    ):
        self._http = httpx.Client(
            base_url=base_url,
            headers={"X-API-Key": api_key},
            transport=transport,
            timeout=timeout,
        )
        self._sleep = sleep

    @classmethod
    def from_settings(cls, settings) -> "PayrollClient":
        return cls(settings.payroll_url, settings.payroll_api_key)

    # --- reads ---------------------------------------------------------------

    def _get(self, path: str, params: dict | None = None) -> Any:
        response = send(self._http, SYSTEM, "GET", path, params=params, sleep=self._sleep)
        raise_for_status(SYSTEM, response)
        return response.json()

    def _paginate(self, path: str, key: str, params: dict | None = None) -> list[dict]:
        """Collect every page of a page/page_size listing.

        The server silently caps page_size (employees: 25 even when asked
        for more), so we never assume a page size: we keep asking for the
        next page until we hold `total` items or a page comes back empty.
        """
        items: list[dict] = []
        page = 1
        while True:
            body = self._get(path, {**(params or {}), "page": page, "page_size": 50})
            batch = body.get(key, [])
            items.extend(batch)
            if not batch or len(items) >= body.get("total", 0):
                return items
            page += 1

    def health(self) -> dict:
        return self._get("/v1/health")

    def codes(self) -> list[dict]:
        """Absence codes payroll accepts, with `paid` and `union_only` flags."""
        return self._get("/v1/codes")["codes"]

    def list_employees(self) -> list[dict]:
        """Employees as payroll holds them: integer employee_id, name, status."""
        return self._paginate("/v1/employees", "employees")

    def list_absences(
        self,
        *,
        employee_id: int | None = None,
        date: str | None = None,
        status: str | None = None,
    ) -> list[dict]:
        """Submissions, optionally filtered. Includes VOIDED and REJECTED ones."""
        params = {k: v for k, v in
                  {"employee_id": employee_id, "date": date, "status": status}.items()
                  if v is not None}
        return self._paginate("/v1/absences", "absences", params)

    def get_absence(self, submission_id: str) -> dict:
        """One submission with its current status.

        Statuses seen: RECEIVED (accepted, not yet processed), POSTED,
        REJECTED (with a `reason`) and VOIDED.
        """
        return self._get(f"/v1/absences/{submission_id}")

    # --- writes --------------------------------------------------------------

    def create_absence(
        self,
        *,
        employee_id: int,
        date: str,
        code: str,
        hours: float,
        note: str | None = None,
    ) -> dict:
        """Submit one absence. Returns {"submission_id", "status"}.

        Raises:
            PayrollValidationError: payroll refused it; nothing was stored.
            PayrollWriteUncertain: 503 or lost connection; it may be stored.
            RetriesExhausted: still rate limited after every retry; not stored.
        """
        payload = {"employee_id": employee_id, "date": date, "code": code, "hours": hours}
        if note is not None:
            payload["note"] = note

        try:
            response = send(self._http, SYSTEM, "POST", "/v1/absences",
                            json=payload, policy=WRITE_POLICY, sleep=self._sleep)
        except httpx.TransportError as exc:
            raise PayrollWriteUncertain(payload, f"connection error: {exc!r}") from exc

        if response.status_code == 202:
            return response.json()
        if response.status_code == 422:
            raise PayrollValidationError(
                _error_code(response), SYSTEM, "POST", "/v1/absences", 422, response.text)
        if response.status_code >= 500:
            raise PayrollWriteUncertain(payload, f"HTTP {response.status_code}")
        raise_for_status(SYSTEM, response)  # any other error, e.g. 401
        return response.json()

    def void_absence(self, submission_id: str) -> dict:
        """Void a submission so it no longer counts in payroll.

        Voiding twice leaves the same end state, so the request is safe to
        repeat and uses the normal retry policy.
        """
        response = send(self._http, SYSTEM, "DELETE", f"/v1/absences/{submission_id}",
                        sleep=self._sleep)
        raise_for_status(SYSTEM, response)
        return response.json()


def _error_code(response: httpx.Response) -> str:
    """Extract payroll's error code from a 422 body.

    Two shapes were observed: {"detail": {"error": "INVALID_CODE", ...}} for
    business rules, and {"detail": [ ... ]} for a body that fails the schema
    (e.g. a string employee_id).
    """
    try:
        detail = response.json().get("detail")
    except ValueError:
        return "UNKNOWN"
    if isinstance(detail, dict):
        return detail.get("error", "UNKNOWN")
    return "SCHEMA"

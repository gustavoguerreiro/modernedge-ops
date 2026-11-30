"""Finance ERP reporting API client. Read-only.

Reference data (entities, customers, sites) is plain JSON. Transactional data
(invoices, receivables, general ledger) exists only as reports, which run as
asynchronous jobs:

    submit (POST /reports) -> poll status -> download the file

A job can end FAILED for reasons unrelated to the request (an Oracle
"snapshot too old" error, roughly 1 in 3 jobs while probing). The API docs say
to submit the report again, so run_report() resubmits up to a limit.

The report file is returned exactly as the ERP prints it (CSV with banner
lines, pipe-delimited, or fixed-width). Parsing those layouts is the job of
the ingestion parsers, not of this client.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from app.clients.http import Sleep, raise_for_status, send

logger = logging.getLogger(__name__)

SYSTEM = "finance"

# Largest page /customers accepts.
CUSTOMER_PAGE_LIMIT = 100


class ReportFailed(Exception):
    """A report did not complete after every allowed submission."""


class FinanceClient:
    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Sleep = time.sleep,
        timeout: float = 30.0,
        poll_interval: float = 1.0,
        max_polls: int = 120,
        max_submissions: int = 5,
    ):
        self._http = httpx.Client(
            base_url=base_url,
            auth=(username, password),  # HTTP Basic, sent on every request
            transport=transport,
            timeout=timeout,
        )
        self._sleep = sleep
        self._poll_interval = poll_interval  # seconds between status checks
        self._max_polls = max_polls  # status checks per job before giving up on it
        self._max_submissions = max_submissions  # jobs per report before giving up

    @classmethod
    def from_settings(cls, settings) -> "FinanceClient":
        return cls(settings.finance_url, settings.finance_username, settings.finance_password)

    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        # Every finance call is safe to repeat: reads, or a report submission
        # whose duplicate would only create an extra, harmless job.
        response = send(self._http, SYSTEM, method, path, sleep=self._sleep, **kwargs)
        raise_for_status(SYSTEM, response)
        return response

    def _get(self, path: str, params: dict | None = None) -> Any:
        return self._request("GET", path, params=params).json()

    # --- reference data ------------------------------------------------------

    def entities(self) -> list[dict]:
        """Legal entities (entity_code, name)."""
        return self._get("/api/v1/entities")["items"]

    def customers(self, entity_code: str | None = None) -> list[dict]:
        """Customer master across pages (offset/limit, until `total`)."""
        items: list[dict] = []
        while True:
            params = {"offset": len(items), "limit": CUSTOMER_PAGE_LIMIT}
            if entity_code:
                params["entity_code"] = entity_code
            body = self._get("/api/v1/customers", params)
            batch = body.get("items", [])
            items.extend(batch)
            if not batch or len(items) >= body.get("total", 0):
                return items

    def sites(self) -> list[dict]:
        """Finance site names and the ledger department each maps to."""
        return self._get("/api/v1/sites")["items"]

    # --- reports -------------------------------------------------------------

    def run_report(self, report_code: str, entity_code: str, period: str) -> str:
        """Run one report to completion and return the file's text.

        report_code: INV_REG (invoice register), AR_OPEN (open receivables)
                     or GL_LABOR (labor cost detail).
        period:      YYYY-MM.
        """
        request = {"report_code": report_code, "entity_code": entity_code, "period": period}
        last_error = "no attempt made"
        for submission in range(1, self._max_submissions + 1):
            job_id = self._request("POST", "/api/v1/reports", json=request).json()["job_id"]
            job = self._wait_for(job_id)

            if job["status"] == "COMPLETE":
                return self._request("GET", job["file_url"]).text

            last_error = job.get("error") or job["status"]
            logger.warning("finance report %s/%s/%s job %s ended %s (%s), submission %d of %d",
                           report_code, entity_code, period, job_id, job["status"],
                           last_error, submission, self._max_submissions)

        raise ReportFailed(f"{report_code} {entity_code} {period}: {last_error}")

    def _wait_for(self, job_id: str) -> dict:
        """Poll a job until it is COMPLETE or FAILED, or the poll budget runs out."""
        for _ in range(self._max_polls):
            job = self._get(f"/api/v1/reports/{job_id}")
            if job["status"] in ("COMPLETE", "FAILED"):
                return job
            self._sleep(self._poll_interval)  # QUEUED or RUNNING
        # Treated like a failed job: the caller submits the report again.
        return {"job_id": job_id, "status": "TIMED_OUT",
                "error": f"still running after {self._max_polls} polls"}

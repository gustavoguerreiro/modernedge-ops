"""Shared HTTP plumbing for the client systems: retries with backoff.

Every client system fails in its own way. Behaviour observed while probing the
mock systems (see docs/decisions_log.md):

  * payroll answers 429 (with a Retry-After header) when called quickly, and
    503 "processing window" at random
  * dispatch answers 429 when called quickly
  * finance report jobs fail at random and must be resubmitted (handled in
    finance.py, since that failure is in the job, not in the HTTP call)

This module handles the generic part: repeating a request that is SAFE to
repeat. Whether a request is safe to repeat is the caller's decision, made by
choosing a RetryPolicy. A GET is always safe; a payroll POST is not (see
payroll.py), which is why there is no single global retry rule.
"""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass
from typing import Callable

import httpx

logger = logging.getLogger(__name__)

# Type of the function used to wait between attempts. Tests pass a fake one so
# they run instantly; production uses time.sleep.
Sleep = Callable[[float], None]


class ApiError(Exception):
    """A client system answered with an error status we do not retry."""

    def __init__(self, system: str, method: str, url: str, status: int, body: str):
        self.system = system
        self.method = method
        self.url = url
        self.status = status
        self.body = body
        super().__init__(f"{system} {method} {url} -> HTTP {status}: {body[:300]}")


class RetriesExhausted(ApiError):
    """Still answering with a retryable status after every allowed attempt."""


@dataclass(frozen=True)
class RetryPolicy:
    """Which failures to retry, how many times, and how long to wait.

    max_attempts counts the first try: 6 means 1 try + up to 5 retries.
    """

    max_attempts: int = 6
    # 429 = rate limited; 5xx = server-side trouble. 4xx other than 429 mean
    # the request itself is wrong, so repeating it cannot help.
    retry_statuses: frozenset[int] = frozenset({429, 500, 502, 503, 504})
    # Connection refused/reset or timeout. Only safe when the request is
    # idempotent: the server may have processed it before the connection died.
    retry_transport_errors: bool = True
    base_delay: float = 0.5  # seconds before the first retry
    max_delay: float = 30.0  # cap for any single wait

    def delay(self, attempt: int, response: httpx.Response | None) -> float:
        """Seconds to wait before attempt number `attempt + 1`.

        The server's Retry-After header wins when present, because the server
        knows when it will accept us again. Otherwise exponential backoff
        (0.5s, 1s, 2s, 4s, ...) plus up to 25% random jitter, so that parallel
        callers do not all retry at the same instant.
        """
        if response is not None:
            retry_after = response.headers.get("retry-after")
            if retry_after is not None:
                try:
                    return min(float(retry_after), self.max_delay)
                except ValueError:
                    pass  # an HTTP-date form; fall back to backoff
        backoff = min(self.base_delay * 2 ** (attempt - 1), self.max_delay)
        return backoff + random.uniform(0, backoff * 0.25)


# Default for reads: retry everything transient.
READ_POLICY = RetryPolicy()


def send(
    client: httpx.Client,
    system: str,
    method: str,
    url: str,
    *,
    policy: RetryPolicy = READ_POLICY,
    sleep: Sleep = time.sleep,
    **kwargs,
) -> httpx.Response:
    """Send one request, repeating it as `policy` allows.

    Returns the first response whose status is not retryable, which may still
    be an error (e.g. 401 or 422): the caller decides what that means.
    Raises RetriesExhausted if the last attempt still got a retryable status,
    and re-raises the transport error if the connection kept failing.
    """
    for attempt in range(1, policy.max_attempts + 1):
        is_last = attempt == policy.max_attempts
        try:
            response = client.request(method, url, **kwargs)
        except httpx.TransportError as exc:
            if not policy.retry_transport_errors or is_last:
                raise
            wait = policy.delay(attempt, None)
            logger.warning("%s %s %s: %r, retry %d in %.1fs",
                           system, method, url, exc, attempt, wait)
            sleep(wait)
            continue

        if response.status_code not in policy.retry_statuses:
            return response
        if is_last:
            raise RetriesExhausted(system, method, url, response.status_code, response.text)

        wait = policy.delay(attempt, response)
        logger.info("%s %s %s: HTTP %d, retry %d in %.1fs",
                    system, method, url, response.status_code, attempt, wait)
        sleep(wait)

    # Unreachable: the loop either returns or raises on its last attempt.
    raise AssertionError("retry loop exited without a result")


def raise_for_status(system: str, response: httpx.Response) -> None:
    """Turn any 4xx/5xx response into an ApiError carrying the body."""
    if response.status_code >= 400:
        request = response.request
        raise ApiError(system, request.method, str(request.url),
                       response.status_code, response.text)

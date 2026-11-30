"""Test doubles shared by the client tests.

ScriptedServer plays the part of a client system: each incoming request is
answered by the next handler in its script, and every request is recorded so a
test can assert exactly what was sent (and how many times).
"""

from __future__ import annotations

import json
from typing import Callable

import httpx

Handler = Callable[[httpx.Request], httpx.Response]


def reply(status: int, body: object = None, headers: dict | None = None) -> Handler:
    """A handler that always answers with this status and JSON body."""

    def handler(_request: httpx.Request) -> httpx.Response:
        content = b"" if body is None else (
            body.encode() if isinstance(body, str) else json.dumps(body).encode()
        )
        return httpx.Response(status, content=content, headers=headers or {})

    return handler


class ScriptedServer:
    """Answers requests from a fixed script, in order."""

    def __init__(self, *script: Handler):
        self.script = list(script)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self.script:
            raise AssertionError(f"unexpected extra request: {request.method} {request.url}")
        return self.script.pop(0)(request)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


class FakeSleep:
    """Records requested waits instead of waiting, so tests run instantly."""

    def __init__(self):
        self.waits: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)

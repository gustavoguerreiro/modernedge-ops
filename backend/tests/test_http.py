"""Retry helper: what is retried, how long it waits, and when it gives up."""

import httpx
import pytest

from app.clients.http import RetriesExhausted, RetryPolicy, send
from tests.fakes import FakeSleep, ScriptedServer, reply


def make_client(server: ScriptedServer) -> httpx.Client:
    return httpx.Client(base_url="http://test", transport=server.transport)


def test_retries_rate_limit_and_honours_retry_after():
    server = ScriptedServer(reply(429, headers={"Retry-After": "2"}), reply(200, {"ok": True}))
    sleep = FakeSleep()

    response = send(make_client(server), "test", "GET", "/x", sleep=sleep)

    assert response.status_code == 200
    assert len(server.requests) == 2
    assert sleep.waits == [2.0]  # waited exactly what the server asked


def test_backs_off_exponentially_without_retry_after():
    server = ScriptedServer(reply(503), reply(503), reply(200))
    sleep = FakeSleep()

    send(make_client(server), "test", "GET", "/x", sleep=sleep)

    # 0.5s then 1s, each plus up to 25% jitter
    assert 0.5 <= sleep.waits[0] <= 0.625
    assert 1.0 <= sleep.waits[1] <= 1.25


def test_does_not_retry_client_errors():
    server = ScriptedServer(reply(422, {"error": "INVALID_CODE"}))

    response = send(make_client(server), "test", "POST", "/x", sleep=FakeSleep())

    assert response.status_code == 422  # returned to the caller, not retried
    assert len(server.requests) == 1


def test_gives_up_after_max_attempts():
    server = ScriptedServer(*[reply(503)] * 3)
    policy = RetryPolicy(max_attempts=3)

    with pytest.raises(RetriesExhausted) as err:
        send(make_client(server), "test", "GET", "/x", policy=policy, sleep=FakeSleep())

    assert err.value.status == 503
    assert len(server.requests) == 3


def test_policy_can_exclude_a_status():
    # A write policy that only retries 429 must hand a 503 straight back.
    server = ScriptedServer(reply(503))
    policy = RetryPolicy(retry_statuses=frozenset({429}))

    response = send(make_client(server), "test", "POST", "/x", policy=policy, sleep=FakeSleep())

    assert response.status_code == 503
    assert len(server.requests) == 1


def test_transport_errors_are_retried_only_when_allowed():
    def broken(request):
        raise httpx.ConnectError("connection refused", request=request)

    # Allowed (reads): retried, then succeeds.
    server = ScriptedServer(broken, reply(200))
    assert send(make_client(server), "test", "GET", "/x", sleep=FakeSleep()).status_code == 200

    # Not allowed (unsafe writes): raised immediately.
    server = ScriptedServer(broken)
    policy = RetryPolicy(retry_transport_errors=False)
    with pytest.raises(httpx.ConnectError):
        send(make_client(server), "test", "POST", "/x", policy=policy, sleep=FakeSleep())
    assert len(server.requests) == 1

"""Dispatch client: OAuth token lifecycle and cursor pagination."""

import pytest

from app.clients.http import ApiError
from app.clients.dispatch import DispatchClient
from tests.fakes import FakeSleep, ScriptedServer, reply


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def token(value: str, expires_in: int = 300):
    return reply(200, {"access_token": value, "token_type": "Bearer", "expires_in": expires_in})


def make(server: ScriptedServer, clock: FakeClock | None = None) -> DispatchClient:
    return DispatchClient("http://dispatch", "id", "secret", transport=server.transport,
                          sleep=FakeSleep(), clock=clock or FakeClock())


def test_fetches_token_with_client_credentials_and_reuses_it():
    server = ScriptedServer(token("t1"), reply(200, {"data": []}), reply(200, {"data": []}))
    client = make(server)

    client.sites()
    client.workers()

    token_request = server.requests[0]
    assert token_request.url.path == "/oauth/token"
    assert b"grant_type=client_credentials" in token_request.content
    # one token, used for both calls
    assert [r.headers.get("Authorization") for r in server.requests[1:]] == ["Bearer t1"] * 2


def test_renews_token_before_it_expires():
    clock = FakeClock()
    server = ScriptedServer(token("t1"), reply(200, {"data": []}),
                            token("t2"), reply(200, {"data": []}))
    client = make(server, clock)

    client.sites()
    clock.now += 280  # inside the 30s renewal margin of a 300s token
    client.sites()

    assert server.requests[3].headers["Authorization"] == "Bearer t2"


def test_renews_once_on_invalid_token_and_repeats_request():
    expired = reply(401, {"error": "invalid_token"})
    server = ScriptedServer(token("t1"), expired, token("t2"), reply(200, {"data": [{"site_id": "S"}]}))

    assert make(server).sites() == [{"site_id": "S"}]
    assert server.requests[3].headers["Authorization"] == "Bearer t2"


def test_gives_up_when_renewed_token_is_also_rejected():
    expired = reply(401, {"error": "invalid_token"})
    server = ScriptedServer(token("t1"), expired, token("t2"), expired)

    with pytest.raises(ApiError) as err:
        make(server).sites()
    assert err.value.status == 401


def test_follows_cursor_until_empty_even_with_short_pages():
    server = ScriptedServer(
        token("t1"),
        reply(200, {"data": [{"posting_id": "P1"}, {"posting_id": "P2"}], "next_cursor": "c1"}),
        reply(200, {"data": [{"posting_id": "P3"}], "next_cursor": "c2"}),
        reply(200, {"data": [], "next_cursor": None}),
    )

    postings = make(server).postings(status="FILLED")

    assert [p["posting_id"] for p in postings] == ["P1", "P2", "P3"]
    assert server.requests[2].url.params["cursor"] == "c1"
    assert server.requests[1].url.params["status"] == "FILLED"


def test_stops_if_server_repeats_a_cursor():
    page = reply(200, {"data": [{"posting_id": "P1"}], "next_cursor": "same"})
    server = ScriptedServer(token("t1"), page, page)

    with pytest.raises(RuntimeError, match="twice"):
        make(server).postings()

"""Payroll client: pagination, and above all the write semantics that keep
payroll free of duplicates."""

import json

import httpx
import pytest

from app.clients.http import RetriesExhausted
from app.clients.payroll import (
    PayrollClient,
    PayrollValidationError,
    PayrollWriteUncertain,
)
from tests.fakes import FakeSleep, ScriptedServer, reply

ABSENCE = dict(employee_id=10001, date="2026-10-14", code="SKP", hours=8)


def make(server: ScriptedServer) -> PayrollClient:
    return PayrollClient("http://payroll", "key-123", transport=server.transport, sleep=FakeSleep())


def test_sends_api_key_header():
    server = ScriptedServer(reply(200, {"status": "ok"}))
    make(server).health()
    assert server.requests[0].headers["X-API-Key"] == "key-123"


def test_collects_every_page_even_when_server_caps_page_size():
    # We ask for 50 per page; the server returns 25 and says total is 30.
    page1 = {"total": 30, "employees": [{"employee_id": i} for i in range(25)]}
    page2 = {"total": 30, "employees": [{"employee_id": i} for i in range(25, 30)]}
    server = ScriptedServer(reply(200, page1), reply(200, page2))

    employees = make(server).list_employees()

    assert [e["employee_id"] for e in employees] == list(range(30))
    assert server.requests[1].url.params["page"] == "2"


def test_create_absence_returns_submission():
    server = ScriptedServer(reply(202, {"submission_id": "SUB-1", "status": "RECEIVED"}))

    result = make(server).create_absence(**ABSENCE, note="ref-1")

    assert result["submission_id"] == "SUB-1"
    assert json.loads(server.requests[0].content) == {**ABSENCE, "note": "ref-1"}


def test_create_absence_retries_rate_limit():
    # 429 means "not stored", so repeating is safe.
    server = ScriptedServer(
        reply(429, headers={"Retry-After": "2"}),
        reply(202, {"submission_id": "SUB-1", "status": "RECEIVED"}),
    )

    assert make(server).create_absence(**ABSENCE)["submission_id"] == "SUB-1"
    assert len(server.requests) == 2


def test_create_absence_never_repeats_after_503():
    # 503 may have been stored: repeating could duplicate the absence.
    server = ScriptedServer(reply(503, {"error": "SERVICE_UNAVAILABLE"}))

    with pytest.raises(PayrollWriteUncertain) as err:
        make(server).create_absence(**ABSENCE)

    assert len(server.requests) == 1  # exactly one attempt
    assert err.value.payload["employee_id"] == 10001


def test_create_absence_never_repeats_after_lost_connection():
    def dropped(request):
        raise httpx.ReadTimeout("timed out", request=request)

    server = ScriptedServer(dropped)

    with pytest.raises(PayrollWriteUncertain):
        make(server).create_absence(**ABSENCE)
    assert len(server.requests) == 1


def test_validation_error_carries_payroll_code():
    body = {"detail": {"error": "PERIOD_CLOSED", "message": "outside the open pay period"}}
    server = ScriptedServer(reply(422, body))

    with pytest.raises(PayrollValidationError) as err:
        make(server).create_absence(**ABSENCE)
    assert err.value.error_code == "PERIOD_CLOSED"


def test_schema_error_is_reported_as_schema():
    body = {"detail": [{"type": "int_parsing", "loc": ["body", "employee_id"]}]}
    server = ScriptedServer(reply(422, body))

    with pytest.raises(PayrollValidationError) as err:
        make(server).create_absence(**ABSENCE)
    assert err.value.error_code == "SCHEMA"


def test_rate_limited_until_the_end_raises_retries_exhausted():
    server = ScriptedServer(*[reply(429)] * 6)

    with pytest.raises(RetriesExhausted):
        make(server).create_absence(**ABSENCE)
    assert len(server.requests) == 6

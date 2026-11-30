"""Finance client: Basic auth, pagination and the report job lifecycle."""

import base64
import json

import pytest

from app.clients.finance import FinanceClient, ReportFailed
from tests.fakes import FakeSleep, ScriptedServer, reply


def make(server: ScriptedServer, **kwargs) -> FinanceClient:
    return FinanceClient("http://finance", "user", "pass", transport=server.transport,
                         sleep=FakeSleep(), **kwargs)


def job(status: str, **extra):
    return reply(200, {"job_id": "J1", "status": status, **extra})


def test_sends_basic_auth():
    server = ScriptedServer(reply(200, {"items": [], "count": 0}))
    make(server).entities()
    expected = "Basic " + base64.b64encode(b"user:pass").decode()
    assert server.requests[0].headers["Authorization"] == expected


def test_customers_follow_offset_until_total():
    server = ScriptedServer(
        reply(200, {"items": [{"customer_no": "A"}, {"customer_no": "B"}], "total": 3}),
        reply(200, {"items": [{"customer_no": "C"}], "total": 3}),
    )

    customers = make(server).customers()

    assert [c["customer_no"] for c in customers] == ["A", "B", "C"]
    assert server.requests[1].url.params["offset"] == "2"


def test_report_polls_until_complete_then_downloads_file():
    server = ScriptedServer(
        reply(202, {"job_id": "J1", "status": "QUEUED"}),
        job("QUEUED"),
        job("RUNNING"),
        job("COMPLETE", file_url="/api/v1/reports/J1/file"),
        reply(200, "ENTITY|CUST_NO\nNFS|2207\n"),
    )

    text = make(server).run_report("AR_OPEN", "NFS", "2026-10")

    assert text == "ENTITY|CUST_NO\nNFS|2207\n"
    assert json.loads(server.requests[0].content) == {
        "report_code": "AR_OPEN", "entity_code": "NFS", "period": "2026-10"}
    assert server.requests[-1].url.path == "/api/v1/reports/J1/file"


def test_failed_job_is_resubmitted():
    server = ScriptedServer(
        reply(202, {"job_id": "J1"}),
        job("FAILED", error="ORA-01555: snapshot too old"),
        reply(202, {"job_id": "J2"}),
        job("COMPLETE", file_url="/api/v1/reports/J2/file"),
        reply(200, "report"),
    )

    assert make(server).run_report("GL_LABOR", "NBS", "2026-10") == "report"
    submissions = [r for r in server.requests if r.method == "POST"]
    assert len(submissions) == 2


def test_gives_up_after_max_submissions():
    server = ScriptedServer(
        reply(202, {"job_id": "J1"}), job("FAILED", error="ORA-01555"),
        reply(202, {"job_id": "J2"}), job("FAILED", error="ORA-01555"),
    )

    with pytest.raises(ReportFailed, match="ORA-01555"):
        make(server, max_submissions=2).run_report("INV_REG", "NBS", "2026-10")


def test_job_that_never_finishes_counts_as_failed_and_is_resubmitted():
    server = ScriptedServer(
        reply(202, {"job_id": "J1"}), job("RUNNING"), job("RUNNING"),
        reply(202, {"job_id": "J2"}), job("COMPLETE", file_url="/f"),
        reply(200, "ok"),
    )

    assert make(server, max_polls=2).run_report("INV_REG", "NBS", "2026-10") == "ok"

"""Dispatch postings: final assignment, absent employee, confirmation by the clock."""

import datetime as dt

from app.resolve import schema as core
from app.resolve.coverage import Posting, PostingEvent, final_assignment, resolve_coverage

EMPLOYEES = {
    "E1": {"employee_id": "E1", "first_name": "Ana", "last_name": "SILVA", "full_name": "Ana Silva"},
    "E2": {"employee_id": "E2", "first_name": "Ana", "last_name": "SILVA", "full_name": "Ana Silva"},
    "E3": {"employee_id": "E3", "first_name": "Rui", "last_name": "COSTA", "full_name": "Rui Costa"},
}
ASSIGNMENTS = [
    {"employee_id": "E1", "building_name": "Tower A", "start_date": None, "end_date": None},
    {"employee_id": "E2", "building_name": "Tower B", "start_date": None, "end_date": None},
]
DAY = dt.date(2026, 10, 12)


def posting(*events, status="FILLED", absent="Silva, Ana"):
    return Posting("P-1", "DS-1", "2026-10-12", "N", "CALLOUT", status, absent, tuple(events), "postings:1")


def resolve(postings, attendance=()):
    return resolve_coverage(postings, {"W-3": "E3"}, {"DS-1": "Tower A"}, EMPLOYEES, ASSIGNMENTS,
                            list(attendance))


def test_replaying_events_keeps_the_last_assignment_standing():
    events = [PostingEvent("ASSIGNED", "W-1", "OT"), PostingEvent("UNASSIGNED", None, None),
              PostingEvent("ASSIGNED", "W-3", "STANDARD")]
    assert final_assignment(events) == ("W-3", "STANDARD")
    assert final_assignment(events[:2]) == (None, None)


def test_filled_posting_confirmed_by_the_coverers_punches():
    worked = {"employee_id": "E3", "shift_date": DAY, "shift": "NIGHT", "building_name": "Tower A",
              "source_ref": "clock.csv:9"}
    rows, flags = resolve([posting(PostingEvent("ASSIGNED", "W-3", "OT"))], [worked])
    [row] = rows[core.coverage]
    assert (row["building_name"], row["shift"], row["covering_employee_id"], row["fill_type"]) == \
        ("Tower A", "NIGHT", "E3", "OT")
    assert row["covering_attendance"] == "clock.csv:9"
    assert row["absent_employee_id"] == "E1"  # the Ana Silva assigned to Tower A
    assert not flags


def test_filled_posting_without_punches_is_flagged():
    _, flags = resolve([posting(PostingEvent("ASSIGNED", "W-3", "STANDARD"))])
    assert "has no punches for it" in flags[0].issue


def test_expired_posting_needs_no_coverer():
    rows, flags = resolve([posting(status="EXPIRED", absent="Rui C")])
    assert rows[core.coverage][0]["absent_employee_id"] == "E3"
    assert not flags

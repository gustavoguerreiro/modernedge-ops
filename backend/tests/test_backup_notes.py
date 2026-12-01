"""Coverage backup notes: the template each client requires, never naming the
absent employee, and "Not recorded" (with an exception) for what is missing."""

import datetime as dt
from decimal import Decimal

from app.metrics.backup_notes import backup_notes
from app.resolve import schema as core

MON = dt.date(2026, 10, 12)
BUILDINGS = [{"building_name": "Plaza B", "client_name": "Full Detail Co"},
             {"building_name": "Tower C", "client_name": "Private Co"}]
CLIENTS = [{"client_name": "Full Detail Co", "backup_template": "A"},
           {"client_name": "Private Co", "backup_template": "B"}]
EMPLOYEES = {
    "E1": {"employee_id": "E1", "full_name": "Ana Silva", "job_class": "Porter"},        # covers
    "E2": {"employee_id": "E2", "full_name": "Rui Costa", "job_class": "Supervisor"},    # was out
}


def shift(pid, building="Plaza B", fill="STANDARD", amount="227.98", coverer="E1", day=MON, when="NIGHT"):
    return {"posting_id": pid, "building_name": building, "shift_date": day, "shift": when,
            "covering_employee_id": coverer, "fill_type": fill,
            "billable_amount": None if amount is None else Decimal(amount)}


def posting(pid, absent="E2"):
    return {"posting_id": pid, "absent_employee_id": absent, "absent_employee_text": "Costa, Rui",
            "reason": "CALLOUT"}


def punches(first_in=dt.datetime(2026, 10, 12, 15, 52), last_out=dt.datetime(2026, 10, 13, 0, 5)):
    return [{"employee_id": "E1", "shift_date": MON, "shift": "NIGHT", "first_in": first_in, "last_out": last_out}]


def notes(billing, attendance=None, postings=None):
    postings = postings if postings is not None else [posting(s["posting_id"]) for s in billing]
    rows, flags = backup_notes(billing, postings, BUILDINGS, CLIENTS, EMPLOYEES,
                               punches() if attendance is None else attendance)
    return {r["posting_id"]: r for r in rows[core.backup_note]}, flags


def test_template_a_gives_the_replacement_and_time_on_site():
    by_id, flags = notes([shift("P-1", fill="OT", amount="1461.78")])
    note = by_id["P-1"]
    assert note["template"] == "A" and note["missing"] is None and flags == []
    assert note["text"] == (
        "COVERAGE BACKUP NOTE\n"
        "Client:            Full Detail Co\n"
        "Building:          Plaza B\n"
        "Date of service:   10/12/2026\n"
        "Shift:             Night, 16:00 to 00:00\n"
        "Position covered:  Supervisor\n"
        "Coverage type:     Overtime\n"
        "Replacement:       Ana Silva\n"
        "On site:           15:52 to 00:05\n"
        "Billable hours:    8.00\n"
        "Billable amount:   $1,461.78\n"
        "Posting reference: P-1\n")


def test_template_b_names_no_one():
    by_id, flags = notes([shift("P-2", building="Tower C")])
    text = by_id["P-2"]["text"]
    assert by_id["P-2"]["template"] == "B" and flags == []
    assert "Shift:             Night\n" in text and "Coverage:          Replacement provided\n" in text
    assert "Ana" not in text and "Silva" not in text and "On site" not in text


def test_a_day_shift_reads_its_scheduled_hours():
    by_id, _ = notes([shift("P-3", when="DAY")], attendance=[])
    assert "Shift:             Day, 07:00 to 15:00\n" in by_id["P-3"]["text"]


def test_the_absent_employee_and_the_reason_are_never_in_a_note():
    by_id, _ = notes([shift("P-4"), shift("P-5", building="Tower C")])
    for note in by_id.values():
        assert "Rui" not in note["text"] and "Costa" not in note["text"]
        assert "CALLOUT" not in note["text"].upper()
        assert "Position covered:  Supervisor" in note["text"]   # their job, not their name


def test_a_missing_clock_out_is_written_not_recorded_and_flagged():
    by_id, flags = notes([shift("P-6")], attendance=punches(last_out=None))
    assert "On site:           15:52 to Not recorded\n" in by_id["P-6"]["text"]
    assert by_id["P-6"]["missing"] == "clock-out"
    [flag] = flags
    assert flag.record_ref == "P-6" and "clock-out not recorded" in flag.issue and flag.confidence == 0.9


def test_no_punches_at_all_flags_both_times():
    by_id, flags = notes([shift("P-7")], attendance=[])
    assert "On site:           Not recorded to Not recorded\n" in by_id["P-7"]["text"]
    assert "clock-in, clock-out" in flags[0].issue


def test_missing_times_do_not_matter_for_template_b():
    _, flags = notes([shift("P-8", building="Tower C")], attendance=[])
    assert flags == []


def test_an_unknown_amount_or_position_is_flagged_for_a_person():
    by_id, flags = notes([shift("P-9", amount=None)], postings=[posting("P-9", absent=None)])
    assert "Billable amount:   Not recorded\n" in by_id["P-9"]["text"]
    assert "Position covered:  Not recorded\n" in by_id["P-9"]["text"]
    assert flags[0].confidence == 0.3 and "position covered, billable amount" in flags[0].issue


def test_a_posting_id_that_is_not_a_safe_file_name_gets_no_note():
    by_id, flags = notes([shift("../P-10")])
    assert by_id == {} and "file name" in flags[0].issue

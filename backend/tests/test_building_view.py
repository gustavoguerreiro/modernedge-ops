"""The building view: assigned, present, out and why, covering, live status."""

import datetime as dt

from app.views.building import building_shift, posts_on, presence

MON = dt.date(2026, 10, 12)
SAT = dt.date(2026, 10, 17)
TOWER = {"building_name": "Tower A", "client_name": "Acme Realty", "day_posts": 2, "night_posts": 3}


def emp(employee_id, name, terminated=None):
    return {"employee_id": employee_id, "full_name": name, "job_class": "Cleaner",
            "hire_date": dt.date(2020, 1, 6), "termination_date": terminated}


EMPLOYEES = {"E1": emp("E1", "Ana Silva"), "E2": emp("E2", "Rui Costa"),
             "E3": emp("E3", "Eva Lima"), "E9": emp("E9", "Old Badge", terminated=dt.date(2026, 10, 9))}
ASSIGNMENTS = [{"employee_id": e, "building_name": "Tower A", "shift": "NIGHT", "start_date": None,
                "end_date": None, "source": "hr_roster"} for e in ("E1", "E2", "E9")]


def worked(employee_id, building="Tower A", first_in="2026-10-12T15:55", last_out="2026-10-13T00:05"):
    return {"employee_id": employee_id, "shift_date": MON, "shift": "NIGHT", "building_name": building,
            "first_in": dt.datetime.fromisoformat(first_in) if first_in else None,
            "last_out": dt.datetime.fromisoformat(last_out) if last_out else None,
            "source_ref": f"clock.csv:{employee_id}"}


CALLOUT = {"posting_id": "P-1", "building_name": "Tower A", "shift_date": MON, "shift": "NIGHT",
           "status": "FILLED", "reason": "CALLOUT", "absent_employee_id": "E2", "absent_employee_text": "Rui C",
           "covering_employee_id": "E3", "fill_type": "OT"}


def view(attendance=(), coverage=(), day=MON, at=None, changes=(), absences=()):
    return building_shift(TOWER, day, "NIGHT", changes=list(changes), employees=EMPLOYEES,
                          assignments=ASSIGNMENTS, attendance=list(attendance), coverage=list(coverage),
                          absences=list(absences), at=at)


def by_name(result):
    return {p["name"]: p for p in result["people"]}


def test_posts_in_force_undo_later_amendments():
    change = {"building_name": "Tower A", "shift": "NIGHT", "old_posts": 2, "new_posts": 3,
              "effective_date": dt.date(2026, 10, 20), "applied": True}
    assert posts_on(TOWER, [change], MON) == (2, 2)
    assert posts_on(TOWER, [change], dt.date(2026, 10, 20)) == (2, 3)


def test_absent_employee_shows_the_posting_and_who_covers():
    result = view([worked("E1"), worked("E3")], [CALLOUT])
    people = by_name(result)

    assert people["Rui Costa"]["status"] == "ABSENT"
    assert people["Rui Costa"]["why"] == "Callout (dispatch P-1)"
    assert (people["Eva Lima"]["role"], people["Eva Lima"]["covering_for"], people["Eva Lima"]["fill_type"]) == \
        ("COVERING", "Rui Costa", "OT")
    assert result["summary"] == {"contracted_posts": 3, "assigned": 2, "present": 2, "absent": 1,
                                 "covering": 1, "unscheduled": 0, "open_posts": 1}


def test_absence_with_no_record_says_so():
    people = by_name(view([worked("E1")]))
    assert people["Rui Costa"]["why"] == "No punches, and no call-out or posting on record"


def test_terminated_badge_is_shown_as_unscheduled_not_assigned():
    result = view([worked("E1"), worked("E2"), worked("E9")])
    people = by_name(result)
    assert people["Old Badge"]["role"] == "UNSCHEDULED"
    assert "after termination on 2026-10-09" in people["Old Badge"]["why"]
    assert result["summary"]["assigned"] == 2


def test_live_status_at_a_moment():
    before, during, after = (dt.datetime.fromisoformat(t) for t in
                             ("2026-10-12T15:30", "2026-10-12T20:00", "2026-10-13T01:00"))
    row = worked("E1")
    assert presence(None, MON, "NIGHT", before) == "NOT_ARRIVED"
    assert presence(row, MON, "NIGHT", during) == "ON_SITE"
    assert presence(row, MON, "NIGHT", after) == "LEFT"
    assert presence(None, MON, "NIGHT", during) == "ABSENT"
    assert presence(worked("E1", last_out=None), MON, "NIGHT", after) == "ON_SITE"


def test_weekend_has_no_scheduled_shift_and_no_open_posts():
    result = view(day=SAT)
    assert result["scheduled"] is False and result["summary"]["open_posts"] == 0


# --- the call-outs decided in Part B (B8) --------------------------------------------------

def absence(employee_id="E2", decision="WRITE", code="SKP", shift="NIGHT", hold=None):
    return {"employee_id": employee_id, "shift_date": MON, "shift": shift, "source": "reception_log",
            "source_ref": "12", "reason": "SICK", "notice_hours": 7.25, "code": code, "decision": decision,
            "hold_reason": hold}


def test_absent_employee_shows_the_call_out_its_code_and_the_posting():
    people = by_name(view([worked("E1"), worked("E3")], [CALLOUT], absences=[absence()]))
    rui = people["Rui Costa"]
    assert rui["why"] == "Called out sick, 7.2h notice; coded SKP; Callout (dispatch P-1)"
    assert (rui["absence_ref"], rui["absence_code"], rui["absence_decision"]) == ("reception_log 12", "SKP", "WRITE")


def test_a_held_call_out_says_why_it_is_held():
    people = by_name(view([worked("E1")], absences=[absence(decision="HOLD", hold="payroll record is PENDING_SETUP")]))
    assert people["Rui Costa"]["why"].endswith("held for review: payroll record is PENDING_SETUP")


def test_a_call_out_with_an_unknown_shift_still_explains_the_absence():
    people = by_name(view([worked("E1")], absences=[absence(shift=None)]))
    assert people["Rui Costa"]["why"].startswith("Called out sick")


def test_a_call_out_on_another_shift_is_not_this_absence():
    people = by_name(view([worked("E1")], absences=[absence(shift="DAY")]))
    assert people["Rui Costa"]["why"] == "No punches, and no call-out or posting on record"


def test_someone_who_called_out_but_punched_in_is_worked_with_a_note():
    people = by_name(view([worked("E1"), worked("E2")], absences=[absence()]))
    assert people["Rui Costa"]["status"] == "WORKED"
    assert people["Rui Costa"]["why"].startswith("Call-out on record (") and people["Rui Costa"]["why"].endswith(
        "but punched in")

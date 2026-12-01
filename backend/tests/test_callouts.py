"""Call-outs: received time, dates, employee, duplicates and Article 14 codes.

The model's reading is given directly (Callout objects), so these tests check
the deterministic rules alone, without any model call.
"""

import datetime as dt

from app.callouts.decide import Report, absence_dates, decide, received_time
from app.callouts.extract import Callout, DayRef
from app.resolve import schema as core

PERIOD = {"start_date": dt.date(2026, 10, 1), "end_date": dt.date(2026, 10, 31)}
MON = dt.date(2026, 10, 12)


def at(text):
    return dt.datetime.fromisoformat(text)


def callout(reason="SICK", days=("TONIGHT",), name="Ana Silva", kind="ABSENCE", building=None, shift=None,
            stated=None, relation=None, weekday=None):
    refs = [DayRef(when=d, weekday=weekday if d == "WEEKDAY" else None, date=None) for d in days]
    return Callout(kind=kind, employee_name=name, reason=reason, reason_detail="", bereavement_relation=relation,
                   days=refs, shift_mentioned=shift, building_mentioned=building, stated_contact_time=stated,
                   stated_time_is_approximate=stated is not None, uncertain=[])


def report(c, logged="2026-10-12T09:00", channel="PHONE", voicemail=None, ref="2", source="reception_log"):
    return Report(source, ref, at(logged), channel, at(voicemail) if voicemail else None, c)


def emp(employee_id, first, last, *, union=True, kind="PERMANENT", hired=dt.date(2020, 1, 6), sick=5,
        clinic_used=False, payroll_status="ACTIVE"):
    return {"employee_id": employee_id, "first_name": first, "last_name": last, "full_name": f"{first} {last}",
            "union_member": union, "employment_type": kind, "hire_date": hired, "termination_date": None,
            "sick_days_remaining": sick, "clinic_day_used": clinic_used, "payroll_id": employee_id[1:],
            "payroll_status": payroll_status}


EMPLOYEES = {"E1": emp("E1", "Ana", "SILVA"), "E2": emp("E2", "Rui", "COSTA", sick=0),
             "E3": emp("E3", "Ana", "SILVA"), "E4": emp("E4", "Eva", "LIMA", union=False, kind="TEMP")}
ASSIGNMENTS = [{"employee_id": "E1", "building_name": "Tower A", "shift": "NIGHT", "start_date": None, "end_date": None},
               {"employee_id": "E2", "building_name": "Tower A", "shift": "DAY", "start_date": None, "end_date": None},
               {"employee_id": "E3", "building_name": "Plaza B", "shift": "NIGHT", "start_date": None, "end_date": None},
               {"employee_id": "E4", "building_name": "Tower A", "shift": "NIGHT", "start_date": None, "end_date": None}]


def run(*reports, employees=EMPLOYEES, attendance=()):
    rows, flags = decide(list(reports), employees, ASSIGNMENTS, list(attendance), ["Tower A", "Plaza B"], PERIOD)
    return rows[core.absence], rows[core.callout_message], flags


# --- When it was received, and which days ------------------------------------------

def test_voicemail_counts_from_the_phone_system_not_the_transcription():
    r = report(callout(), logged="2026-10-12T08:37", channel="VOICEMAIL", voicemail="2026-10-11T23:27")
    assert (received_time(r).at, received_time(r).basis) == (at("2026-10-11T23:27"), "VOICEMAIL_TIMESTAMP")


def test_manager_stated_time_counts_for_the_chat():
    r = report(callout(stated="10:32"), logged="2026-10-15T13:20", channel="CHAT", source="area_manager_chat")
    assert received_time(r).at == at("2026-10-15T10:32")


def test_days_count_from_the_received_time_and_after_midnight_tomorrow_is_today():
    assert absence_dates(callout(days=("TOMORROW",)), at("2026-10-08T19:28")) == [dt.date(2026, 10, 9)]
    assert absence_dates(callout(days=("TOMORROW",)), at("2026-10-29T00:25")) == [dt.date(2026, 10, 29)]
    assert absence_dates(callout(days=("WEEKDAY",), weekday="MONDAY"), at("2026-10-09T11:20")) == [MON]
    two = callout(days=("TONIGHT", "WEEKDAY"), weekday="FRIDAY")
    assert absence_dates(two, at("2026-10-22T08:36")) == [dt.date(2026, 10, 22), dt.date(2026, 10, 23)]


# --- Who ------------------------------------------------------------------------------

def test_shared_name_is_told_apart_by_building():
    [a], _, _ = run(report(callout(building="Plaza B")))
    assert (a["employee_id"], a["employee_match"]) == ("E3", "NAME+BUILDING")


def test_shared_name_with_nothing_to_tell_them_apart_is_held():
    [a], _, flags = run(report(callout()))
    assert a["decision"] == "HOLD" and "fits 2 employees" in a["hold_reason"]
    assert flags


def test_first_name_only_from_the_chat():
    [a], _, _ = run(report(callout(name="Rui"), channel="CHAT", source="area_manager_chat", logged="2026-10-12T01:00"))
    assert (a["employee_id"], a["employee_match"]) == ("E2", "FIRST_NAME")


# --- Article 14 codes ----------------------------------------------------------------

def test_sick_with_notice_and_balance_is_paid_and_late_notice_is_not():
    [paid], _, _ = run(report(callout(name="Ana Silva", building="Tower A"), logged="2026-10-12T09:00"))
    [late], _, _ = run(report(callout(name="Ana Silva", building="Tower A"), logged="2026-10-12T13:00"))
    assert (paid["code"], paid["notice_hours"]) == ("SKP", 7.0)
    assert (late["code"], late["notice_hours"]) == ("LTN", 3.0)


def test_sick_without_balance_or_eligibility_is_unpaid():
    [no_balance], _, _ = run(report(callout(name="Rui Costa", days=("TOMORROW",)), logged="2026-10-11T20:00"))
    [temp], _, _ = run(report(callout(name="Eva Lima"), logged="2026-10-12T13:00"))  # late, but not eligible
    assert no_balance["code"] == "SKU" and temp["code"] == "SKU"


def test_balance_is_used_in_date_order():
    one_day = {**EMPLOYEES, "E2": emp("E2", "Rui", "COSTA", sick=1)}
    later = report(callout(name="Rui Costa", days=("TOMORROW",)), logged="2026-10-13T09:00", ref="5")
    earlier = report(callout(name="Rui Costa", days=("TOMORROW",)), logged="2026-10-11T20:00", ref="3")
    absences, _, _ = run(later, earlier, employees=one_day)
    assert [a["code"] for a in absences] == ["SKP", "SKU"]


def test_clinic_bereavement_jury_family_and_personal():
    cases = {
        "CLINIC": "CLN", "JURY_DUTY": "JRY", "FAMILY_EMERGENCY": "FEM", "PERSONAL": "PER",
    }
    for reason, code in cases.items():
        [a], _, _ = run(report(callout(name="Ana Silva", building="Tower A", reason=reason)))
        assert a["code"] == code, reason
    [brv], _, _ = run(report(callout(name="Ana Silva", building="Tower A", reason="BEREAVEMENT", relation="father")))
    [cousin], _, _ = run(report(callout(name="Ana Silva", building="Tower A", reason="BEREAVEMENT", relation="cousin")))
    assert brv["code"] == "BRV" and brv["decision"] == "WRITE"
    assert cousin["decision"] == "HOLD" and "not immediate family" in cousin["hold_reason"]


def test_clinic_day_already_used_or_not_union_is_personal():
    used = {**EMPLOYEES, "E2": emp("E2", "Rui", "COSTA", clinic_used=True)}
    [a], _, _ = run(report(callout(name="Rui Costa", reason="CLINIC", days=("TOMORROW",)),
                           logged="2026-10-11T20:00"), employees=used)
    [b], _, _ = run(report(callout(name="Eva Lima", reason="CLINIC")))
    assert a["code"] == "PER" and b["code"] == "PER"


# --- Duplicates, non-absences, holds ------------------------------------------------------

def test_the_earliest_report_counts_and_others_are_duplicates():
    log = report(callout(name="Rui Costa", days=("TOMORROW",)), logged="2026-10-11T20:00", ref="12")
    chat = report(callout(name="Rui"), logged="2026-10-12T05:26", channel="CHAT", source="area_manager_chat",
                  ref="10/12/26, 5:26:00 AM")
    [a], _, _ = run(chat, log)
    assert a["source_ref"] == "12" and a["duplicates"] == "area_manager_chat 10/12/26, 5:26:00 AM"


def test_late_arrivals_and_confirmations_are_not_absences():
    absences, messages, _ = run(report(callout(kind="LATE_ARRIVAL")), report(callout(kind="CONFIRMATION"), ref="3"))
    assert absences == []
    assert {m["outcome"] for m in messages} == {"Not an absence: running late",
                                                 "Confirms an earlier call-out; no new absence"}


def test_unstamped_voicemail_is_held_when_the_time_decides_the_code():
    # Says "about 11" (5h notice for 16:00) but was logged at 12:45 (3h15).
    c = callout(name="Ana Silva", building="Tower A", stated="11:00")
    [a], _, _ = run(report(c, logged="2026-10-12T12:45", channel="VOICEMAIL"))
    assert (a["code"], a["decision"]) == ("SKP", "HOLD")
    assert "would make it LTN" in a["hold_reason"]


def test_payroll_not_active_and_punched_in_are_held():
    pending = {**EMPLOYEES, "E2": emp("E2", "Rui", "COSTA", payroll_status="PENDING_SETUP")}
    [a], _, _ = run(report(callout(name="Rui Costa", days=("TOMORROW",)), logged="2026-10-11T20:00"), employees=pending)
    assert "payroll record is PENDING_SETUP" in a["hold_reason"]
    worked = [{"employee_id": "E2", "shift_date": MON, "shift": "DAY"}]
    [b], _, _ = run(report(callout(name="Rui Costa", days=("TOMORROW",)), logged="2026-10-11T20:00"), attendance=worked)
    assert "punched in for that shift" in b["hold_reason"]

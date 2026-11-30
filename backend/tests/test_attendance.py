"""Clock punches into worked shifts."""

import datetime as dt
from zoneinfo import ZoneInfo

from app.resolve import schema as core
from app.resolve.attendance import Punch, build_attendance, parse_punch_time, place_in_shift

NY = ZoneInfo("America/New_York")
PERIOD = {"start_date": dt.date(2026, 10, 1), "end_date": dt.date(2026, 10, 31)}
EMPLOYEES = {"E1": {"employee_id": "E1", "full_name": "Ana Silva", "hire_date": dt.date(2020, 1, 6),
                    "termination_date": None}}


def at(text):
    return dt.datetime.fromisoformat(text)


def test_both_layouts_give_local_time():
    assert parse_punch_time("10/01/2026 07:03", NY) == at("2026-10-01T07:03")
    assert parse_punch_time("2026-10-19T06:46:00-04:00", NY) == at("2026-10-19T06:46")
    assert parse_punch_time("2026-10-19T10:46:00Z", NY) == at("2026-10-19T06:46")
    assert parse_punch_time("yesterday", NY) is None


def test_night_clock_out_after_midnight_belongs_to_the_day_it_started():
    assert place_in_shift(at("2026-10-14T00:09"), "OUT") == (dt.date(2026, 10, 13), "NIGHT")


def test_double_shift_is_split_by_punch_kind():
    assert place_in_shift(at("2026-10-14T15:02"), "OUT") == (dt.date(2026, 10, 14), "DAY")
    assert place_in_shift(at("2026-10-14T15:47"), "IN") == (dt.date(2026, 10, 14), "NIGHT")
    assert place_in_shift(at("2026-10-14T20:05"), "BREAK") == (dt.date(2026, 10, 14), "NIGHT")


def test_punch_far_from_any_shift_is_not_placed():
    # A clock-in at 11:45 is over 4 hours from both the 07:00 and 16:00 starts.
    assert place_in_shift(at("2026-10-14T11:45"), "IN") is None


def punches(*rows):
    return [Punch("0001", "SITE A", event, when, f"clock.csv:{i}") for i, (event, when) in enumerate(rows, 2)]


def attend(rows, employees=EMPLOYEES):
    return build_attendance(rows, {"0001": "E1"}, {"SITE A": "Tower A"}, employees, NY, PERIOD)


def test_punches_of_one_shift_make_one_worked_shift():
    rows, flags = attend(punches(("IN", "10/13/2026 15:53"), ("BREAK_OUT", "10/13/2026 19:53"),
                                 ("BREAK_IN", "10/13/2026 20:24"), ("OUT", "10/14/2026 00:09")))
    [shift] = rows[core.attendance]
    assert (shift["shift_date"], shift["shift"], shift["building_name"]) == (dt.date(2026, 10, 13), "NIGHT", "Tower A")
    assert (shift["first_in"], shift["last_out"], shift["punch_count"]) == \
        (at("2026-10-13T15:53"), at("2026-10-14T00:09"), 4)
    assert not flags


def test_missing_clock_out_is_flagged_but_counted():
    rows, flags = attend(punches(("CLOCK_IN", "2026-10-30T15:48:00-04:00"),
                                 ("MEAL_START", "2026-10-30T20:31:00-04:00")))
    assert rows[core.attendance][0]["last_out"] is None
    assert "no clock-out" in flags[0].issue


def test_punches_after_termination_are_flagged():
    gone = {"E1": {**EMPLOYEES["E1"], "termination_date": dt.date(2026, 10, 9)}}
    _, flags = attend(punches(("IN", "10/12/2026 16:05"), ("OUT", "10/12/2026 23:59")), gone)
    assert "after termination" in flags[0].issue and flags[0].confidence == 0.3


def test_unknown_badge_is_flagged_once():
    rows, flags = build_attendance(punches(("IN", "10/12/2026 07:00"), ("OUT", "10/12/2026 15:00")),
                                   {}, {"SITE A": "Tower A"}, EMPLOYEES, NY, PERIOD)
    assert rows[core.attendance] == []
    [flag] = flags
    assert "2 punches under a badge linked to no employee" in flag.issue

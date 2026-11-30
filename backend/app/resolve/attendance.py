"""Turn clock punches into worked shifts.

The KPI definitions fix the shifts: Day runs 07:00 to 15:00 and Night 16:00 to
00:00, Monday to Friday, and a night shift belongs to the date it starts.
Punches establish attendance, not paid hours: a shift worked is paid at 8 hours.

Each punch is placed in the shift it is closest to, judged by what kind of
punch it is: a clock-in is compared with each shift's start, a clock-out with
its end, a break with its middle. That handles the night shift's clock-out
after midnight (it is nearest to the previous day's night shift end) and a
double shift (a 15:02 clock-out ends the day shift; a 15:47 clock-in starts
the night shift). Then the punches of one employee in one shift make one
worked shift, with its first clock-in and last clock-out.

Both clock layouts are read: the older one writes local time
("10/01/2026 07:03"), the newer one ISO time with an offset
("2026-10-19T06:46:00-04:00"), converted here to the buildings' local time.
"""

from __future__ import annotations

import collections
import datetime as dt
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from app.resolve import schema as core
from app.resolve.exceptions import Flags

SOURCE = "timeclock"

# Shift schedule from the KPI definitions: (name, start time). Every shift is 8 hours.
SHIFTS = (("DAY", dt.time(7, 0)), ("NIGHT", dt.time(16, 0)))
SHIFT_LENGTH = dt.timedelta(hours=8)
PAID_HOURS = 8

# A punch further than this from the shift it fits best belongs to no shift.
MAX_DISTANCE = dt.timedelta(hours=4)

# Each layout's event names, mapped to what they mean.
EVENTS = {"IN": "IN", "CLOCK_IN": "IN", "OUT": "OUT", "CLOCK_OUT": "OUT",
          "BREAK_OUT": "BREAK", "BREAK_IN": "BREAK", "MEAL_START": "BREAK", "MEAL_END": "BREAK"}


@dataclass(frozen=True)
class Punch:
    badge: str
    site: str
    event: str
    punch_time: str
    ref: str


def parse_punch_time(value: str, tz: ZoneInfo) -> dt.datetime | None:
    """Local wall-clock time, without a zone, from either clock layout."""
    value = value.strip()
    try:
        if "T" in value:  # newer layout: ISO 8601 with offset
            moment = dt.datetime.fromisoformat(value)
            return moment.astimezone(tz).replace(tzinfo=None) if moment.tzinfo else moment
        return dt.datetime.strptime(value, "%m/%d/%Y %H:%M")
    except ValueError:
        return None


def place_in_shift(moment: dt.datetime, kind: str) -> tuple[dt.date, str] | None:
    """The (shift date, shift) a punch of this kind belongs to, or None."""
    candidates = []
    for date in (moment.date() - dt.timedelta(days=1), moment.date()):
        for shift, start_time in SHIFTS:
            start = dt.datetime.combine(date, start_time)
            reference = {"IN": start, "OUT": start + SHIFT_LENGTH,
                         "BREAK": start + SHIFT_LENGTH / 2}[kind]
            candidates.append((abs(moment - reference), date, shift))
    distance, date, shift = min(candidates)
    return (date, shift) if distance <= MAX_DISTANCE else None


def build_attendance(punches: list[Punch], badge_employee: dict[str, str], site_building: dict[str, str],
                     employees: dict[str, dict], tz: ZoneInfo, period: dict) -> tuple[dict, Flags]:
    """badge_employee and site_building come from the alias tables (timeclock
    source). employees: core.employee rows by id. Returns (rows, flags)."""
    flags = Flags()
    unlinked_badges, unmapped_sites = collections.Counter(), collections.Counter()
    shifts: dict[tuple, list] = collections.defaultdict(list)

    for punch in punches:
        employee_id = badge_employee.get(punch.badge)
        building = site_building.get(punch.site)
        kind = EVENTS.get(punch.event.strip().upper())
        moment = parse_punch_time(punch.punch_time, tz)
        if employee_id is None:
            unlinked_badges[punch.badge] += 1
            continue
        if building is None:
            unmapped_sites[punch.site] += 1
        if kind is None or moment is None:
            flags.add(SOURCE, punch.ref, f"Unreadable punch: event {punch.event!r} at {punch.punch_time!r}",
                      "Punch ignored", 0.3)
            continue
        placed = place_in_shift(moment, kind)
        if placed is None:
            flags.add(SOURCE, punch.ref, f"{punch.event} at {moment:%Y-%m-%d %H:%M} is not near any shift",
                      "Punch ignored", 0.4)
            continue
        shifts[(employee_id, *placed)].append((moment, kind, building, punch.ref))

    for badge, count in unlinked_badges.items():
        flags.add(SOURCE, f"badge {badge}", f"{count} punches under a badge linked to no employee",
                  "Not counted as attendance", 0.3)
    for site, count in unmapped_sites.items():
        flags.add(SOURCE, f"site {site}", f"{count} punches at a site mapped to no building",
                  "Counted as attendance without a building", 0.3)

    rows = []
    for (employee_id, date, shift), items in sorted(shifts.items()):
        items.sort()
        ins = [m for m, kind, _, _ in items if kind == "IN"]
        outs = [m for m, kind, _, _ in items if kind == "OUT"]
        buildings = collections.Counter(b for _, _, b, _ in items if b)
        building = buildings.most_common(1)[0][0] if buildings else None
        ref = items[0][3]
        row = {"employee_id": employee_id, "shift_date": date, "shift": shift, "building_name": building,
               "first_in": min(ins) if ins else None, "last_out": max(outs) if outs else None,
               "punch_count": len(items), "source_ref": ref}
        rows.append(row)
        _check_shift(row, buildings, employees[employee_id], period, flags)

    return {core.attendance: rows}, flags


def _check_shift(row: dict, buildings: collections.Counter, emp: dict, period: dict, flags: Flags) -> None:
    who = f"{emp['full_name']} ({emp['employee_id']})"
    what = f"{row['shift'].lower()} shift {row['shift_date']}"
    ref = row["source_ref"]
    if row["first_in"] is None or row["last_out"] is None:
        missing = " and ".join(p for p, v in (("clock-in", row["first_in"]), ("clock-out", row["last_out"]))
                               if v is None)
        flags.add(SOURCE, ref, f"{who} has no {missing} for the {what}",
                  "Counted as worked: the other punches show attendance", 0.8)
    if len(buildings) > 1:
        flags.add(SOURCE, ref, f"{who} punched at {len(buildings)} buildings in the {what}: {dict(buildings)}",
                  f"Shift placed at {row['building_name']}, where most punches were", 0.6)
    if row["shift_date"].weekday() >= 5:
        flags.add(SOURCE, ref, f"{who} punched for a weekend {what}; shifts run Monday to Friday",
                  "Kept as attendance; not a scheduled shift", 0.6)
    if emp["termination_date"] and row["shift_date"] > emp["termination_date"]:
        flags.add(SOURCE, ref, f"{who} punched for the {what}, after termination on {emp['termination_date']}",
                  "Not counted as paid labor; needs a person: the badge may be in use by someone else", 0.3)
    if emp["hire_date"] and row["shift_date"] < emp["hire_date"]:
        flags.add(SOURCE, ref, f"{who} punched for the {what}, before the hire date {emp['hire_date']}",
                  "Kept as attendance; needs a person", 0.4)
    if not (period["start_date"] <= row["shift_date"] <= period["end_date"]):
        flags.add(SOURCE, ref, f"{who}'s {what} is outside the period", "Ignored in KPIs", 1.0)

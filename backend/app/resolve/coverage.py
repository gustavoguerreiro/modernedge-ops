"""Resolve dispatch postings: which shift was open, who was out, who covered.

A posting is an open shift at a site (a call-out or a vacation). Its event
history is replayed in order to find who finally covers it: ASSIGNED sets the
worker and how they were paid (STANDARD or OT), UNASSIGNED clears them. The
posting's own status says whether it ended FILLED, EXPIRED or CANCELLED.

Each record is then linked to the resolved data:
  * the site to a building, the worker to an employee (alias tables);
  * the absent employee, written free-hand ("Besnik R", "Brown, Angela"), to
    an employee assigned to that building that day;
  * the covering employee's punches, to confirm the coverage was worked.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from app.resolve import schema as core
from app.resolve.exceptions import Flags
from app.resolve.names import person_name, same_person

SOURCE = "dispatch"
SHIFT_CODES = {"D": "DAY", "DAY": "DAY", "N": "NIGHT", "NIGHT": "NIGHT"}


@dataclass(frozen=True)
class PostingEvent:
    type: str
    worker_id: str | None
    fill_type: str | None


@dataclass(frozen=True)
class Posting:
    posting_id: str
    site_id: str
    shift_date: str
    shift: str
    reason: str
    status: str
    absent_employee_text: str | None
    events: tuple[PostingEvent, ...] = field(default=())
    ref: str = ""


def final_assignment(events) -> tuple[str | None, str | None]:
    """(worker, fill type) left standing after replaying the history."""
    worker = fill_type = None
    for event in events:
        if event.type == "ASSIGNED":
            worker, fill_type = event.worker_id, event.fill_type
        elif event.type == "UNASSIGNED":
            worker = fill_type = None
    return worker, fill_type


def resolve_coverage(postings: list[Posting], worker_employee: dict[str, str], site_building: dict[str, str],
                     employees: dict[str, dict], assignments: list[dict],
                     attendance: list[dict]) -> tuple[dict, Flags]:
    flags = Flags()
    worked = {(a["employee_id"], a["shift_date"], a["shift"]): a for a in attendance}
    rows = []

    for posting in postings:
        building = site_building.get(posting.site_id)
        shift = SHIFT_CODES.get((posting.shift or "").upper())
        try:
            date = dt.date.fromisoformat(posting.shift_date)
        except ValueError:
            date = None
        if date is None or shift is None:
            flags.add(SOURCE, posting.posting_id,
                      f"Unreadable shift: date {posting.shift_date!r}, shift {posting.shift!r}",
                      "Posting ignored", 0.3)
            continue

        worker, fill_type = final_assignment(posting.events)
        covering = worker_employee.get(worker) if worker else None
        row = {"posting_id": posting.posting_id, "building_name": building, "shift_date": date,
               "shift": shift, "reason": posting.reason, "status": posting.status,
               "absent_employee_text": posting.absent_employee_text,
               "absent_employee_id": _absent_employee(posting, building, date, employees, assignments, flags),
               "covering_worker_id": worker, "covering_employee_id": covering, "fill_type": fill_type,
               "covering_attendance": None, "source_ref": posting.ref}
        rows.append(row)

        if posting.status != "FILLED":
            continue
        if worker is None:
            flags.add(SOURCE, posting.posting_id, "Posting is FILLED but no worker remains assigned",
                      "Treated as filled without a known replacement", 0.4)
            continue
        if covering is None:
            flags.add(SOURCE, posting.posting_id, f"Covering worker {worker} is linked to no employee",
                      "Coverage counted; its cost and billing cannot be priced", 0.3)
            continue
        shift_worked = worked.get((covering, date, shift))
        if shift_worked is None:
            flags.add(SOURCE, posting.posting_id,
                      f"{employees[covering]['full_name']} was assigned to cover the {shift.lower()} shift "
                      f"{date} at {building} but has no punches for it",
                      "Coverage counted as filled, as dispatch records; not confirmed by the clock", 0.5)
        else:
            row["covering_attendance"] = shift_worked["source_ref"]
            if shift_worked["building_name"] != building:
                flags.add(SOURCE, posting.posting_id,
                          f"{employees[covering]['full_name']} covered the {shift.lower()} shift {date} for "
                          f"{building} but punched at {shift_worked['building_name']}",
                          "Coverage attributed to the posting's building", 0.5)

    return {core.coverage: rows}, flags


def _absent_employee(posting: Posting, building, date, employees, assignments, flags) -> str | None:
    """The employee the posting replaces. Dispatch writes the name by hand,
    sometimes "Last, First", sometimes "First L"; it is matched among the
    employees assigned to the posting's building that day first."""
    name = person_name(posting.absent_employee_text or "")
    if name is None:
        return None
    matches = [e for e in employees.values() if same_person(name, person_name(f"{e['last_name']}, {e['first_name']}"))]
    if len(matches) > 1:
        here = {a["employee_id"] for a in assignments
                if a["building_name"] == building
                and (a["start_date"] is None or a["start_date"] <= date)
                and (a["end_date"] is None or date <= a["end_date"])}
        matches = [e for e in matches if e["employee_id"] in here] or matches
    if len(matches) == 1:
        return matches[0]["employee_id"]
    flags.add(SOURCE, posting.posting_id,
              f"Absent employee {posting.absent_employee_text!r} "
              f"{'fits several employees' if matches else 'matches no employee'}",
              "Posting kept without its absent employee", 0.4)
    return None

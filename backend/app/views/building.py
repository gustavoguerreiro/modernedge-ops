"""The building view: for each building and shift, who is assigned, who
punched in and out, who is out and why, and who is covering, against
contracted headcount (brief, A2).

Everything comes from `core`, so every person on the view carries the record
that put them there: the assignment (roster or personnel form), the punch
(file and row), the dispatch posting.

"Live" means the view can be asked for a moment, not just a whole shift: with
`at`, someone who clocked in and has not clocked out is on site, someone not
yet in before the shift starts has not arrived, and so on. Without `at`, the
shift is seen as a whole: worked or absent.

Rules, from the KPI definitions and the resolved data:
  * Assigned: employees whose assignment that day is this building and this
    shift, employed that day (hired, not yet terminated). Floaters and temps
    have no building of their own; they appear only when they cover.
  * Contracted posts: the shift's posts under the agreement as amended on
    that day.
  * Out and why: an assigned employee with no punches. The reason is their
    call-out as decided in Part B (core.absence: why they were out, the
    notice, the payroll code or why it is held for review), then the
    dispatch posting that replaced them (call-out or vacation). Someone with
    a call-out on record who punched in anyway is shown as worked, with the
    call-out noted.
  * Covering: filled postings for this building and shift, with the
    coverer's punches.
  * Unscheduled: punches here by someone neither assigned nor covering, such
    as a badge used after its holder's termination. Shown, never hidden.
"""

from __future__ import annotations

import datetime as dt

from app.resolve.attendance import SHIFT_LENGTH, SHIFTS

SHIFT_START = dict(SHIFTS)


def posts_on(building: dict, changes: list[dict], day: dt.date) -> tuple[int, int]:
    """(day posts, night posts) in force on `day`.

    `building` holds the posts at the end of the period; changes that took
    effect after `day` are undone, latest first.
    """
    posts = {"DAY": building["day_posts"], "NIGHT": building["night_posts"]}
    later = [c for c in changes if c["building_name"] == building["building_name"]
             and c["applied"] and c["effective_date"] > day]
    for change in sorted(later, key=lambda c: c["effective_date"], reverse=True):
        posts[change["shift"]] = change["old_posts"]
    return posts["DAY"], posts["NIGHT"]


def shift_window(day: dt.date, shift: str) -> tuple[dt.datetime, dt.datetime]:
    start = dt.datetime.combine(day, SHIFT_START[shift])
    return start, start + SHIFT_LENGTH


def presence(worked: dict | None, day: dt.date, shift: str, at: dt.datetime | None) -> str:
    """WORKED or ABSENT for the whole shift; with `at`: ON_SITE, LEFT,
    NOT_ARRIVED (before the shift starts) or ABSENT."""
    if at is None:
        return "WORKED" if worked else "ABSENT"
    start, _ = shift_window(day, shift)
    if worked and worked["first_in"] and worked["first_in"] <= at:
        if worked["last_out"] and worked["last_out"] <= at:
            return "LEFT"
        return "ON_SITE"
    if worked and worked["first_in"] is None and worked["last_out"] and worked["last_out"] > at:
        return "ON_SITE"  # clock-in missing, but they clocked out later
    return "NOT_ARRIVED" if at < start else "ABSENT"


def _employed(emp: dict, day: dt.date) -> bool:
    return (emp["hire_date"] is None or emp["hire_date"] <= day) and \
        (emp["termination_date"] is None or day <= emp["termination_date"])


def _on(assignment: dict, day: dt.date) -> bool:
    return (assignment["start_date"] is None or assignment["start_date"] <= day) and \
        (assignment["end_date"] is None or day <= assignment["end_date"])


def absence_why(absence: dict) -> str:
    """An absence as decided from the call-outs: "Called out sick, 7.5h
    notice; coded SKP" or "...; held for review: <reason>"."""
    reason = (absence["reason"] or "reason not given").replace("_", " ").lower()
    notice = "" if absence["notice_hours"] is None else f", {round(absence['notice_hours'], 1):g}h notice"
    outcome = (f"coded {absence['code']}" if absence["decision"] == "WRITE"
               else f"held for review: {absence['hold_reason']}")
    return f"Called out {reason}{notice}; {outcome}"


def _person(emp: dict, role: str, worked: dict | None, status: str, **extra) -> dict:
    return {"employee_id": emp["employee_id"], "name": emp["full_name"], "job_class": emp["job_class"],
            "role": role, "status": status,
            "first_in": worked["first_in"] if worked else None,
            "last_out": worked["last_out"] if worked else None,
            "punch_ref": worked["source_ref"] if worked else None, **extra}


def building_shift(building: dict, day: dt.date, shift: str, *, changes: list[dict],
                   employees: dict[str, dict], assignments: list[dict], attendance: list[dict],
                   coverage: list[dict], absences: list[dict] = (), at: dt.datetime | None = None) -> dict:
    """The view of one building for one shift. `attendance`, `coverage` and
    `absences` (core.absence) may hold other buildings and days; only the
    matching rows are used."""
    name = building["building_name"]
    day_posts, night_posts = posts_on(building, changes, day)
    contracted = day_posts if shift == "DAY" else night_posts
    scheduled = day.weekday() < 5  # shifts run Monday to Friday

    worked = {a["employee_id"]: a for a in attendance
              if a["shift_date"] == day and a["shift"] == shift}
    postings = [c for c in coverage if c["building_name"] == name and c["shift_date"] == day
                and c["shift"] == shift and c["status"] != "CANCELLED"]
    replaced = {c["absent_employee_id"]: c for c in postings if c["absent_employee_id"]}
    # One absence per employee and date (D-038); its shift may be unknown.
    called_out = {a["employee_id"]: a for a in absences
                  if a["employee_id"] and a["shift_date"] == day and a["shift"] in (shift, None)}

    people = []
    assigned_ids = set()
    for a in assignments:
        emp = employees[a["employee_id"]]
        if a["building_name"] != name or a["shift"] != shift or not _on(a, day) or not _employed(emp, day):
            continue
        assigned_ids.add(emp["employee_id"])
        here = worked.get(emp["employee_id"])
        here = here if here and here["building_name"] == name else None
        status = presence(here, day, shift, at)
        posting = replaced.get(emp["employee_id"])
        absence = called_out.get(emp["employee_id"])
        why = None
        if status == "ABSENT":
            reasons = [absence_why(absence)] if absence else []
            if posting:
                reasons.append(f"{posting['reason'].title()} (dispatch {posting['posting_id']})")
            why = "; ".join(reasons) or "No punches, and no call-out or posting on record"
        elif absence:
            why = f"Call-out on record ({absence_why(absence)}), but punched in"
        people.append(_person(emp, "ASSIGNED", here, status, why=why,
                              assignment_source=a["source"],
                              posting_id=posting["posting_id"] if posting else None,
                              absence_ref=f"{absence['source']} {absence['source_ref']}" if absence else None,
                              absence_code=absence["code"] if absence else None,
                              absence_decision=absence["decision"] if absence else None))

    covering_ids = set()
    for posting in postings:
        if posting["status"] != "FILLED" or not posting["covering_employee_id"]:
            continue
        emp = employees[posting["covering_employee_id"]]
        covering_ids.add(emp["employee_id"])
        cover_worked = worked.get(emp["employee_id"])
        absent = employees.get(posting["absent_employee_id"])
        people.append(_person(emp, "COVERING", cover_worked, presence(cover_worked, day, shift, at),
                              posting_id=posting["posting_id"], fill_type=posting["fill_type"],
                              covering_for=absent["full_name"] if absent else posting["absent_employee_text"]))

    for employee_id, row in worked.items():
        if row["building_name"] == name and employee_id not in assigned_ids | covering_ids:
            emp = employees[employee_id]
            note = ("Punched after termination on " + str(emp["termination_date"])
                    if emp["termination_date"] and day > emp["termination_date"]
                    else "Punched here without an assignment or a posting")
            people.append(_person(emp, "UNSCHEDULED", row, presence(row, day, shift, at), why=note))

    present_statuses = {"WORKED", "ON_SITE", "LEFT"}
    filling = [p for p in people if p["role"] in ("ASSIGNED", "COVERING") and p["status"] in present_statuses]
    open_postings = [{"posting_id": c["posting_id"], "status": c["status"], "reason": c["reason"],
                      "absent": (employees[c["absent_employee_id"]]["full_name"]
                                 if c["absent_employee_id"] in employees else c["absent_employee_text"])}
                     for c in postings if c["status"] != "FILLED"]
    return {
        "building": name, "client": building["client_name"], "date": day, "shift": shift,
        "scheduled": scheduled, "at": at,
        "summary": {
            "contracted_posts": contracted,
            "assigned": len(assigned_ids),
            "present": len(filling),
            "absent": sum(1 for p in people if p["role"] == "ASSIGNED" and p["status"] == "ABSENT"),
            "covering": len(covering_ids),
            "unscheduled": sum(1 for p in people if p["role"] == "UNSCHEDULED"),
            "open_posts": max(contracted - len(filling), 0) if scheduled else 0,
        },
        "people": sorted(people, key=lambda p: ({"ASSIGNED": 0, "COVERING": 1, "UNSCHEDULED": 2}[p["role"]],
                                                p["name"])),
        "unfilled_postings": open_postings,
    }

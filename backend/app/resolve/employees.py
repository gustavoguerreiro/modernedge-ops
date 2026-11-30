"""Resolve one record per employee, and where each one worked when.

The HR roster is the master list: it is the only source with every employee,
their job class, union membership and department. Every other system refers to
the same people its own way, and is linked to the roster here:

    payroll     10044                        "WALKER, BRIAN E"
    dispatch    W-3974, hr_employee_no E10044 "Brian W."
    time clock  badge 0010044 or 10044       "WALKER, BRIAN" / "Brian Walker"
    budget      Bramwell Hse                 "Brian Walker"

Rules:
  * An ID links two records when its digits match the HR ID's digits (leading
    zeros ignored), and the names agree. If the ID is unknown, the name is
    tried: a unique match is used and flagged. Nothing is linked on a guess.
  * Personnel Action Forms change the roster only when every approval on the
    form is signed ("A form takes effect only when all three approvals are
    signed"). An approved transfer starts a new assignment on its effective
    date; the roster may not show it yet, and that is flagged.
  * Each employee's assignments (department, building, shift, from, to) are
    what labor hours and costs are attributed by, day by day.

Pure function of plain records, so it is tested without a database.
"""

from __future__ import annotations

import collections
import datetime as dt
import re
from dataclasses import dataclass, field

from app.resolve import schema as core
from app.resolve.exceptions import Flags
from app.resolve.names import PersonName, person_name, same_person
from app.resolve.paf import PafForm


@dataclass(frozen=True)
class HrRecord:
    employee_id: str
    first_name: str
    last_name: str
    middle_initial: str | None
    job_class: str | None
    union_member: bool
    department: str | None
    shift: str | None
    employment_type: str | None
    hire_date: dt.date | None
    status: str | None
    termination_date: dt.date | None
    primary_language: str | None
    sick_days_remaining: int | None
    sick_days_as_of: dt.date | None
    clinic_day_used: bool | None
    ref: str


@dataclass(frozen=True)
class SystemPerson:
    """A person as another system knows them."""
    source: str             # payroll, dispatch or timeclock
    key: str                # that system's id for them: payroll id, worker id, badge
    name: str
    linked_id: str | None   # the HR employee id it claims to be, in any format
    status: str | None
    ref: str


@dataclass(frozen=True)
class BudgetLine:
    building_name: str | None  # resolved from the budget's own spelling (step 2)
    building_alias: str        # as the budget writes it
    name: str
    ref: str


@dataclass
class EmployeeSources:
    hr: list[HrRecord] = field(default_factory=list)
    people: list[SystemPerson] = field(default_factory=list)
    budget: list[BudgetLine] = field(default_factory=list)
    forms: dict[str, PafForm] = field(default_factory=dict)   # file name -> transcription


def id_digits(value: str | None) -> str | None:
    """"E10044", "10044" and "0010044" all -> "10044"."""
    digits = re.sub(r"\D", "", value or "").lstrip("0")
    return digits or None


def resolve_employees(sources: EmployeeSources, departments: list[dict],
                      period_end: dt.date) -> tuple[dict, Flags]:
    """departments: rows of core.department (step 2). Returns (rows, flags)."""
    flags = Flags()
    building_of = {d["department_code"]: d["building_name"] for d in departments}

    employees = _employees(sources.hr, flags)
    aliases = _link_people(sources.people, employees, flags)
    transfers, actions = _apply_forms(sources.forms, employees, building_of, period_end, flags)
    assignments = _assignments(employees, transfers, building_of)

    # Each employee's department and building at the end of the period.
    for emp in employees.values():
        current = _assignment_on(assignments[emp["employee_id"]], period_end)
        emp["department_code"] = current["department_code"] if current else emp["department_code"]
        emp["building_name"] = building_of.get(emp["department_code"])
        emp["shift"] = current["shift"] if current else emp["shift"]

    _check_payroll(sources.people, employees, aliases, flags)
    aliases += _link_budget(sources.budget, employees, period_end, flags)

    for emp in employees.values():
        emp.pop("_name")
    return {
        core.employee: list(employees.values()),
        core.employee_alias: aliases,
        core.employee_assignment: [a for rows in assignments.values() for a in rows],
        core.personnel_action: actions,
    }, flags


# --- The roster ------------------------------------------------------------------

def _employees(hr: list[HrRecord], flags: Flags) -> dict[str, dict]:
    employees: dict[str, dict] = {}
    for rec in hr:
        if rec.employee_id in employees:
            flags.add("hr_roster", rec.ref, f"Employee ID {rec.employee_id} appears twice in the roster",
                      "Second row ignored", 0.3)
            continue
        employees[rec.employee_id] = {
            "employee_id": rec.employee_id, "payroll_id": None,
            "first_name": rec.first_name, "last_name": rec.last_name,
            "middle_initial": rec.middle_initial,
            "full_name": f"{rec.first_name} {rec.last_name.title()}",
            "job_class": rec.job_class, "union_member": rec.union_member,
            "rate_group": "UNION" if rec.union_member else "NON_UNION",
            "employment_type": rec.employment_type,
            "department_code": rec.department, "roster_department_code": rec.department,
            "building_name": None, "shift": rec.shift,
            "hire_date": rec.hire_date, "status": rec.status,
            "termination_date": rec.termination_date, "payroll_status": None,
            "primary_language": rec.primary_language,
            "sick_days_remaining": rec.sick_days_remaining, "sick_days_as_of": rec.sick_days_as_of,
            "clinic_day_used": rec.clinic_day_used, "source_ref": rec.ref,
            "_name": person_name(f"{rec.last_name}, {rec.first_name}"),
        }
    return employees


# --- Other systems' records --------------------------------------------------------

def _alias(source, key, employee_id, method, confidence, ref) -> dict:
    return {"source": source, "alias": key, "employee_id": employee_id,
            "match_method": method, "confidence": confidence, "source_ref": ref}


def _by_name(name: PersonName | None, employees: dict, taken: set[str]) -> list[str]:
    """Employees not yet linked in this source whose name agrees with `name`."""
    if name is None:
        return []
    return [e["employee_id"] for e in employees.values()
            if e["employee_id"] not in taken and same_person(name, e["_name"])]


def _link_people(people: list[SystemPerson], employees: dict, flags: Flags) -> list[dict]:
    by_digits = {id_digits(e): e for e in employees}
    aliases: list[dict] = []
    taken = collections.defaultdict(set)  # source -> employee ids already linked
    unresolved: list[SystemPerson] = []

    # First pass: links by ID. Done for everyone first, so a name fallback in
    # the second pass can never take an employee another record links to.
    for person in people:
        employee_id = by_digits.get(id_digits(person.linked_id))
        if employee_id is None:
            unresolved.append(person)
            continue
        name = person_name(person.name)
        agreement = same_person(name, employees[employee_id]["_name"]) if name else None
        if agreement is None:
            flags.add(person.source, person.ref,
                      f"{person.key} carries ID {person.linked_id} ({employees[employee_id]['full_name']}) "
                      f"but the name is {person.name!r}",
                      "Linked by ID; the name needs checking", 0.5)
        aliases.append(_alias(person.source, person.key, employee_id, "ID",
                              1.0 if agreement else 0.5, person.ref))
        taken[person.source].add(employee_id)

    # Second pass: the ID matched nobody; try the name.
    for person in unresolved:
        candidates = _by_name(person_name(person.name), employees, taken[person.source])
        claimed = f"ID {person.linked_id}" if person.linked_id else "no ID"
        if len(candidates) == 1:
            [employee_id] = candidates
            flags.add(person.source, person.ref,
                      f"{person.key} ({person.name}) has {claimed}, which is not in the HR roster",
                      f"Linked by name to {employee_id}, the only employee of that name", 0.8)
            aliases.append(_alias(person.source, person.key, employee_id, "NAME", 0.8, person.ref))
            taken[person.source].add(employee_id)
        else:
            issue = "fits several employees" if candidates else "matches no employee"
            flags.add(person.source, person.ref,
                      f"{person.key} ({person.name}) has {claimed} and its name {issue}",
                      "Not linked; its records are not attributed to an employee", 0.3)

    for alias in aliases:
        if alias["source"] == "payroll":
            employees[alias["employee_id"]]["payroll_id"] = alias["alias"]
    return aliases


def _check_payroll(people: list[SystemPerson], employees: dict, aliases: list[dict], flags: Flags) -> None:
    """Payroll must know every employee, in the same status as HR."""
    linked = {a["alias"]: a["employee_id"] for a in aliases if a["source"] == "payroll"}
    for person in people:
        if person.source != "payroll" or person.key not in linked:
            continue
        emp = employees[linked[person.key]]
        emp["payroll_status"] = person.status
        if person.status != emp["status"]:
            flags.add("payroll", person.ref,
                      f"{emp['full_name']} ({emp['employee_id']}) is {emp['status']} in HR "
                      f"but {person.status} in payroll",
                      "HR status used; absences cannot be posted while payroll is not ACTIVE"
                      if person.status != "ACTIVE" else "HR status used", 0.9)
    for emp in employees.values():
        if emp["payroll_id"] is None and emp["status"] == "ACTIVE":
            flags.add("payroll", emp["employee_id"],
                      f"{emp['full_name']} is active in HR but has no payroll record",
                      "Absences for this employee cannot be posted", 0.5)


def _link_budget(budget: list[BudgetLine], employees: dict, period_end: dt.date, flags: Flags) -> list[dict]:
    """The labor budget names people per building. It is a plan, so a mismatch
    with the records is reported, never used to change them."""
    aliases = []
    for line in budget:
        candidates = _by_name(person_name(line.name), employees, set())
        if len(candidates) > 1:  # e.g. two Maria Gonzalez: the building decides
            in_building = [c for c in candidates if employees[c]["building_name"] == line.building_name]
            candidates = in_building or candidates
        if len(candidates) != 1:
            flags.add("labor_budget", line.ref,
                      f"Budget line for {line.name!r} at {line.building_alias} "
                      f"{'fits several employees' if candidates else 'matches no employee'}",
                      "Not linked", 0.4)
            continue
        emp = employees[candidates[0]]
        aliases.append(_alias("labor_budget", f"{line.building_alias}|{line.name}", emp["employee_id"],
                              "NAME", 1.0, line.ref))
        if emp["termination_date"] and emp["termination_date"] <= period_end:
            flags.add("labor_budget", line.ref,
                      f"Budget still lists {emp['full_name']}, terminated {emp['termination_date']}",
                      "Budget is out of date; actual staffing comes from HR and the clock", 0.9)
        elif emp["building_name"] != line.building_name:
            flags.add("labor_budget", line.ref,
                      f"Budget places {emp['full_name']} at {line.building_name}; the records place "
                      f"them at {emp['building_name'] or 'no single building (float pool)'}",
                      "Budget is out of date; the records are used", 0.9)
    return aliases


# --- Personnel Action Forms ------------------------------------------------------

def _date(value: str | None) -> dt.date | None:
    try:
        return dt.date.fromisoformat(value) if value else None
    except ValueError:
        return None


@dataclass(frozen=True)
class Transfer:
    effective: dt.date
    from_department: str | None
    to_department: str
    shift: str | None
    file_name: str


def _form_employee(form: PafForm, employees: dict) -> str | None:
    """The employee a form is about: its ID if the name agrees, else a unique name."""
    name = person_name(form.employee_name)
    by_digits = {id_digits(e): e for e in employees}
    employee_id = by_digits.get(id_digits(form.employee_id))
    if employee_id and name and same_person(name, employees[employee_id]["_name"]):
        return employee_id
    candidates = _by_name(name, employees, set())
    return candidates[0] if len(candidates) == 1 else None


def _apply_forms(forms: dict[str, PafForm], employees: dict, building_of: dict,
                 period_end: dt.date, flags: Flags) -> tuple[dict, list[dict]]:
    transfers: dict[str, list[Transfer]] = collections.defaultdict(list)
    actions = []

    for file_name, form in sorted(forms.items(), key=lambda kv: kv[1].effective_date or ""):
        employee_id = _form_employee(form, employees)
        effective = _date(form.effective_date)
        unsigned = [a.role for a in form.approvals if not (a.signer and a.date)]
        approved = bool(form.approvals) and not unsigned
        row = {"file_name": file_name, "action": form.action, "employee_id": employee_id,
               "employee_name": form.employee_name, "effective_date": effective,
               "approved": approved, "applied": False, "outcome": None}
        actions.append(row)

        def outcome(text, issue=None, confidence=1.0):
            row["outcome"] = text
            if issue:
                flags.add("personnel_action_forms", file_name, issue, text, confidence)

        who = f"{form.employee_name} ({employee_id or form.employee_id})"
        if employee_id is None:
            outcome("Not applied", f"{form.action} form for {form.employee_name} ({form.employee_id}) "
                    "matches no employee in the roster", 0.3)
            continue
        if effective is None:
            outcome("Not applied", f"{form.action} form for {who} has no readable effective date", 0.3)
            continue
        if not approved:
            missing = ", ".join(unsigned) if form.approvals else "every approval"
            outcome("Not applied: a form takes effect only when all its approvals are signed",
                    f"{form.action.title().replace('_', ' ')} for {who} effective {effective} "
                    f"is not signed by {missing}")
            continue
        if effective > period_end:
            outcome(f"Not applied: effective {effective}, after the period")
            continue

        emp = employees[employee_id]
        if form.action == "TRANSFER":
            to_dept = form.to_location.department if form.to_location else None
            from_dept = form.from_location.department if form.from_location else None
            if to_dept not in building_of:
                outcome("Not applied", f"Transfer for {who} is to department {to_dept!r}, which is unknown", 0.3)
                continue
            shift = (form.to_location.shift or "").upper() or None
            transfers[employee_id].append(Transfer(effective, from_dept, to_dept, shift, file_name))
            row["applied"] = True
            if emp["department_code"] == to_dept:
                outcome(f"Applied from {effective}; the roster already shows department {to_dept}")
            elif from_dept in (None, emp["department_code"]):
                outcome(f"Applied: department {to_dept} from {effective}",
                        f"Roster still shows {who} in department {emp['department_code']}, "
                        f"but an approved transfer to {to_dept} took effect {effective}")
            else:
                outcome(f"Applied: department {to_dept} from {effective}",
                        f"Transfer for {who} is from department {from_dept}, "
                        f"but the roster shows {emp['department_code']}", 0.5)

        elif form.action == "TERMINATION":
            last_day = _date(form.last_day_worked) or effective
            row["applied"] = True
            if emp["status"] == "TERMINATED" and emp["termination_date"] == last_day:
                outcome("Applied; the roster already shows it")
            else:
                emp["status"], emp["termination_date"] = "TERMINATED", last_day
                outcome(f"Applied: terminated, last day {last_day}",
                        f"Roster does not show the approved termination of {who} on {last_day}")

        elif form.action == "NEW_HIRE":
            row["applied"] = True
            if emp["hire_date"] == effective:
                outcome("Applied; the roster already shows it")
            else:
                outcome("Roster hire date kept",
                        f"New hire form for {who} is effective {effective}, "
                        f"the roster says hired {emp['hire_date']}", 0.7)
        else:
            outcome("Not applied automatically",
                    f"{form.action} form for {who} needs a person to apply it", 0.4)

    return transfers, actions


# --- Assignments -------------------------------------------------------------------

def _assignments(employees: dict, transfers: dict, building_of: dict) -> dict[str, list[dict]]:
    """Each employee's departments over time, from the roster and approved transfers.

    The first assignment runs from the hire date; each transfer closes the one
    before it on the day before its effective date. The last one runs to the
    termination date, or stays open.
    """
    result = {}
    for employee_id, emp in employees.items():
        moves = sorted(transfers.get(employee_id, []), key=lambda t: t.effective)
        department = (moves[0].from_department or emp["department_code"]) if moves else emp["department_code"]
        segments = [{"department_code": department, "shift": emp["shift"],
                     "start_date": emp["hire_date"], "source": "hr_roster"}]
        for move in moves:
            segments[-1]["end_date"] = move.effective - dt.timedelta(days=1)
            segments.append({"department_code": move.to_department,
                             "shift": move.shift or segments[-1]["shift"],
                             "start_date": move.effective, "source": move.file_name})
        segments[-1]["end_date"] = emp["termination_date"]
        for seg in segments:
            seg.update(employee_id=employee_id, building_name=building_of.get(seg["department_code"]))
        result[employee_id] = segments
    return result


def _assignment_on(segments: list[dict], day: dt.date) -> dict | None:
    for seg in segments:
        if (seg["start_date"] is None or seg["start_date"] <= day) and \
                (seg["end_date"] is None or day <= seg["end_date"]):
            return seg
    return segments[-1] if segments else None

"""Turn read call-outs into coded absences, with deterministic rules only.

Sources: Article 14 of the union agreement and the Employer payroll coding
guide (docs/union_rules.pdf of the package). In order:

1. When the call-out was received (14.2: "Notice is measured from the time the
   call-out is received"):
     phone call             the time reception logged it
     voicemail              the phone system's "VM Received" time, not when
                            reception transcribed it the next morning
     voicemail, no stamp    unknown: the employee's own stated time, or the
                            transcription time, and the absence goes to review
                            if the two would give different codes
     managers' chat         the message time, or the earlier time the manager
                            says the employee texted ("texted me around 10:32")
2. Which days: "today/tonight/tomorrow/on Tuesday" counted from that time. A
   call between midnight and 05:00 means the coming day for "today" and
   "tomorrow" alike: someone calling at 00:25 about "tomorrow" means the shift
   later that same day.
3. Which employee: the name, narrowed when several employees share it by the
   building named, then the shift named, then who did not punch in that day.
4. Duplicates: one absence per employee per date. The earliest report counts
   (notice runs from the first time the company heard).
5. The code, per employee in date order (the balance used earlier in the
   month reduces later absences), in the guide's order: eligibility, then
   notice, then balance.
6. Anything a person must look at is held for review with the reason. Only
   absences with no reason to hold are written to payroll (Part B6).
"""

from __future__ import annotations

import collections
import datetime as dt
from dataclasses import dataclass, field

from app.callouts.extract import Callout
from app.resolve import schema as core
from app.resolve.attendance import SHIFTS
from app.resolve.exceptions import Flags
from app.resolve.names import match_name, person_name, same_person

SHIFT_START = dict(SHIFTS)
NOTICE = dt.timedelta(hours=4)            # 14.2
PROBATION_DAYS = 90                       # 14.3
BEREAVEMENT_DAYS = 3                      # 14.5
EARLY_MORNING = dt.time(5, 0)             # before this, "tomorrow" is the coming day
STATED_TIME_MARGIN = dt.timedelta(minutes=30)  # "about 11" means 10:30 to 11:30
# 14.5: spouse, domestic partner, child, parent, sibling or grandparent.
IMMEDIATE_FAMILY = {"spouse", "wife", "husband", "partner", "domestic partner", "child", "son", "daughter",
                    "parent", "father", "mother", "dad", "mom", "sibling", "brother", "sister",
                    "grandparent", "grandfather", "grandmother", "grandpa", "grandma"}
WEEKDAYS = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]


@dataclass(frozen=True)
class Report:
    """One message, with its reading and the times we know for it."""
    source: str                       # reception_log or area_manager_chat
    source_ref: str                   # log row number, or chat timestamp as written
    logged_at: dt.datetime            # when the message was logged or posted
    channel: str                      # PHONE, VOICEMAIL or CHAT
    voicemail_at: dt.datetime | None  # the phone system's voicemail time, if recorded
    callout: Callout
    caller: str | None = None         # the log's caller field


@dataclass
class Received:
    at: dt.datetime
    basis: str                        # PHONE, VOICEMAIL_TIMESTAMP, CHAT, MANAGER_STATED, EMPLOYEE_STATED, LOGGED
    alternative: dt.datetime | None = None  # the other possible time, when uncertain
    certain: bool = True


@dataclass
class Absence:
    report: Report
    received: Received
    employee_id: str | None
    match: str                        # how the employee was found
    shift_date: dt.date | None
    shift: str | None
    building: str | None
    reason: str
    holds: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)
    code: str | None = None
    notice_hours: float | None = None


def received_time(report: Report) -> Received:
    c = report.callout
    stated = _stated(report.logged_at.date(), c.stated_contact_time)
    if report.channel == "PHONE":
        return Received(report.logged_at, "PHONE")
    if report.channel == "VOICEMAIL":
        if report.voicemail_at:
            return Received(report.voicemail_at, "VOICEMAIL_TIMESTAMP")
        if stated and stated <= report.logged_at:
            # Only the employee says when they called: keep the logged time as
            # the alternative, and let the decision show whether it matters.
            return Received(stated, "EMPLOYEE_STATED", alternative=report.logged_at, certain=False)
        return Received(report.logged_at, "LOGGED", certain=False)
    # Chat: the manager may say when the employee actually texted them.
    if stated and stated <= report.logged_at:
        return Received(stated, "MANAGER_STATED")
    return Received(report.logged_at, "CHAT")


def _stated(day: dt.date, hhmm: str | None) -> dt.datetime | None:
    try:
        return dt.datetime.combine(day, dt.time.fromisoformat(hhmm)) if hhmm else None
    except ValueError:
        return None


def absence_dates(callout: Callout, received: dt.datetime) -> list[dt.date]:
    """The dates the message's day references point to."""
    base = received.date()
    early = received.time() < EARLY_MORNING
    dates = []
    for ref in callout.days:
        if ref.when in ("TODAY", "TONIGHT"):
            dates.append(base)
        elif ref.when == "TOMORROW":
            dates.append(base if early else base + dt.timedelta(days=1))
        elif ref.when == "WEEKDAY" and ref.weekday:
            ahead = (WEEKDAYS.index(ref.weekday) - base.weekday()) % 7 or 7  # the next one, never today
            dates.append(base + dt.timedelta(days=ahead))
        elif ref.when == "DATE" and ref.date:
            try:
                dates.append(dt.date.fromisoformat(ref.date))
            except ValueError:
                pass
    return sorted(set(dates))


class People:
    """Finding the employee a message is about, on a given day."""

    def __init__(self, employees: dict[str, dict], assignments: list[dict], attendance: list[dict],
                 building_names: list[str]):
        self.employees = employees
        self.by_employee = collections.defaultdict(list)
        for a in assignments:
            self.by_employee[a["employee_id"]].append(a)
        self.worked = {(a["employee_id"], a["shift_date"]) for a in attendance}
        self.building_names = building_names
        self.names = {e: person_name(f"{emp['last_name']}, {emp['first_name']}") for e, emp in employees.items()}

    def assignment(self, employee_id: str, day: dt.date) -> dict | None:
        for a in self.by_employee[employee_id]:
            if (a["start_date"] is None or a["start_date"] <= day) and (a["end_date"] is None or day <= a["end_date"]):
                return a
        return None

    def find(self, written: str | None, day: dt.date | None, building_written: str | None,
             shift_written: str | None) -> tuple[str | None, str]:
        """(employee id, how it was matched) or (None, why not)."""
        if not written:
            return None, "no name in the message"
        name = person_name(written)
        if name:
            candidates = [e for e, n in self.names.items() if n and same_person(name, n)]
            how = "NAME"
        else:  # a first name only, as managers write in the chat
            first = written.strip().split()[0].upper()
            candidates = [e for e, n in self.names.items() if n and n.first == first]
            how = "FIRST_NAME"
        if len(candidates) > 1 and building_written and day:
            match = match_name(building_written, self.building_names)
            if match:
                here = [e for e in candidates if (a := self.assignment(e, day)) and a["building_name"] == match.name]
                candidates, how = here or candidates, how + "+BUILDING"
        if len(candidates) > 1 and shift_written and day:
            on_shift = [e for e in candidates if (a := self.assignment(e, day)) and a["shift"] == shift_written]
            candidates, how = on_shift or candidates, how + "+SHIFT"
        if len(candidates) > 1 and day:
            absent = [e for e in candidates if (e, day) not in self.worked]
            if len(absent) == 1:
                candidates, how = absent, how + "+NO_PUNCHES"
        if len(candidates) == 1:
            return candidates[0], how
        return None, (f"{written!r} fits {len(candidates)} employees" if candidates
                      else f"{written!r} matches no employee")


def interpret(reports: list[Report], people: People) -> tuple[list[Absence], list[dict], Flags]:
    """Each report into zero or more absences (one per day it names)."""
    flags = Flags()
    absences: list[Absence] = []
    messages = []
    for report in reports:
        c = report.callout
        received = received_time(report)
        row = {"source": report.source, "source_ref": report.source_ref, "logged_at": report.logged_at,
               "received_at": received.at, "received_basis": received.basis, "kind": c.kind,
               "employee_name": c.employee_name or report.caller, "reason": c.reason,
               "reason_detail": c.reason_detail, "employee_id": None, "outcome": None}
        messages.append(row)
        if c.kind != "ABSENCE":
            row["outcome"] = {"LATE_ARRIVAL": "Not an absence: running late",
                              "CONFIRMATION": "Confirms an earlier call-out; no new absence",
                              "OTHER": "Not an absence"}[c.kind]
            continue
        dates = absence_dates(c, received.at)
        name = c.employee_name or report.caller
        if not dates:
            employee_id, how = people.find(name, None, c.building_mentioned, c.shift_mentioned)
            absences.append(Absence(report, received, employee_id, how, None, None, None, c.reason,
                                    holds=["the message names no day that can be dated"]))
            row["outcome"] = "Held: no date"
            continue
        for day in dates:
            employee_id, how = people.find(name, day, c.building_mentioned, c.shift_mentioned)
            absence = Absence(report, received, employee_id, how, day, None, None, c.reason)
            if employee_id is None:
                absence.holds.append(f"employee not identified: {how}")
            else:
                row["employee_id"] = employee_id
                a = people.assignment(employee_id, day)
                absence.building = a["building_name"] if a else None
                shift = a["shift"] if a else None
                absence.shift = shift if shift in SHIFT_START else c.shift_mentioned
                if absence.shift is None:
                    absence.holds.append("the shift cannot be told from the roster or the message")
            absences.append(absence)
        row["outcome"] = f"{len(dates)} absence(s)"
    return absences, messages, flags


def merge_duplicates(absences: list[Absence]) -> list[Absence]:
    """One absence per employee and date: the earliest report wins, later
    ones are kept as duplicates. Reports that disagree on the reason are held."""
    kept: dict[tuple, Absence] = {}
    loose = []
    for absence in sorted(absences, key=lambda a: a.received.at):
        if absence.employee_id is None or absence.shift_date is None:
            loose.append(absence)
            continue
        key = (absence.employee_id, absence.shift_date)
        first = kept.get(key)
        if first is None:
            kept[key] = absence
            continue
        first.duplicates.append(f"{absence.report.source} {absence.report.source_ref}")
        if absence.reason != first.reason:
            first.holds.append(f"reports disagree on the reason ({first.reason} and {absence.reason})")
    return list(kept.values()) + loose


@dataclass
class Balance:
    sick_days: int
    clinic_used: bool


def code_absences(absences: list[Absence], employees: dict[str, dict], attendance: list[dict],
                  period: dict) -> None:
    """Assign each absence its payroll code and the holds a person must clear.
    Works in date order per employee, so sick days are used up in order."""
    worked = {(a["employee_id"], a["shift_date"], a["shift"]) for a in attendance}
    balances: dict[str, Balance] = {}
    bereavement_days = collections.Counter()

    for absence in sorted(absences, key=lambda a: (a.shift_date or dt.date.max, a.received.at)):
        emp = employees.get(absence.employee_id) if absence.employee_id else None
        if emp is None or absence.shift_date is None or absence.shift is None:
            continue
        day = absence.shift_date
        if not (period["start_date"] <= day <= period["end_date"]):
            absence.holds.append(f"{day} is outside the period")
        if day.weekday() >= 5:
            absence.holds.append(f"{day} is a {day:%A}; shifts run Monday to Friday")
        if (emp["hire_date"] and day < emp["hire_date"]) or (emp["termination_date"] and day > emp["termination_date"]):
            absence.holds.append(f"not employed on {day}")
        if (emp["employee_id"], day, absence.shift) in worked:
            absence.holds.append("reported absent, but punched in for that shift")
        if not emp["payroll_id"]:
            absence.holds.append("no payroll record")
        elif emp["payroll_status"] != "ACTIVE":
            absence.holds.append(f"payroll record is {emp['payroll_status']}")

        balance = balances.setdefault(emp["employee_id"], Balance(
            sick_days=emp["sick_days_remaining"] or 0, clinic_used=bool(emp["clinic_day_used"])))
        start = dt.datetime.combine(day, SHIFT_START[absence.shift])
        absence.notice_hours = round((start - absence.received.at).total_seconds() / 3600, 2)

        code = _code(absence, emp, balance, start, absence.received.at, bereavement_days)
        if not absence.received.certain:
            # The received time is uncertain: if the other possible time
            # gives a different code, a person must decide.
            other = absence.received.alternative or absence.received.at
            if absence.received.basis == "EMPLOYEE_STATED":
                other_codes = {_code(absence, emp, Balance(balance.sick_days, balance.clinic_used), start, t,
                                     collections.Counter(bereavement_days), dry=True)
                               for t in (absence.received.at - STATED_TIME_MARGIN,
                                         absence.received.at + STATED_TIME_MARGIN, other)}
            else:
                # No time at all but the transcription's: had it been received
                # well before, would the code change?
                other = absence.received.at - dt.timedelta(days=1)
                other_codes = {_code(absence, emp, Balance(balance.sick_days, balance.clinic_used), start, other,
                                     collections.Counter(bereavement_days), dry=True)}
            if other_codes - {code}:
                absence.holds.append(
                    f"the time the call-out was received is not recorded ({absence.received.basis.lower()} "
                    f"{absence.received.at:%H:%M}); another plausible time would make it "
                    f"{sorted(other_codes - {code})[0]} instead of {code}")
        absence.code = code


def _code(absence: Absence, emp: dict, balance: Balance, start: dt.datetime, received: dt.datetime,
          bereavement_days: collections.Counter, dry: bool = False) -> str | None:
    """The payroll code under the coding guide. `dry` leaves balances alone."""
    union = bool(emp["union_member"]) and emp["employment_type"] != "TEMP"   # 14.10
    probation_done = emp["hire_date"] is None or \
        (absence.shift_date - emp["hire_date"]).days >= PROBATION_DAYS       # 14.3
    notice_ok = start - received >= NOTICE                                   # 14.2

    reason = absence.reason
    if reason == "SICK":
        if not (union and probation_done):
            return "SKU"
        if not notice_ok:
            return "LTN"
        if balance.sick_days > 0:
            if not dry:
                balance.sick_days -= 1
            return "SKP"
        return "SKU"
    if reason == "CLINIC":
        if not union or balance.clinic_used:
            return "PER"   # a clinic visit by an employee not eligible for a clinic day
        if not notice_ok:
            return "LTN"
        if not dry:
            balance.clinic_used = True
        return "CLN"
    if reason == "BEREAVEMENT":
        relation = (absence.report.callout.bereavement_relation or "").lower().strip()
        if not dry:
            bereavement_days[emp["employee_id"]] += 1
            if relation not in IMMEDIATE_FAMILY:
                absence.holds.append(f"bereavement for {relation or 'an unstated relation'}: not immediate family")
            if bereavement_days[emp["employee_id"]] > BEREAVEMENT_DAYS:
                absence.holds.append("more than three bereavement days")
        return "BRV" if notice_ok else "LTN"
    if reason == "JURY_DUTY":
        return "JRY"     # 14.6: no notice requirement
    if reason == "FAMILY_EMERGENCY":
        return "FEM"
    if reason == "PERSONAL":
        return "PER"
    if not dry:
        absence.holds.append("the reason for the absence is not stated")
    return None


def decide(reports: list[Report], employees: dict[str, dict], assignments: list[dict], attendance: list[dict],
           building_names: list[str], period: dict) -> tuple[dict, Flags]:
    people = People(employees, assignments, attendance, building_names)
    absences, messages, flags = interpret(reports, people)
    absences = merge_duplicates(absences)
    code_absences(absences, employees, attendance, period)

    rows = []
    for a in sorted(absences, key=lambda a: (a.shift_date or dt.date.max, a.employee_id or "")):
        emp = employees.get(a.employee_id) if a.employee_id else None
        holds = list(dict.fromkeys(a.holds))
        rows.append({
            "source": a.report.source, "source_ref": a.report.source_ref,
            "employee_id": a.employee_id, "payroll_id": emp["payroll_id"] if emp else None,
            "employee_match": a.match, "shift_date": a.shift_date, "shift": a.shift,
            "building_name": a.building, "reason": a.reason,
            "reason_detail": a.report.callout.reason_detail, "code": a.code,
            "received_at": a.received.at, "received_basis": a.received.basis,
            "notice_hours": a.notice_hours, "duplicates": "; ".join(a.duplicates) or None,
            "decision": "HOLD" if holds else "WRITE", "hold_reason": "; ".join(holds) or None,
            "confidence": _confidence(a, holds),
        })
        if holds:
            flags.add(a.report.source, a.report.source_ref,
                      f"Absence of {emp['full_name'] if emp else a.report.callout.employee_name or 'unknown'}"
                      f" on {a.shift_date or 'an unknown date'} held: {'; '.join(holds)}",
                      "Held for review; not written to payroll", _confidence(a, holds))
    return {core.callout_message: messages, core.absence: rows}, flags


def _confidence(absence: Absence, holds: list[str]) -> float:
    """How sure we are of the code, for the review queue and exceptions."""
    if absence.employee_id is None or absence.code is None:
        return 0.2
    score = {"NAME": 1.0}.get(absence.match.split("+")[0], 0.9)
    if "+NO_PUNCHES" in absence.match:
        score = min(score, 0.8)
    if not absence.received.certain:
        score = min(score, 0.6)
    if holds:
        score = min(score, 0.5)
    return round(score, 2)

"""Tie labor to finance: rebuild the ledger's labor cost from the operational
records, department by department and week by week, and explain every
difference.

What the ledger's labor accounts hold, worked out from the data and the KPI
definitions (an account is recognised by its name, not its number):

    straight time   8 paid hours x base rate, for every shift worked
    overtime        the half-time premium, 8 x base rate x 0.5, for every
                    coverage shift filled on overtime (the straight half is
                    already in straight time)
    paid leave      8 x base rate for every day paid but not worked: a call-out
                    coded with a paid payroll code (Part B5), or a vacation day
                    dispatch covered
    burden          payroll taxes and union benefits: the employee's burden x
                    all three kinds of wages, rounded once per cell

Which department a shift is charged to:
  * a coverage shift (a filled dispatch posting the employee punched for):
    the department of the building where it was worked;
  * any other shift: the employee's department that day, from the roster as
    updated by approved personnel forms.

Shifts punched after an employee's termination are not paid, so they are not
rebuilt (they are flagged by the attendance step).

A paid leave day is charged to the employee's department that day, like
any shift not worked on coverage.

Every cell that does not tie is explained if a known cause accounts for it
exactly:
  * the ledger charging an employee to the department the roster had before
    an approved transfer;
  * the ledger paying an absence our rules held for review (it is in the
    review queue; the ledger already treats it as paid).
Anything else is flagged as unexplained.
"""

from __future__ import annotations

import collections
import datetime as dt
from decimal import Decimal

from app.resolve import schema as core
from app.resolve.attendance import PAID_HOURS
from app.resolve.exceptions import Flags

SOURCE = "labor_tieout"
CENT = Decimal("0.01")
OVERTIME_PREMIUM = Decimal("0.5")

# How an account's name tells what it holds.
ACCOUNT_KINDS = (("STRAIGHT", "straight_time"), ("OVERTIME", "overtime_premium"),
                 ("LEAVE", "paid_leave"), ("TAX", "burden"), ("BENEFIT", "burden"))
REBUILT = {"straight_time", "overtime_premium", "paid_leave", "burden"}

# Dispatch posting reasons that mean the absent employee was on paid leave.
PAID_LEAVE_POSTINGS = {"VACATION"}


def account_kind(account_name: str) -> str | None:
    name = (account_name or "").upper()
    return next((kind for word, kind in ACCOUNT_KINDS if word in name), None)


def week_ending(day: dt.date) -> dt.date:
    """The Sunday that closes the ledger week a day falls in."""
    return day + dt.timedelta(days=6 - day.weekday())


def paid_leave_days(absences: list[dict], coverage: list[dict], paid_codes: set[str]) -> list[dict]:
    """Days paid but not worked, one per employee and date (D-050):
      * call-outs coded with a payroll code that is paid (core.absence,
        Part B5). One held for review is kept and marked `held`: it is not
        rebuilt, but it can explain a ledger that paid it;
      * vacation days: postings dispatch opened because the employee was on
        vacation, unless the posting was cancelled.
    A call-out and a vacation on the same day count once."""
    days: dict[tuple, dict] = {}
    for a in absences:
        if a["code"] in paid_codes and a["employee_id"] and a["shift_date"]:
            days.setdefault((a["employee_id"], a["shift_date"]), {
                "employee_id": a["employee_id"], "shift_date": a["shift_date"], "held": a["decision"] != "WRITE",
                "ref": f"{a['source']} {a['source_ref']} ({a['code']})"})
    for c in coverage:
        if c["reason"] in PAID_LEAVE_POSTINGS and c["status"] != "CANCELLED" and c["absent_employee_id"]:
            days.setdefault((c["absent_employee_id"], c["shift_date"]), {
                "employee_id": c["absent_employee_id"], "shift_date": c["shift_date"], "held": False,
                "ref": f"posting {c['posting_id']} ({c['reason'].lower()})"})
    return sorted(days.values(), key=lambda d: (d["shift_date"], d["employee_id"]))


class _Cells:
    """Rebuilt amounts by (department, week, kind of account). Burden is the
    employee's burden rate on every wage amount, summed unrounded and rounded
    once per cell."""

    def __init__(self):
        self.amounts = collections.defaultdict(Decimal)
        self.burden = collections.defaultdict(Decimal)

    def add(self, dept, week, kind, amount: Decimal, burden_rate: Decimal) -> None:
        self.amounts[(dept, week, kind)] += amount
        self.burden[(dept, week)] += amount * burden_rate

    def totals(self) -> dict:
        totals = dict(self.amounts)
        for (dept, week), amount in self.burden.items():
            totals[(dept, week, "burden")] = amount.quantize(CENT)
        return totals


class Rates:
    """Base hourly rate and burden for an employee on a date."""

    def __init__(self, wage_rates: list[dict], burdens: list[dict]):
        self.wages = collections.defaultdict(list)
        for r in wage_rates:
            self.wages[(r["classification"], r["rate_group"])].append((r["effective_date"], r["hourly_rate"]))
        for dated in self.wages.values():
            dated.sort()
        self.burden = {b["rate_group"]: b["burden"] for b in burdens}

    def base_rate(self, emp: dict, day: dt.date) -> Decimal | None:
        dated = self.wages.get((emp["job_class"], emp["rate_group"]), [])
        in_force = [rate for effective, rate in dated if effective <= day]
        return in_force[-1] if in_force else None


def tie_out_labor(attendance: list[dict], coverage: list[dict], employees: dict[str, dict],
                  assignments: list[dict], departments: list[dict], rates: Rates,
                  ledger: list[dict], period: dict, leave_days: list[dict] = ()) -> tuple[dict, Flags]:
    """ledger: rows of raw.gl_labor_line. leave_days: paid_leave_days().
    Returns (rows, flags)."""
    flags = Flags()
    dept_of_building = {d["building_name"]: d["department_code"] for d in departments if d["building_name"]}
    by_employee = collections.defaultdict(list)
    for a in assignments:
        by_employee[a["employee_id"]].append(a)
    covered = {(c["covering_employee_id"], c["shift_date"], c["shift"]): c
               for c in coverage if c["status"] == "FILLED" and c["covering_employee_id"]}

    rebuilt = _Cells()      # what the records say
    as_roster = _Cells()    # the same, charging the roster's department (before transfers)
    with_held = _Cells()    # the same as rebuilt, plus paid absences held for review
    held_refs = collections.defaultdict(list)   # (dept, week) -> held absences charged there
    roster_moves = collections.defaultdict(lambda: collections.defaultdict(Decimal))  # emp -> (from,to) -> $
    unpriced = collections.Counter()

    for shift in attendance:
        day = shift["shift_date"]
        if not (period["start_date"] <= day <= period["end_date"]):
            continue
        emp = employees[shift["employee_id"]]
        if emp["termination_date"] and day > emp["termination_date"]:
            continue  # not employed: not paid
        rate = rates.base_rate(emp, day)
        if rate is None:
            unpriced[emp["employee_id"]] += 1
            continue
        posting = covered.get((emp["employee_id"], day, shift["shift"]))
        if posting:
            dept = roster_dept = dept_of_building.get(posting["building_name"])
        else:
            dept = _department_on(by_employee[emp["employee_id"]], day) or emp["department_code"]
            roster_dept = emp["roster_department_code"]
        wages = (PAID_HOURS * rate).quantize(CENT)
        week = week_ending(day)
        burden = rates.burden[emp["rate_group"]]
        for cells, where in ((rebuilt, dept), (with_held, dept), (as_roster, roster_dept)):
            cells.add(where, week, "straight_time", wages, burden)
        if dept != roster_dept:
            roster_moves[emp["employee_id"]][(roster_dept, dept)] += wages
        if posting and posting["fill_type"] == "OT":
            premium = (PAID_HOURS * rate * OVERTIME_PREMIUM).quantize(CENT)
            for cells, where in ((rebuilt, dept), (with_held, dept), (as_roster, roster_dept)):
                cells.add(where, week, "overtime_premium", premium, burden)

    # Paid leave: a day paid but not worked, charged like a shift not covered.
    for leave in leave_days:
        day = leave["shift_date"]
        if not (period["start_date"] <= day <= period["end_date"]):
            continue
        emp = employees[leave["employee_id"]]
        rate = rates.base_rate(emp, day)
        if rate is None:
            unpriced[emp["employee_id"]] += 1
            continue
        dept = _department_on(by_employee[emp["employee_id"]], day) or emp["department_code"]
        week = week_ending(day)
        pay, burden = (PAID_HOURS * rate).quantize(CENT), rates.burden[emp["rate_group"]]
        with_held.add(dept, week, "paid_leave", pay, burden)
        if leave["held"]:
            held_refs[(dept, week)].append(f"{emp['full_name']} {day}, {leave['ref']}")
            continue
        rebuilt.add(dept, week, "paid_leave", pay, burden)
        as_roster.add(emp["roster_department_code"], week, "paid_leave", pay, burden)

    for employee_id, count in unpriced.items():
        flags.add(SOURCE, employee_id, f"No wage rate for {employees[employee_id]['full_name']}'s job class "
                  f"and rate group; {count} shifts not priced", "Left out of the rebuilt labor cost", 0.3)

    # The ledger, by department, week and kind of account.
    booked = collections.defaultdict(Decimal)
    names = {}
    for line in ledger:
        kind = account_kind(line["account_name"])
        if kind is None:
            flags.add(SOURCE, f"account {line['account']}",
                      f"Ledger account {line['account']} ({line['account_name']}) is not a known kind of labor cost",
                      "Included in labor cost as booked; not rebuilt", 0.5)
            kind = f"account {line['account']}"
        key = (line["department"], line["week_ending"], kind)
        booked[key] += line["amount"]
        names[kind] = f"{line['account']} {line['account_name']}"

    rebuilt, as_roster, with_held = rebuilt.totals(), as_roster.totals(), with_held.totals()
    rows = []
    unexplained = []
    paid_held = set()
    for key in sorted(set(booked) | set(rebuilt), key=lambda k: (k[0] or "", k[1], k[2])):
        dept, week, kind = key
        ledger_amount = booked.get(key, Decimal("0"))
        computed = rebuilt.get(key, Decimal("0")) if kind in REBUILT else None
        difference = None if computed is None else ledger_amount - computed
        explanation = None
        if difference:
            if ledger_amount == as_roster.get(key, Decimal("0")):
                explanation = "Ledger charges the roster's department, before an approved transfer"
            elif held_refs.get((dept, week)) and ledger_amount == with_held.get(key, Decimal("0")):
                explanation = f"Ledger pays an absence held for review: {'; '.join(held_refs[(dept, week)])}"
                paid_held.add((dept, week))
            else:
                explanation = "Unexplained"
                unexplained.append((key, difference))
        rows.append({"department_code": dept, "week_ending": week, "account": names.get(kind, kind),
                     "ledger_amount": ledger_amount, "rebuilt_amount": computed,
                     "difference": difference, "explanation": explanation})

    for employee_id, moves in roster_moves.items():
        emp = employees[employee_id]
        for (roster_dept, dept), amount in moves.items():
            flags.add(SOURCE, employee_id,
                      f"Ledger books {emp['full_name']}'s shifts to department {roster_dept}, but an approved "
                      f"transfer moved them to {dept}: ${amount:,.2f} of straight time is in the wrong "
                      f"department (plus burden)",
                      "Labor cost KPI uses the ledger as booked; the amount is reported here", 0.9)
    for dept, week in sorted(paid_held):
        flags.add(SOURCE, f"department {dept} week {week}",
                  f"The ledger already pays as paid leave an absence held for review: "
                  f"{'; '.join(held_refs[(dept, week)])}",
                  "Explained in the tie-out; the reviewer should know it was paid", 0.9)
    for (dept, week, kind), difference in unexplained:
        flags.add(SOURCE, f"department {dept} week {week}",
                  f"{names.get(kind, kind)}: ledger differs from the rebuilt amount by ${difference:,.2f}",
                  "Ledger used as booked; needs a person", 0.4)
    return {core.labor_tieout: rows}, flags


def _department_on(segments: list[dict], day: dt.date) -> str | None:
    for seg in segments:
        if (seg["start_date"] is None or seg["start_date"] <= day) and \
                (seg["end_date"] is None or day <= seg["end_date"]):
            return seg["department_code"]
    return None

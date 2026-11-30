"""Tie labor to finance: rebuild the ledger's labor cost from the operational
records, department by department and week by week, and explain every
difference.

What the ledger's labor accounts hold, worked out from the data and the KPI
definitions (an account is recognised by its name, not its number):

    straight time   8 paid hours x base rate, for every shift worked
    overtime        the half-time premium, 8 x base rate x 0.5, for every
                    coverage shift filled on overtime (the straight half is
                    already in straight time)
    paid leave      paid sick days, decided by the union rules (call-outs)
    burden          payroll taxes and union benefits: burden x the wages

Which department a shift is charged to:
  * a coverage shift (a filled dispatch posting the employee punched for):
    the department of the building where it was worked;
  * any other shift: the employee's department that day, from the roster as
    updated by approved personnel forms.

Shifts punched after an employee's termination are not paid, so they are not
rebuilt (they are flagged by the attendance step).

Paid leave, and so the burden on it, depends on the call-out step (Part B).
Until it runs, those two accounts are reported with no rebuilt figure.

Every cell that does not tie is explained if a known cause accounts for it
exactly: the ledger charging an employee to the department the roster had
before an approved transfer. Anything else is flagged as unexplained.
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
REBUILT = {"straight_time", "overtime_premium"}


def account_kind(account_name: str) -> str | None:
    name = (account_name or "").upper()
    return next((kind for word, kind in ACCOUNT_KINDS if word in name), None)


def week_ending(day: dt.date) -> dt.date:
    """The Sunday that closes the ledger week a day falls in."""
    return day + dt.timedelta(days=6 - day.weekday())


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
                  ledger: list[dict], period: dict) -> tuple[dict, Flags]:
    """ledger: rows of raw.gl_labor_line. Returns (rows, flags)."""
    flags = Flags()
    dept_of_building = {d["building_name"]: d["department_code"] for d in departments if d["building_name"]}
    by_employee = collections.defaultdict(list)
    for a in assignments:
        by_employee[a["employee_id"]].append(a)
    covered = {(c["covering_employee_id"], c["shift_date"], c["shift"]): c
               for c in coverage if c["status"] == "FILLED" and c["covering_employee_id"]}

    rebuilt = collections.defaultdict(Decimal)     # (dept, week, kind) -> amount
    as_roster = collections.defaultdict(Decimal)   # the same, charging the roster's department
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
        rebuilt[(dept, week, "straight_time")] += wages
        as_roster[(roster_dept, week, "straight_time")] += wages
        if dept != roster_dept:
            roster_moves[emp["employee_id"]][(roster_dept, dept)] += wages
        if posting and posting["fill_type"] == "OT":
            premium = (PAID_HOURS * rate * OVERTIME_PREMIUM).quantize(CENT)
            rebuilt[(dept, week, "overtime_premium")] += premium
            as_roster[(roster_dept, week, "overtime_premium")] += premium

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

    rows = []
    unexplained = []
    for key in sorted(set(booked) | set(rebuilt), key=lambda k: (k[0] or "", k[1], k[2])):
        dept, week, kind = key
        ledger_amount = booked.get(key, Decimal("0"))
        computed = rebuilt.get(key, Decimal("0")) if kind in REBUILT else None
        difference = None if computed is None else ledger_amount - computed
        explanation = None
        if difference:
            if ledger_amount == as_roster.get(key, Decimal("0")):
                explanation = "Ledger charges the roster's department, before an approved transfer"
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

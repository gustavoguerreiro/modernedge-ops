"""Synthetic employees and personnel forms for the employee tests."""

import datetime as dt

from app.resolve.employees import HrRecord
from app.resolve.paf import Approval, Location, PafForm

SIGNED = [Approval(role="Human Resources", signer="A. Person", date="2026-10-01"),
          Approval(role="Operations", signer="B. Person", date="2026-10-02"),
          Approval(role="Payroll", signer="C. Person", date="2026-10-03")]


def hr(employee_id="E1", first="Ana", last="SILVA", department="100", **changes) -> HrRecord:
    values = dict(employee_id=employee_id, first_name=first, last_name=last, middle_initial="J",
                  job_class="Cleaner", union_member=True, department=department, shift="NIGHT",
                  employment_type="PERMANENT", hire_date=dt.date(2020, 1, 6), status="ACTIVE",
                  termination_date=None, primary_language="Spanish", sick_days_remaining=5,
                  sick_days_as_of=dt.date(2026, 10, 1), clinic_day_used=False,
                  ref=f"roster.csv:{employee_id}")
    values.update(changes)
    return HrRecord(**values)


def location(department, building, shift="Night") -> Location:
    return Location(location_code=None, building_name=building, shift=shift, department=department)


def form(action="NEW_HIRE", employee_id="E1", name="Ana J. Silva", effective="2026-10-12",
         approvals=None, **fields) -> PafForm:
    values = dict(action=action, employee_name=name, employee_id=employee_id, job_class="Cleaner",
                  union_member=True, effective_date=effective, location=None, from_location=None,
                  to_location=None, termination_type=None, last_day_worked=None, rate=None,
                  remarks=None, approvals=SIGNED if approvals is None else approvals, unreadable=[])
    values.update(fields)
    return PafForm(**values)

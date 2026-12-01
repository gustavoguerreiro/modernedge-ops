"""KPIs by building, exactly as docs/kpi_definitions.md defines them.

Operations
  contracted_headcount  day + night posts under the agreement as at period end
  active_headcount      permanent employees whose home building at period end
                        is this one, hired by then and not terminated
  scheduled_shifts      each weekday a permanent employee was employed, at
                        their home building that day
  callout_shifts        call-outs from the reception log and the managers'
                        chat, one per employee per date (Part B); blank until
                        those are decided
  fill_rate             filled postings / postings, cancelled ones excluded
  overtime_hours        8 per coverage shift filled on overtime, where worked
  overtime_dollars      overtime hours x covering employee's base rate x 1.5

Financial
  revenue               every invoice line for the period at the building
  labor_cost            the building's department(s) in the general ledger,
                        every account, both entities (as booked, see D-027)
  gross_margin          revenue - labor cost; gross_margin_pct = margin / revenue
  unbilled_coverage     filled postings at billable buildings with no invoice
                        line (billing.py), as a count and a billable amount
"""

from __future__ import annotations

import collections
import datetime as dt
from decimal import Decimal

from app.metrics.billing import HOURS, OVERTIME
from app.resolve import schema as core
from app.resolve.exceptions import Flags
from app.resolve.labor import Rates

SOURCE = "kpis"
CENT = Decimal("0.01")
RATIO = Decimal("0.0001")

COLUMNS = ["building", "contracted_headcount", "active_headcount", "headcount_variance", "scheduled_shifts",
           "callout_shifts", "callout_rate", "fill_rate", "overtime_hours", "overtime_dollars", "revenue",
           "labor_cost", "gross_margin", "gross_margin_pct", "unbilled_coverage_count",
           "unbilled_coverage_dollars"]


def weekdays(start: dt.date, end: dt.date):
    day = start
    while day <= end:
        if day.weekday() < 5:
            yield day
        day += dt.timedelta(days=1)


def _ratio(numerator, denominator) -> Decimal | None:
    if not denominator:
        return None
    return (Decimal(numerator) / Decimal(denominator)).quantize(RATIO)


def compute_kpis(*, buildings: list[dict], employees: dict[str, dict], assignments: list[dict],
                 coverage: list[dict], billing: list[dict], rates: Rates, invoice_lines: list[dict],
                 line_building: dict[str, str], ledger: list[dict], departments: list[dict],
                 period: dict, callout_shifts: dict[str, int] | None = None) -> tuple[dict, Flags]:
    flags = Flags()
    end = period["end_date"]
    permanent = {e: emp for e, emp in employees.items() if emp["employment_type"] == "PERMANENT"}

    def employed(emp, day):
        return (emp["hire_date"] is None or emp["hire_date"] <= day) and \
            (emp["termination_date"] is None or day <= emp["termination_date"])

    # Active headcount at period end.
    active = collections.Counter(emp["building_name"] for emp in permanent.values()
                                 if employed(emp, end) and emp["building_name"])

    # Scheduled shifts: each weekday employed, at that day's home building.
    scheduled = collections.Counter()
    by_employee = collections.defaultdict(list)
    for a in assignments:
        by_employee[a["employee_id"]].append(a)
    for employee_id, emp in permanent.items():
        for day in weekdays(period["start_date"], end):
            if not employed(emp, day):
                continue
            home = next((a["building_name"] for a in by_employee[employee_id]
                         if (a["start_date"] is None or a["start_date"] <= day)
                         and (a["end_date"] is None or day <= a["end_date"])), None)
            if home:
                scheduled[home] += 1

    # Dispatch: fill rate and overtime.
    postings, filled = collections.Counter(), collections.Counter()
    ot_hours, ot_dollars = collections.Counter(), collections.defaultdict(Decimal)
    for c in coverage:
        if c["status"] == "CANCELLED" or c["building_name"] is None:
            continue
        postings[c["building_name"]] += 1
        if c["status"] != "FILLED":
            continue
        filled[c["building_name"]] += 1
        if c["fill_type"] == "OT":
            emp = employees.get(c["covering_employee_id"])
            rate = rates.base_rate(emp, c["shift_date"]) if emp else None
            ot_hours[c["building_name"]] += int(HOURS)
            if rate is None:
                flags.add(SOURCE, c["posting_id"], "Overtime coverage by an employee with no known rate",
                          "Hours counted; dollars left out", 0.3)
            else:
                ot_dollars[c["building_name"]] += HOURS * rate * OVERTIME

    # Finance.
    revenue = collections.defaultdict(Decimal)
    for line in invoice_lines:
        if line["service_period"] != period["period"]:
            continue
        building = line_building.get(line["site"])
        if building is None:
            flags.add(SOURCE, f"{line['invoice_no']} line {line['line_no']}",
                      f"Invoice line at site {line['site']!r} belongs to no building",
                      "Left out of building revenue", 0.3)
            continue
        revenue[building] += line["amount"]
    building_of = {d["department_code"]: d["building_name"] for d in departments}
    labor = collections.defaultdict(Decimal)
    for line in ledger:
        building = building_of.get(line["department"])
        if building:
            labor[building] += line["amount"]
    unbilled_count, unbilled_dollars = collections.Counter(), collections.defaultdict(Decimal)
    for b in billing:
        if not b["billed"]:
            unbilled_count[b["building_name"]] += 1
            unbilled_dollars[b["building_name"]] += b["billable_amount"] or Decimal("0")

    rows = []
    for b in buildings:
        name = b["building_name"]
        margin = revenue[name] - labor[name]
        callouts = None if callout_shifts is None else callout_shifts.get(name, 0)
        rows.append({
            "building": name,
            "contracted_headcount": b["contracted_headcount"],
            "active_headcount": active[name],
            "headcount_variance": active[name] - b["contracted_headcount"],
            "scheduled_shifts": scheduled[name],
            "callout_shifts": callouts,
            "callout_rate": None if callouts is None else _ratio(callouts, scheduled[name]),
            "fill_rate": _ratio(filled[name], postings[name]),
            "overtime_hours": ot_hours[name],
            "overtime_dollars": ot_dollars[name].quantize(CENT),
            "revenue": revenue[name].quantize(CENT),
            "labor_cost": labor[name].quantize(CENT),
            "gross_margin": margin.quantize(CENT),
            "gross_margin_pct": _ratio(margin, revenue[name]),
            "unbilled_coverage_count": unbilled_count[name],
            "unbilled_coverage_dollars": unbilled_dollars[name].quantize(CENT),
        })
    return {core.kpi_building: sorted(rows, key=lambda r: r["building"])}, flags

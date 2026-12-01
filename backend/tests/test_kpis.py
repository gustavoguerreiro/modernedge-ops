"""KPIs by building, against the definitions."""

import datetime as dt
from decimal import Decimal

from app.metrics.kpis import compute_kpis
from app.resolve import schema as core
from app.resolve.labor import Rates

D = Decimal
PERIOD = {"period": "2026-10", "start_date": dt.date(2026, 10, 1), "end_date": dt.date(2026, 10, 31)}
RATES = Rates([{"classification": "Cleaner", "rate_group": "UNION", "effective_date": dt.date(2026, 1, 1),
                "hourly_rate": D("25.00")}], [{"rate_group": "UNION", "burden": D("0.32")}])
BUILDINGS = [{"building_name": "Tower A", "contracted_headcount": 3},
             {"building_name": "Tower B", "contracted_headcount": 2}]


def emp(employee_id, building, kind="PERMANENT", hired=dt.date(2020, 1, 6), terminated=None):
    return {"employee_id": employee_id, "building_name": building, "employment_type": kind,
            "hire_date": hired, "termination_date": terminated, "job_class": "Cleaner", "rate_group": "UNION"}


EMPLOYEES = {
    "E1": emp("E1", "Tower A"),
    "E2": emp("E2", "Tower A", terminated=dt.date(2026, 10, 9)),   # 7 weekdays in October
    "E3": emp("E3", "Tower B"),                                    # moved from A on 10/19
    "E4": emp("E4", None, kind="FLOATER"),                         # never counted in headcount
}
ASSIGNMENTS = [
    {"employee_id": "E1", "building_name": "Tower A", "start_date": None, "end_date": None},
    {"employee_id": "E2", "building_name": "Tower A", "start_date": None, "end_date": dt.date(2026, 10, 9)},
    {"employee_id": "E3", "building_name": "Tower A", "start_date": None, "end_date": dt.date(2026, 10, 18)},
    {"employee_id": "E3", "building_name": "Tower B", "start_date": dt.date(2026, 10, 19), "end_date": None},
    {"employee_id": "E4", "building_name": None, "start_date": None, "end_date": None},
]


def posting(status, fill=None, building="Tower A"):
    return {"posting_id": f"P-{status}-{fill}", "building_name": building, "status": status,
            "fill_type": fill, "covering_employee_id": "E4" if status == "FILLED" else None,
            "shift_date": dt.date(2026, 10, 12)}


def run(**overrides):
    args = dict(buildings=BUILDINGS, employees=EMPLOYEES, assignments=ASSIGNMENTS,
                coverage=[posting("FILLED", "OT"), posting("FILLED", "STANDARD"), posting("EXPIRED"),
                          posting("CANCELLED")],
                billing=[{"building_name": "Tower A", "billed": False, "billable_amount": D("300.00")},
                         {"building_name": "Tower A", "billed": True, "billable_amount": D("280.00")}],
                rates=RATES,
                invoice_lines=[{"invoice_no": "I-1", "line_no": 1, "site": "Twr A", "service_period": "2026-10",
                                "amount": D("10000.00")},
                               {"invoice_no": "CM-1", "line_no": 1, "site": "Twr A", "service_period": "2026-10",
                                "amount": D("-500.00")},
                               {"invoice_no": "I-0", "line_no": 1, "site": "Twr A", "service_period": "2026-09",
                                "amount": D("999.00")}],
                line_building={"Twr A": "Tower A"},
                ledger=[{"department": "100", "amount": D("6000.00")}, {"department": "100", "amount": D("1920.00")}],
                departments=[{"department_code": "100", "building_name": "Tower A"}],
                period=PERIOD)
    args.update(overrides)
    rows, flags = compute_kpis(**args)
    return {r["building"]: r for r in rows[core.kpi_building]}, flags


def test_headcount_and_scheduled_shifts():
    tower_a, tower_b = run()[0]["Tower A"], run()[0]["Tower B"]
    assert (tower_a["active_headcount"], tower_a["headcount_variance"]) == (1, -2)  # E2 left, E3 moved
    # October 2026 has 22 weekdays: E1 22, E2 7 (to 10/9), E3 12 (to 10/18)
    assert tower_a["scheduled_shifts"] == 22 + 7 + 12
    assert tower_b["scheduled_shifts"] == 10


def test_fill_rate_excludes_cancelled_and_overtime_is_priced_at_time_and_a_half():
    tower_a = run()[0]["Tower A"]
    assert tower_a["fill_rate"] == D("0.6667")           # 2 filled of 3, cancelled left out
    assert (tower_a["overtime_hours"], tower_a["overtime_dollars"]) == (8, D("300.00"))  # 8 x 25 x 1.5


def test_financials_and_unbilled_coverage():
    tower_a, tower_b = run()[0]["Tower A"], run()[0]["Tower B"]
    assert tower_a["revenue"] == D("9500.00")             # credit included, other periods not
    assert tower_a["labor_cost"] == D("7920.00")
    assert (tower_a["gross_margin"], tower_a["gross_margin_pct"]) == (D("1580.00"), D("0.1663"))
    assert (tower_a["unbilled_coverage_count"], tower_a["unbilled_coverage_dollars"]) == (1, D("300.00"))
    assert tower_b["gross_margin_pct"] is None and tower_b["fill_rate"] is None  # nothing to divide by


def test_callouts_blank_until_decided_then_rated():
    assert run()[0]["Tower A"]["callout_rate"] is None
    tower_a = run(callout_shifts={"Tower A": 4})[0]["Tower A"]
    assert (tower_a["callout_shifts"], tower_a["callout_rate"]) == (4, D("0.0976"))  # 4 / 41

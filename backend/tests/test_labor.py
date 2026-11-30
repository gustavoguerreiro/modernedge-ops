"""Labor tie-out: the ledger rebuilt from shifts, coverage and rates."""

import datetime as dt
from decimal import Decimal

from app.resolve import schema as core
from app.resolve.labor import Rates, account_kind, tie_out_labor, week_ending

PERIOD = {"start_date": dt.date(2026, 10, 1), "end_date": dt.date(2026, 10, 31)}
RATES = Rates([{"classification": "Cleaner", "rate_group": "UNION", "effective_date": dt.date(2025, 1, 1),
                "hourly_rate": Decimal("20.00")},
               {"classification": "Cleaner", "rate_group": "UNION", "effective_date": dt.date(2026, 1, 1),
                "hourly_rate": Decimal("25.00")}],
              [{"rate_group": "UNION", "burden": Decimal("0.32")}])
DEPARTMENTS = [{"department_code": "100", "building_name": "Tower A"},
               {"department_code": "200", "building_name": "Tower B"}]
MON, TUE = dt.date(2026, 10, 12), dt.date(2026, 10, 13)
WEEK = dt.date(2026, 10, 18)


def employee(employee_id="E1", dept="100", roster_dept=None, terminated=None):
    return {"employee_id": employee_id, "full_name": "Ana Silva", "job_class": "Cleaner",
            "rate_group": "UNION", "department_code": dept, "roster_department_code": roster_dept or dept,
            "termination_date": terminated}


def shift(day, employee_id="E1", building="Tower A", kind="DAY"):
    return {"employee_id": employee_id, "shift_date": day, "shift": kind, "building_name": building}


def ledger(dept, amount, account="5100", name="WAGES - STRAIGHT TIME", week=WEEK):
    return {"department": dept, "week_ending": week, "account": account, "account_name": name,
            "amount": Decimal(amount)}


def tie(attendance, ledger_lines, employees=None, coverage=(), assignments=None):
    employees = employees or {"E1": employee()}
    assignments = assignments if assignments is not None else [
        {"employee_id": e, "department_code": emp["department_code"], "start_date": None, "end_date": None}
        for e, emp in employees.items()]
    return tie_out_labor(attendance, list(coverage), employees, assignments, DEPARTMENTS, RATES,
                         ledger_lines, PERIOD)


def cells(rows):
    return {(r["department_code"], r["account"]): r for r in rows[core.labor_tieout]}


def test_helpers():
    assert week_ending(MON) == WEEK and week_ending(WEEK) == WEEK
    assert account_kind("WAGES - OVERTIME PREMIUM") == "overtime_premium"
    assert account_kind("PAYROLL TAXES AND UNION BENEFITS") == "burden"


def test_each_shift_is_eight_hours_at_the_rate_in_force():
    rows, flags = tie([shift(MON), shift(TUE)], [ledger("100", "400.00")])
    cell = cells(rows)[("100", "5100 WAGES - STRAIGHT TIME")]
    assert (cell["rebuilt_amount"], cell["difference"]) == (Decimal("400.00"), Decimal("0"))
    assert not flags


def test_overtime_coverage_is_charged_where_worked_with_the_half_time_premium():
    cover = {"status": "FILLED", "covering_employee_id": "E1", "shift_date": MON, "shift": "NIGHT",
             "building_name": "Tower B", "fill_type": "OT"}
    rows, flags = tie([shift(MON), shift(MON, building="Tower B", kind="NIGHT")],
                      [ledger("100", "200.00"), ledger("200", "200.00"),
                       ledger("200", "100.00", "5110", "WAGES - OVERTIME PREMIUM")],
                      coverage=[cover])
    assert cells(rows)[("200", "5110 WAGES - OVERTIME PREMIUM")]["difference"] == 0
    assert not flags


def test_shifts_after_termination_are_not_rebuilt():
    gone = {"E1": employee(terminated=dt.date(2026, 10, 12))}
    rows, _ = tie([shift(MON), shift(TUE)], [ledger("100", "200.00")], employees=gone)
    assert cells(rows)[("100", "5100 WAGES - STRAIGHT TIME")]["difference"] == 0


def test_ledger_charging_the_pre_transfer_department_is_explained():
    moved = {"E1": employee(dept="200", roster_dept="100")}
    assignments = [{"employee_id": "E1", "department_code": "200", "start_date": None, "end_date": None}]
    rows, flags = tie([shift(MON, building="Tower B")], [ledger("100", "200.00")],
                      employees=moved, assignments=assignments)
    assert cells(rows)[("100", "5100 WAGES - STRAIGHT TIME")]["explanation"].startswith("Ledger charges the roster")
    [flag] = flags
    assert "approved transfer moved them to 200: $200.00" in flag.issue


def test_unexplained_difference_is_flagged_and_unrebuilt_accounts_are_reported():
    rows, flags = tie([shift(MON)], [ledger("100", "250.00"), ledger("100", "64.00", "5200", "PAYROLL TAXES")])
    assert cells(rows)[("100", "5200 PAYROLL TAXES")]["rebuilt_amount"] is None
    [flag] = flags
    assert "differs from the rebuilt amount by $50.00" in flag.issue and flag.confidence == 0.4

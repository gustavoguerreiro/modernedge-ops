"""Resolving employees: links by ID and name, approved forms, assignments,
payroll status and the labor budget."""

import datetime as dt

from app.resolve import schema as core
from app.resolve.employees import BudgetLine, EmployeeSources, SystemPerson, id_digits, resolve_employees
from app.resolve.paf import Approval
from tests.employee_fixtures import SIGNED, form, hr, location

DEPARTMENTS = [{"department_code": "100", "building_name": "Tower A"},
               {"department_code": "200", "building_name": "Tower B"},
               {"department_code": "900", "building_name": None}]  # float pool
OCT_31 = dt.date(2026, 10, 31)


def resolve(hr_rows=None, people=(), budget=(), forms=None):
    sources = EmployeeSources(hr=hr_rows or [hr()], people=list(people), budget=list(budget),
                              forms=forms or {})
    return resolve_employees(sources, DEPARTMENTS, OCT_31)


def person(source, key, name, linked_id, status="ACTIVE"):
    return SystemPerson(source, key, name, linked_id, status, f"{source}:{key}")


def payroll(key="1", name="SILVA, ANA J", status="ACTIVE"):
    return person("payroll", key, name, key, status)


def aliases(rows):
    return {(a["source"], a["alias"]): (a["employee_id"], a["match_method"]) for a in rows[core.employee_alias]}


def test_id_digits_ignore_prefixes_and_leading_zeros():
    assert id_digits("E10044") == id_digits("10044") == id_digits("0010044") == "10044"
    assert id_digits(None) is None


def test_each_system_links_by_id_when_the_name_agrees():
    rows, flags = resolve(people=[payroll(), person("dispatch", "W-9", "Ana S.", "E1"),
                                  person("timeclock", "0000001", "SILVA, ANA", "0000001")])
    links = aliases(rows)
    assert links[("payroll", "1")] == links[("dispatch", "W-9")] == links[("timeclock", "0000001")] == ("E1", "ID")
    assert rows[core.employee][0]["payroll_id"] == "1"
    assert not flags


def test_unknown_id_falls_back_to_a_unique_name_and_is_flagged():
    rows, flags = resolve(people=[payroll(), person("dispatch", "W-9", "Ana Silva", "E19")])
    assert aliases(rows)[("dispatch", "W-9")] == ("E1", "NAME")
    assert "E19, which is not in the HR roster" in flags[0].issue and flags[0].confidence == 0.8


def test_ambiguous_name_is_not_linked():
    twins = [hr("E1"), hr("E2", department="200")]
    rows, flags = resolve(hr_rows=twins, people=[payroll(), payroll("2"),
                                                 person("dispatch", "W-9", "Ana Silva", "E77")])
    assert ("dispatch", "W-9") not in aliases(rows)
    assert "fits several employees" in flags[0].issue


def test_id_with_a_different_name_is_linked_but_flagged():
    rows, flags = resolve(people=[payroll(name="COSTA, PEDRO")])
    assert aliases(rows)[("payroll", "1")] == ("E1", "ID")
    assert "but the name is" in flags[0].issue and flags[0].confidence == 0.5


def test_approved_transfer_starts_a_new_assignment_and_flags_a_stale_roster():
    transfer = form(action="TRANSFER", effective="2026-10-19",
                    from_location=location("100", "Tower A"), to_location=location("200", "Tower B"))
    rows, flags = resolve(people=[payroll()], forms={"PAF_1.pdf": transfer})

    first, second = rows[core.employee_assignment]
    assert (first["department_code"], first["end_date"]) == ("100", dt.date(2026, 10, 18))
    assert (second["department_code"], second["start_date"], second["building_name"]) == \
        ("200", dt.date(2026, 10, 19), "Tower B")
    assert rows[core.employee][0]["building_name"] == "Tower B"
    [flag] = flags
    assert "Roster still shows" in flag.issue and flag.confidence == 1.0


def test_unsigned_form_is_not_applied():
    unsigned = SIGNED[:1] + [Approval(role="Operations", signer=None, date=None),
                             Approval(role="Payroll", signer=None, date=None)]
    transfer = form(action="TRANSFER", approvals=unsigned,
                    from_location=location("100", "Tower A"), to_location=location("200", "Tower B"))
    rows, flags = resolve(people=[payroll()], forms={"PAF_1.pdf": transfer})

    assert len(rows[core.employee_assignment]) == 1
    [action] = rows[core.personnel_action]
    assert (action["approved"], action["applied"]) == (False, False)
    assert "not signed by Operations, Payroll" in flags[0].issue


def test_form_effective_after_the_period_is_not_applied():
    later = form(action="TRANSFER", effective="2026-11-15", to_location=location("200", "Tower B"))
    rows, flags = resolve(people=[payroll()], forms={"PAF_1.pdf": later})
    assert rows[core.employee][0]["department_code"] == "100"
    assert rows[core.personnel_action][0]["outcome"].startswith("Not applied: effective")
    assert not flags


def test_approved_termination_missing_from_the_roster_is_applied():
    termination = form(action="TERMINATION", effective="2026-10-09", last_day_worked="2026-10-09")
    rows, flags = resolve(people=[payroll(status="TERMINATED")], forms={"PAF_1.pdf": termination})

    emp = rows[core.employee][0]
    assert (emp["status"], emp["termination_date"]) == ("TERMINATED", dt.date(2026, 10, 9))
    assert rows[core.employee_assignment][0]["end_date"] == dt.date(2026, 10, 9)
    assert "does not show the approved termination" in flags[0].issue


def test_payroll_status_differing_from_hr_is_flagged():
    _, flags = resolve(people=[payroll(status="PENDING_SETUP")])
    assert "ACTIVE in HR but PENDING_SETUP in payroll" in flags[0].issue


def test_active_employee_unknown_to_payroll_is_flagged():
    _, flags = resolve()
    assert "has no payroll record" in flags[0].issue


def test_budget_names_are_disambiguated_by_building_and_staleness_flagged():
    twins = [hr("E1"), hr("E2", department="200")]
    budget = [BudgetLine("Tower B", "Tower B", "Ana Silva", "budget:2"),
              BudgetLine("Tower B", "Twr B", "Ana Silva", "budget:3")]
    rows, flags = resolve(hr_rows=twins, people=[payroll(), payroll("2")], budget=budget)
    links = aliases(rows)
    assert links[("labor_budget", "Tower B|Ana Silva")] == ("E2", "NAME")
    assert not flags

    float_hr = [hr("E1", department="900")]
    _, flags = resolve(hr_rows=float_hr, people=[payroll()], budget=budget[:1])
    assert "no single building (float pool)" in flags[0].issue

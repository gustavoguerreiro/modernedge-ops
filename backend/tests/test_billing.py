"""Coverage billing: billable amounts and matching invoice lines to postings."""

import datetime as dt
from decimal import Decimal

from app.metrics.billing import bill_coverage, billable_amount, parse_line
from app.resolve import schema as core
from app.resolve.labor import Rates

D = Decimal
MON = dt.date(2026, 10, 12)
RATES = Rates([{"classification": "Cleaner", "rate_group": "UNION", "effective_date": dt.date(2026, 1, 1),
                "hourly_rate": D("24.10")},
               {"classification": "Cleaner", "rate_group": "NON_UNION", "effective_date": dt.date(2026, 1, 1),
                "hourly_rate": D("21.00")}],
              [{"rate_group": "UNION", "burden": D("0.32")}, {"rate_group": "NON_UNION", "burden": D("0.18")}])
BUILDINGS = [{"building_name": "Plaza B", "coverage_billable": True, "markup": D("0.12")},
             {"building_name": "Tower A", "coverage_billable": False, "markup": None}]
EMPLOYEES = {
    "E1": {"employee_id": "E1", "first_name": "Ana", "last_name": "SILVA", "job_class": "Cleaner", "rate_group": "UNION"},
    "E2": {"employee_id": "E2", "first_name": "Rui", "last_name": "COSTA", "job_class": "Cleaner", "rate_group": "NON_UNION"},
}


def posting(pid, coverer, fill="STANDARD", building="Plaza B", day=MON, shift="NIGHT"):
    return {"posting_id": pid, "building_name": building, "shift_date": day, "shift": shift,
            "status": "FILLED", "covering_employee_id": coverer, "fill_type": fill}


def line(no, description, amount, day=MON, site="Plaza Bldg"):
    return {"invoice_no": "INV-1", "line_no": no, "line_type": "COVERAGE", "site": site,
            "service_date": day, "description": description, "amount": D(amount)}


def bill(postings, lines):
    return bill_coverage(postings, BUILDINGS, EMPLOYEES, RATES, lines, {"Plaza Bldg": "Plaza B"})


def by_id(rows):
    return {r["posting_id"]: r for r in rows[core.coverage_billing]}


def test_billable_amount_follows_the_definition():
    # 8 x 24.10 x 1.5 x 1.32 x 1.12, rounded to the cent
    assert billable_amount(D("24.10"), True, D("0.32"), D("0.12")) == D("427.55")
    assert billable_amount(D("21.00"), False, D("0.18"), D("0.12")) == D("222.03")


def test_parse_line():
    assert parse_line("Coverage 10/12 Night - replacement Maria Hernandez (ref P-1012-015)") == \
        {"ref": "P-1012-015", "shift": "NIGHT", "name": "Maria Hernandez"}
    assert parse_line("Coverage 10/26 Night") == {"ref": None, "shift": "NIGHT", "name": None}


def test_lines_match_by_reference_name_or_amount_and_the_rest_is_unbilled():
    postings = [posting("P-1", "E1"), posting("P-2", "E2"), posting("P-3", "E1", fill="OT"),
                posting("P-9", "E1", building="Tower A")]  # not billable: ignored
    lines = [line(1, "Coverage 10/12 Night (ref P-3)", "427.55"),
             line(2, "Coverage 10/12 Night", "222.03")]  # two candidates left: the amount decides
    rows, flags = bill(postings, lines)
    billed = by_id(rows)

    assert set(billed) == {"P-1", "P-2", "P-3"}
    assert billed["P-3"]["match_method"] == "REFERENCE"
    assert (billed["P-2"]["billed"], billed["P-2"]["match_method"]) == (True, "DATE_SHIFT_AMOUNT")
    assert (billed["P-1"]["billed"], billed["P-1"]["billable_amount"]) == (False, D("285.04"))
    assert not flags


def test_a_named_coverer_must_match():
    rows, flags = bill([posting("P-1", "E1")], [line(1, "Coverage 10/12 Night - replacement Rui Costa", "222.03")])
    assert by_id(rows)["P-1"]["billed"] is False
    assert "matches no unbilled posting" in flags[0].issue


def test_billed_amount_differing_from_the_agreement_is_flagged():
    _, flags = bill([posting("P-1", "E2")], [line(1, "Coverage 10/12 Night (ref P-1)", "250.00")])
    assert "billed at $250.00; the agreement gives $222.03" in flags[0].issue

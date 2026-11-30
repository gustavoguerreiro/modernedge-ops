"""Finance report parsers. Fixtures are small synthetic reports in the ERP's
print layouts (client data never goes into the repository)."""

import datetime as dt
from decimal import Decimal

import pytest

from app.raw.reports import (
    ReportIntegrityError,
    parse_amount,
    parse_gl_labor,
    parse_invoice_register,
    parse_open_receivables,
)


@pytest.mark.parametrize("text, expected", [
    ("72,400.00", Decimal("72400.00")),
    ("(1,250.00)", Decimal("-1250.00")),
    ("65623.45-", Decimal("-65623.45")),
    ("  412.80 ", Decimal("412.80")),
])
def test_parse_amount_handles_every_negative_style(text, expected):
    assert parse_amount(text) == expected


INVOICE_REGISTER = """\
ACME SERVICES LLC
INVOICE REGISTER     PERIOD: 2026-10     RUN: 11/02/26 06:14

Invoice,Inv Date,Cust No,Customer,Svc Period,Site,Ln,Type,Svc Date,Description,Amount
INV-1,10/31/26,C-1,Client One,2026-10,Tower A,1,CONTRACT,,"Monthly fee, October","1,000.00"
INV-2,10/12/26,C-1,Client One,2026-10,Tower A,1,COVERAGE,10/07/26,Coverage 10/07 Night (ref P-1),250.50
CM-1,10/27/26,C-1,Client One,2026-10,Tower A,1,CREDIT,10/14/26,Service credit,(100.00)
,,,,,,,,,REPORT TOTAL,"1,150.50"
"""


def test_invoice_register_rows_and_total():
    rows = parse_invoice_register(INVOICE_REGISTER, "ACM", "src")

    assert [r["invoice_no"] for r in rows] == ["INV-1", "INV-2", "CM-1"]
    assert rows[0]["description"] == "Monthly fee, October"  # comma inside quotes
    assert rows[1]["service_date"] == dt.date(2026, 10, 7)
    assert rows[0]["service_date"] is None
    assert rows[2]["amount"] == Decimal("-100.00")
    assert rows[0]["source_row"] == 5  # header is line 4


def test_invoice_register_total_mismatch_stops_the_run():
    tampered = INVOICE_REGISTER.replace('"1,150.50"', '"1,150.51"')
    with pytest.raises(ReportIntegrityError, match="REPORT TOTAL"):
        parse_invoice_register(tampered, "ACM", "src")


def test_invoice_register_without_total_is_treated_as_truncated():
    truncated = INVOICE_REGISTER.rsplit(",,,", 1)[0]
    with pytest.raises(ReportIntegrityError, match="truncated"):
        parse_invoice_register(truncated, "ACM", "src")


OPEN_RECEIVABLES = """\
ENTITY|CUST_NO|CUST_NAME|DOC_TYPE|DOC_NO|APPLY_TO|DOC_DATE|DUE_DATE|AMOUNT
ACM|C-1|Client One|INV|INV-9||31-AUG-26|30-SEP-26|500.00
ACM|C-1|Client One|PMT|PMT-1|INV-9|28-SEP-26||200.00-
ACM|C-1|Client One|CM|CM-1||27-OCT-26||50.00-
*** END OF REPORT *** 3 RECORDS AS OF 31-OCT-26
"""


def test_open_receivables_signs_dates_and_count():
    rows = parse_open_receivables(OPEN_RECEIVABLES, "ACM", "src")

    assert [r["amount"] for r in rows] == [Decimal("500.00"), Decimal("-200.00"), Decimal("-50.00")]
    assert rows[0]["due_date"] == dt.date(2026, 9, 30)
    assert rows[1]["apply_to"] == "INV-9"
    assert rows[2]["due_date"] is None  # credit memos carry no due date


def test_open_receivables_count_mismatch_stops_the_run():
    with pytest.raises(ReportIntegrityError, match="read 3 records"):
        parse_open_receivables(OPEN_RECEIVABLES.replace("3 RECORDS", "4 RECORDS"), "ACM", "src")


# Two pages, a department split across the page break, and totals.
GL_LABOR = """\

                   ACME SERVICES LLC                    PAGE   1
                  GENERAL LEDGER - LABOR COST DETAIL                  RUN 11/02/26
PERIOD 2026-10

DEPT  ACCT  ACCOUNT NAME                        WK ENDING           AMOUNT
----  ----  ----------------------------------  ----------  --------------
410   5100  WAGES - STRAIGHT TIME               10/04/26          4,491.20
410   5200  PAYROLL TAXES AND UNION BENEFITS    10/04/26          1,437.18
            DEPT 410 TOTAL                                        5,928.38

420   5100  WAGES - STRAIGHT TIME               10/04/26          1,000.00

                   ACME SERVICES LLC                    PAGE   2
                  GENERAL LEDGER - LABOR COST DETAIL                  RUN 11/02/26
PERIOD 2026-10

DEPT  ACCT  ACCOUNT NAME                        WK ENDING           AMOUNT
----  ----  ----------------------------------  ----------  --------------
420   5110  WAGES - OVERTIME PREMIUM            11/01/26            101.40
            DEPT 420 TOTAL                                        1,101.40

            ENTITY TOTAL                                          7,029.78

*** END OF REPORT ***
"""


def test_gl_labor_reads_across_page_breaks():
    rows = parse_gl_labor(GL_LABOR, "ACM", "src")

    assert [(r["department"], r["account"], r["amount"]) for r in rows] == [
        ("410", "5100", Decimal("4491.20")),
        ("410", "5200", Decimal("1437.18")),
        ("420", "5100", Decimal("1000.00")),
        ("420", "5110", Decimal("101.40")),
    ]
    assert rows[1]["account_name"] == "PAYROLL TAXES AND UNION BENEFITS"
    assert rows[3]["week_ending"] == dt.date(2026, 11, 1)


def test_gl_labor_department_total_mismatch_stops_the_run():
    tampered = GL_LABOR.replace("1,101.40", "1,101.41")
    with pytest.raises(ReportIntegrityError, match="DEPT 420"):
        parse_gl_labor(tampered, "ACM", "src")

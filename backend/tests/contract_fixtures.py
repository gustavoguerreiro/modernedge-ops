"""Synthetic contract documents laid out the way pypdf extracts the real ones:
each table cell on its own line, sentences wrapped across lines."""


def agreement(client="Acme Realty", contractor="Acme Services LLC", rows=None, exhibit_c=None,
              date="March 1, 2024") -> str:
    rows = rows if rows is not None else [
        ("Tower A", 3, 8, "Fixed monthly fee of\n$72,400.00",
         "Included in the fixed fee. Not\nseparately billable."),
    ]
    table = "\n".join(f"{name}\n{day}\n{night}\n{pricing}\n{coverage}"
                      for name, day, night, pricing, coverage in rows)
    text = f"""MSA - {client}
Page 1
 MASTER SERVICES AGREEMENT
This Master Services Agreement (the "Agreement") is entered into as of {date} (the "Effective
Date") by and between {client} ("Client") and {contractor}
("Contractor").
 SCHEDULE B: BUILDINGS, STAFFING AND PRICING
Building
Day posts
(07:00-15:0
0)
Night posts
(16:00-00:00
)
Pricing basis
Coverage labor
{table}
Posts are staffed Monday through Friday, excluding holidays observed by the Building. Each shift is eight
(8) paid hours.
"""
    if exhibit_c:
        text += f"EXHIBIT C: COVERAGE BACKUP DOCUMENTATION\n{exhibit_c}\n"
    return text


COST_PLUS_ROW = ("Plaza B", 2, 6, "Cost plus 15% on Contractor's\nlabor cost (base wages plus\nburden)",
                 "Billable at cost plus the same\nmarkup, subject to Exhibit C.")

EXHIBIT_FULL_DETAIL = ("Coverage labor is billable only when the invoice line is supported by a backup note "
                       "identifying the full name of the replacement worker, the replacement's actual\n"
                       "time on site, the billable hours and amount.")
EXHIBIT_NO_NAMES = ("Coverage labor is billable only when supported by a backup note confirming the date. "
                    "Client does not require, and Contractor shall not include,\nthe names of Contractor personnel.")


def amendment(client="Acme Realty", contractor="Acme Services LLC", building="Tower A",
              shift="night", old=8, new=9, effective="September 1, 2026") -> str:
    return f"""Amendment No. 2 - {client}
Page 1
 AMENDMENT NO. 2 TO MASTER SERVICES AGREEMENT
 Between {client} and {contractor}
This Amendment No. 2 (the "Amendment") is made as of August 18, 2026 and amends the Master Services
Agreement dated January 1, 2025 between the parties (the "Agreement").
1. Additional Post
Effective {effective}, the number of {shift} posts at {building} stated in Schedule B is increased
from {old} to {new}, to support the additional tenant floors.
"""


WAGE_SCHEDULE = """CBA Wage Schedule and Rate Card
Page 1
 COLLECTIVE BARGAINING AGREEMENT
APPENDIX A: WAGE SCHEDULE
Classification
Effective 01/01/2025
Effective 01/01/2026
Cleaner
$23.26
$24.10
Porter
$24.46
$25.35
Floater employees are paid at the rate of the classification of the post they cover.
 EMPLOYER POLICY: NON-UNION AND TEMPORARY STAFF
 RATE CARD
Classification
Hourly rate, 2026
Cleaner
$21.00
Porter
$22.00
LABOR BURDEN FOR JOB COSTING AND COST-PLUS BILLING
Finance applies a burden to base
wages of 32% for bargaining unit employees and 18% for
non-union and temporary employees.
"""

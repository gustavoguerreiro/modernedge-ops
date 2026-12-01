"""Coverage billing: what each covered shift at a cost-plus building may bill,
and which invoice line billed it.

Billable amount of one coverage shift (KPI definitions, "Unbilled coverage"):

    8 hours x base rate x (1.5 if filled on overtime, else 1.0)
            x (1 + burden) x (1 + cost-plus markup)

with the covering employee's base rate and burden, rounded to the cent.

Matching invoice lines to postings. Coverage lines are written by hand and
not always the same way: "Coverage 10/12 Night - replacement Maria Hernandez
(ref P-1012-015)", "Coverage 10/09 Night - overtime Valbona Leka", or just
"Coverage 10/26 Night" (clients who forbid names). So a line is matched:
  1. by the posting reference, when it has one;
  2. otherwise among the building's unmatched postings for that date and
     shift, narrowed by the coverer's name when the line names someone, and
     then by the billed amount;
  3. a line that still fits several postings, or none, is flagged.
A filled posting no line matches is unbilled coverage.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal

from app.resolve import schema as core
from app.resolve.exceptions import Flags
from app.resolve.labor import Rates
from app.resolve.names import person_name, same_person

SOURCE = "billing"
CENT = Decimal("0.01")
HOURS = Decimal(8)
OVERTIME = Decimal("1.5")

_REF = re.compile(r"\bref\s+(P-[\w-]+)", re.IGNORECASE)
_SHIFT = re.compile(r"\b(Day|Night)\b", re.IGNORECASE)
_NAME = re.compile(r"\b(?:replacement|overtime)\s+(.+?)\s*(?:\(|$)", re.IGNORECASE)


def billable_amount(rate: Decimal, overtime: bool, burden: Decimal, markup: Decimal) -> Decimal:
    amount = HOURS * rate * (OVERTIME if overtime else 1) * (1 + burden) * (1 + markup)
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


def parse_line(description: str) -> dict:
    """The reference, shift and named coverer a coverage line mentions."""
    ref, shift, name = (_REF.search(description), _SHIFT.search(description), _NAME.search(description))
    return {"ref": ref.group(1) if ref else None,
            "shift": shift.group(1).upper() if shift else None,
            "name": name.group(1).strip() if name else None}


def bill_coverage(coverage: list[dict], buildings: list[dict], employees: dict[str, dict], rates: Rates,
                  invoice_lines: list[dict], line_building: dict[str, str]) -> tuple[dict, Flags]:
    """coverage: core.coverage rows. invoice_lines: raw.invoice_line rows for
    the period; line_building maps their site to a building. Returns
    core.coverage_billing rows (one per filled posting at a billable
    building) and flags."""
    flags = Flags()
    terms = {b["building_name"]: b for b in buildings}
    billable = {name for name, b in terms.items() if b["coverage_billable"]}

    rows: dict[str, dict] = {}
    for posting in coverage:
        building = posting["building_name"]
        if building not in billable or posting["status"] != "FILLED":
            continue
        emp = employees.get(posting["covering_employee_id"])
        rate = rates.base_rate(emp, posting["shift_date"]) if emp else None
        amount = None
        if rate is None:
            flags.add(SOURCE, posting["posting_id"], "Covering employee or their rate is unknown",
                      "No billable amount computed", 0.3)
        else:
            amount = billable_amount(rate, posting["fill_type"] == "OT",
                                     rates.burden[emp["rate_group"]], terms[building]["markup"])
        rows[posting["posting_id"]] = {
            "posting_id": posting["posting_id"], "building_name": building,
            "shift_date": posting["shift_date"], "shift": posting["shift"],
            "covering_employee_id": posting["covering_employee_id"], "fill_type": posting["fill_type"],
            "base_rate": rate, "billable_amount": amount, "billed": False,
            "invoice_no": None, "invoice_line_no": None, "billed_amount": None, "match_method": None,
        }

    # Lines with a reference first, then lines naming the coverer, so a vaguer
    # line can never take a posting that a more precise line identifies.
    coverage_lines = [l for l in invoice_lines if (l["line_type"] or "").upper() == "COVERAGE"]
    coverage_lines.sort(key=lambda l: (parse_line(l["description"] or "")["ref"] is None,
                                       parse_line(l["description"] or "")["name"] is None))
    for line in coverage_lines:
        building = line_building.get(line["site"])
        ref = f"{line['invoice_no']} line {line['line_no']}"
        if building not in billable:
            flags.add(SOURCE, ref, f"Coverage billed at {line['site']!r}, where coverage is not billable",
                      "Kept in revenue as invoiced", 0.5)
            continue
        posting_id, method = _match(line, building, rows, employees)
        if posting_id is None:
            flags.add(SOURCE, ref, f"Coverage line {line['description']!r} matches {method}",
                      "Kept in revenue as invoiced; no posting marked billed", 0.4)
            continue
        row = rows[posting_id]
        row.update(billed=True, invoice_no=line["invoice_no"], invoice_line_no=line["line_no"],
                   billed_amount=line["amount"], match_method=method)
        if row["billable_amount"] is not None and line["amount"] != row["billable_amount"]:
            flags.add(SOURCE, ref,
                      f"Coverage for {posting_id} billed at ${line['amount']:,.2f}; the agreement gives "
                      f"${row['billable_amount']:,.2f}", "Invoice kept as issued; needs a person", 0.6)

    return {core.coverage_billing: sorted(rows.values(), key=lambda r: r["posting_id"])}, flags


def _match(line: dict, building: str, rows: dict[str, dict], employees: dict) -> tuple[str | None, str]:
    """(posting id, how it was matched), or (None, why not)."""
    parsed = parse_line(line["description"] or "")
    if parsed["ref"]:
        row = rows.get(parsed["ref"])
        if row is None or row["building_name"] != building:
            return None, f"reference {parsed['ref']}, which is not a filled posting at {building}"
        if row["billed"]:
            return None, f"reference {parsed['ref']}, which another line already billed"
        return parsed["ref"], "REFERENCE"

    candidates = [r for r in rows.values() if not r["billed"] and r["building_name"] == building
                  and r["shift_date"] == line["service_date"]
                  and (parsed["shift"] is None or r["shift"] == parsed["shift"])]
    method = "DATE_SHIFT"
    if parsed["name"]:  # the line names the coverer: only their posting fits
        named = person_name(parsed["name"])
        candidates = [r for r in candidates if named and r["covering_employee_id"] in employees
                      and same_person(named, person_name(
                          f"{employees[r['covering_employee_id']]['last_name']}, "
                          f"{employees[r['covering_employee_id']]['first_name']}"))]
        method = "DATE_SHIFT_NAME"
    if len(candidates) > 1:
        candidates = [r for r in candidates if r["billable_amount"] == line["amount"]]
        method = "DATE_SHIFT_AMOUNT"
    if len(candidates) == 1:
        return candidates[0]["posting_id"], method
    return None, ("several unbilled postings" if candidates else "no unbilled posting") + \
        f" on {line['service_date']} {parsed['shift'] or ''}".rstrip()

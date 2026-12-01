"""AR aging as of the end of the period (KPI definitions, "AR aging").

  * An invoice's open balance is its amount less the payments applied to it.
  * A credit memo is open at its own amount and is aged from its document date.
  * Every open item is aged by days past its due date, into the buckets
    current (0 or fewer), 1_30, 31_60, 61_90 and over_90.

Only documents dated on or before the as-of date count, from both legal
entities. A payment applied to no invoice, or to one the report does not
list, cannot be placed and is flagged.
"""

from __future__ import annotations

import collections
import datetime as dt
from decimal import Decimal

from app.resolve import schema as core
from app.resolve.exceptions import Flags

SOURCE = "ar_aging"
BUCKETS = ("current", "1_30", "31_60", "61_90", "over_90")


def bucket(days_past_due: int) -> str:
    if days_past_due <= 0:
        return "current"
    if days_past_due <= 30:
        return "1_30"
    if days_past_due <= 60:
        return "31_60"
    if days_past_due <= 90:
        return "61_90"
    return "over_90"


def age_receivables(items: list[dict], as_of: dt.date) -> tuple[dict, Flags]:
    """items: raw.ar_item rows (signed amounts: payments and credits negative).
    Returns core.ar_open_item rows and flags."""
    flags = Flags()
    items = [i for i in items if i["doc_date"] is None or i["doc_date"] <= as_of]
    invoices = {(i["entity_code"], i["doc_no"]): i for i in items if i["doc_type"] == "INV"}
    applied = collections.defaultdict(Decimal)

    for item in items:
        if item["doc_type"] != "PMT":
            continue
        target = (item["entity_code"], item["apply_to"])
        if item["apply_to"] and target in invoices:
            applied[target] += item["amount"]
        else:
            flags.add(SOURCE, f"{item['entity_code']} {item['doc_no']}",
                      f"Payment of ${-item['amount']:,.2f} is applied to "
                      f"{item['apply_to'] or 'no invoice'}, which is not an open-receivables invoice",
                      "Left out of the aging; needs a person", 0.4)

    rows = []
    for item in items:
        if item["doc_type"] == "INV":
            open_amount = item["amount"] + applied[(item["entity_code"], item["doc_no"])]
            aged_from = item["due_date"] or item["doc_date"]
        elif item["doc_type"] == "CM":
            open_amount = item["amount"]
            aged_from = item["doc_date"]
        else:
            continue
        if open_amount == 0:
            continue
        if open_amount < 0 and item["doc_type"] == "INV":
            flags.add(SOURCE, f"{item['entity_code']} {item['doc_no']}",
                      f"Payments exceed the invoice by ${-open_amount:,.2f}", "Overpayment aged as a credit", 0.6)
        days = (as_of - aged_from).days
        rows.append({"entity_code": item["entity_code"], "customer_no": item["customer_no"],
                     "doc_type": item["doc_type"], "doc_no": item["doc_no"], "doc_date": item["doc_date"],
                     "due_date": item["due_date"], "amount": item["amount"],
                     "applied": applied.get((item["entity_code"], item["doc_no"]), Decimal("0")),
                     "open_amount": open_amount, "days_past_due": days, "bucket": bucket(days),
                     "source_ref": f"{item['source_file']}:{item['source_row']}"})
    return {core.ar_open_item: rows}, flags


def aging_totals(open_items: list[dict]) -> list[dict]:
    """One row per bucket, in order, with the open amount (zero if none)."""
    totals = {b: Decimal("0.00") for b in BUCKETS}
    for item in open_items:
        totals[item["bucket"]] += item["open_amount"]
    return [{"bucket": b, "open_amount": totals[b]} for b in BUCKETS]

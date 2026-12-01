"""AR aging: open balances, credit memos, buckets."""

import datetime as dt
from decimal import Decimal

from app.metrics.ar import age_receivables, aging_totals, bucket
from app.resolve import schema as core

D = Decimal
OCT_31 = dt.date(2026, 10, 31)


def item(doc_type, doc_no, amount, doc_date, due_date=None, apply_to=None):
    return {"entity_code": "NBS", "customer_no": "C-1", "doc_type": doc_type, "doc_no": doc_no,
            "apply_to": apply_to, "doc_date": doc_date, "due_date": due_date, "amount": D(amount),
            "source_file": "ar.txt", "source_row": 1}


def test_buckets_by_days_past_due():
    assert [bucket(d) for d in (-5, 0, 1, 30, 31, 60, 61, 90, 91)] == \
        ["current", "current", "1_30", "1_30", "31_60", "31_60", "61_90", "61_90", "over_90"]


def test_payments_reduce_invoices_and_credit_memos_age_from_their_date():
    items = [
        item("INV", "I-1", "1000.00", dt.date(2026, 9, 30), dt.date(2026, 10, 30)),
        item("PMT", "P-1", "-600.00", dt.date(2026, 10, 27), apply_to="I-1"),
        item("INV", "I-2", "500.00", dt.date(2026, 8, 31), dt.date(2026, 9, 30)),
        item("PMT", "P-2", "-500.00", dt.date(2026, 9, 28), apply_to="I-2"),   # fully paid
        item("CM", "C-1", "-50.00", dt.date(2026, 10, 27)),
        item("INV", "I-3", "900.00", dt.date(2026, 11, 2), dt.date(2026, 12, 2)),  # after as-of
    ]
    rows, flags = age_receivables(items, OCT_31)
    open_items = {r["doc_no"]: r for r in rows[core.ar_open_item]}

    assert set(open_items) == {"I-1", "C-1"}
    assert (open_items["I-1"]["open_amount"], open_items["I-1"]["bucket"]) == (D("400.00"), "1_30")
    assert (open_items["C-1"]["days_past_due"], open_items["C-1"]["bucket"]) == (4, "1_30")
    assert aging_totals(rows[core.ar_open_item])[1] == {"bucket": "1_30", "open_amount": D("350.00")}
    assert not flags


def test_payment_applied_to_an_unknown_invoice_is_flagged():
    _, flags = age_receivables([item("PMT", "P-9", "-10.00", dt.date(2026, 10, 1), apply_to="I-404")], OCT_31)
    assert "not an open-receivables invoice" in flags[0].issue

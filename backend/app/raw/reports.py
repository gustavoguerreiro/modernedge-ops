"""Parsers for the finance ERP's printed reports.

Each report is a print layout, not a data format, so each needs its own
parser. Every parser checks its rows against the control figures the ERP
prints (report total, record count, department and entity totals) and raises
ReportIntegrityError when they disagree. A mismatch means the report was
truncated or our parser misread it, and either way the figures built on it
would not tie, so the run stops instead of continuing with wrong numbers.

Returned rows match the raw tables. source_row is the line number in the
report file (line 1 = first line), so a figure can be traced to the exact
printed line.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
from decimal import Decimal


class ReportIntegrityError(Exception):
    """A report's rows do not add up to its own printed control figures."""


# --- Value parsing ----------------------------------------------------------------

def parse_amount(text: str) -> Decimal:
    """ERP amount text to an exact Decimal.

    Forms seen: "72,400.00", "(1,250.00)" (negative, invoice register) and
    "65623.45-" (negative with trailing minus, receivables).
    """
    s = text.strip().replace(",", "")
    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative, s = True, s[1:-1]
    if s.endswith("-"):
        negative, s = True, s[:-1]
    if s.startswith("-"):
        negative, s = True, s[1:]
    value = Decimal(s)  # raises on anything that is not a number
    return -value if negative else value


def parse_mdy(text: str | None) -> dt.date | None:
    """"10/31/26" -> 2026-10-31. Empty -> None."""
    return dt.datetime.strptime(text.strip(), "%m/%d/%y").date() if text and text.strip() else None


def parse_dmy(text: str | None) -> dt.date | None:
    """Oracle style "31-AUG-26" -> 2026-08-31. Empty -> None."""
    return dt.datetime.strptime(text.strip().title(), "%d-%b-%y").date() if text and text.strip() else None


def _check(label: str, computed: Decimal, printed: Decimal) -> None:
    if computed != printed:
        raise ReportIntegrityError(f"{label}: rows add up to {computed}, report prints {printed}")


# --- INV_REG: invoice register (CSV below banner lines) ---------------------------

def parse_invoice_register(text: str, entity_code: str, source: str) -> list[dict]:
    lines = text.splitlines()
    try:
        header_idx = next(i for i, line in enumerate(lines) if line.startswith("Invoice,"))
    except StopIteration:
        raise ReportIntegrityError(f"{source}: no 'Invoice,' header line") from None

    rows, printed_total = [], None
    # csv handles quoted fields such as "72,400.00" or "Supplies: paper, liners".
    reader = csv.DictReader(io.StringIO("\n".join(lines[header_idx:])))
    for offset, rec in enumerate(reader, start=1):
        line_no = header_idx + 1 + offset  # 1-based line in the file
        if not rec.get("Invoice"):
            if (rec.get("Description") or "").strip() == "REPORT TOTAL":
                printed_total = parse_amount(rec["Amount"])
            continue  # blank or footer line
        rows.append({
            "entity_code": entity_code,
            "invoice_no": rec["Invoice"].strip(),
            "invoice_date": parse_mdy(rec["Inv Date"]),
            "customer_no": rec["Cust No"].strip(),
            "customer_name": rec["Customer"].strip(),
            "service_period": rec["Svc Period"].strip(),
            "site": rec["Site"].strip(),
            "line_no": int(rec["Ln"]),
            "line_type": rec["Type"].strip(),
            "service_date": parse_mdy(rec["Svc Date"]),
            "description": rec["Description"].strip(),
            "amount": parse_amount(rec["Amount"]),
            "source_file": source,
            "source_row": line_no,
        })

    if printed_total is None:
        raise ReportIntegrityError(f"{source}: no REPORT TOTAL line (truncated report?)")
    _check(f"{source} REPORT TOTAL", sum((r["amount"] for r in rows), Decimal("0")), printed_total)
    return rows


# --- AR_OPEN: open receivables (pipe delimited) -----------------------------------

_AR_TRAILER = re.compile(r"\*\*\* END OF REPORT \*\*\*\s+(?P<count>\d+) RECORDS")


def parse_open_receivables(text: str, entity_code: str, source: str) -> list[dict]:
    lines = text.splitlines()
    header = [h.strip() for h in lines[0].split("|")]
    if header[:2] != ["ENTITY", "CUST_NO"]:
        raise ReportIntegrityError(f"{source}: unexpected header {header}")

    rows, printed_count = [], None
    for line_no, line in enumerate(lines[1:], start=2):
        trailer = _AR_TRAILER.search(line)
        if trailer:
            printed_count = int(trailer["count"])
            continue
        if not line.strip():
            continue
        rec = dict(zip(header, (v.strip() for v in line.split("|"))))
        rows.append({
            "entity_code": rec["ENTITY"] or entity_code,
            "customer_no": rec["CUST_NO"],
            "customer_name": rec["CUST_NAME"],
            "doc_type": rec["DOC_TYPE"],
            "doc_no": rec["DOC_NO"],
            "apply_to": rec["APPLY_TO"] or None,
            "doc_date": parse_dmy(rec["DOC_DATE"]),
            "due_date": parse_dmy(rec["DUE_DATE"]),
            "amount": parse_amount(rec["AMOUNT"]),
            "source_file": source,
            "source_row": line_no,
        })

    if printed_count is None:
        raise ReportIntegrityError(f"{source}: no END OF REPORT trailer (truncated report?)")
    if printed_count != len(rows):
        raise ReportIntegrityError(f"{source}: read {len(rows)} records, report prints {printed_count}")
    return rows


# --- GL_LABOR: labor cost detail (fixed width) ------------------------------------

_DEPT_TOTAL = re.compile(r"^\s*DEPT\s+(?P<dept>\S+)\s+TOTAL\s+(?P<amount>\S+)\s*$")
_ENTITY_TOTAL = re.compile(r"^\s*ENTITY TOTAL\s+(?P<amount>\S+)\s*$")
_RULER = re.compile(r"^[-\s]+$")


def _column_spans(ruler: str) -> list[tuple[int, int]]:
    """Column boundaries from the dashed ruler under the header.

    "----  ----  ------" -> [(0, 4), (6, 10), (12, 18)]. Each run of dashes
    marks one column; this is how a fixed-width print layout says where its
    columns are, so we read it instead of hard-coding character positions.
    The last column is extended to the end of the line, since amounts are
    right-aligned and may run past the ruler.
    """
    spans = [(m.start(), m.end()) for m in re.finditer(r"-+", ruler)]
    if spans:
        spans[-1] = (spans[-1][0], 10_000)
    return spans


def parse_gl_labor(text: str, entity_code: str, source: str) -> list[dict]:
    rows: list[dict] = []
    spans: list[tuple[int, int]] | None = None
    dept_totals: dict[str, Decimal] = {}
    entity_total: Decimal | None = None

    for line_no, line in enumerate(text.splitlines(), start=1):
        if _RULER.match(line) and "-" in line:
            spans = _column_spans(line)  # repeated on every page; identical
            continue
        if m := _DEPT_TOTAL.match(line):
            dept_totals[m["dept"]] = parse_amount(m["amount"])
            continue
        if m := _ENTITY_TOTAL.match(line):
            entity_total = parse_amount(m["amount"])
            continue
        if spans is None or len(spans) < 5 or not line.strip():
            continue

        dept, account, name, week, amount = (line[a:b].strip() for a, b in spans[:5])
        # Data lines start with numeric department and account codes; page
        # banners, headers and footers do not.
        if not (dept.isdigit() and account.isdigit()):
            continue
        rows.append({
            "entity_code": entity_code,
            "department": dept,
            "account": account,
            "account_name": name,
            "week_ending": parse_mdy(week),
            "amount": parse_amount(amount),
            "source_file": source,
            "source_row": line_no,
        })

    if entity_total is None:
        raise ReportIntegrityError(f"{source}: no ENTITY TOTAL line (truncated report?)")
    for dept, printed in dept_totals.items():
        computed = sum((r["amount"] for r in rows if r["department"] == dept), Decimal("0"))
        _check(f"{source} DEPT {dept} TOTAL", computed, printed)
    _check(f"{source} ENTITY TOTAL", sum((r["amount"] for r in rows), Decimal("0")), entity_total)
    return rows

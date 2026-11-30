"""Readers for the client's files in DATA_DIR.

Each reader takes a path and returns a list of dicts shaped like its raw
table. They are pure functions (no database), so they are tested directly.

Two rules keep them working on a dataset we have not seen:
  * Files are found by folder and pattern, never by exact name: the clock
    exports, for instance, carry date ranges in their names.
  * Columns are found by header name, not by position, and a file whose
    header we do not recognise stops the run with a clear error instead of
    being loaded into the wrong columns.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import re
from pathlib import Path

import openpyxl
from pypdf import PdfReader


class SourceFormatError(Exception):
    """A client file does not have the structure we expect."""


# --- Discovery ------------------------------------------------------------------

def find_files(data_dir: Path, folder: str, pattern: str, *, required: bool = True) -> list[Path]:
    """Files matching `pattern` in DATA_DIR/folder, sorted by name for a stable order."""
    found = sorted((data_dir / folder).glob(pattern))
    if required and not found:
        raise SourceFormatError(f"no {pattern} found in {data_dir / folder}")
    return found


# --- Helpers --------------------------------------------------------------------

def _text(value) -> str | None:
    """A cell or field as text, None when empty.

    Spreadsheet cells can arrive typed (dates, times, numbers) depending on how
    the file was saved. They are turned into stable text here so the raw layer
    holds one kind of value; the next layer parses them.
    """
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    text = str(value).strip()
    return text or None


def _read_csv(path: Path) -> tuple[list[str], list[tuple[int, dict]]]:
    """Header and (file line number, row) pairs. Line 1 is the header.

    utf-8-sig strips the byte-order mark Excel adds when saving CSV.
    """
    with path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        rows = [(i, row) for i, row in enumerate(reader, start=2)]
        return list(reader.fieldnames or []), rows


# --- HR roster ------------------------------------------------------------------

def read_hr_roster(path: Path) -> list[dict]:
    """hr/hr_roster.csv.

    Two headers carry a date or year in their name
    (sick_days_remaining_2026_10_01, clinic_day_used_2026), so they are
    matched by prefix and the date is kept alongside the value.
    """
    header, rows = _read_csv(path)
    sick_col = next((h for h in header if h.startswith("sick_days_remaining")), None)
    clinic_col = next((h for h in header if h.startswith("clinic_day_used")), None)
    if "employee_id" not in header or sick_col is None or clinic_col is None:
        raise SourceFormatError(f"{path.name}: unexpected header {header}")
    sick_as_of = sick_col.removeprefix("sick_days_remaining").strip("_") or None

    plain = ["employee_id", "last_name", "first_name", "middle_initial", "job_class",
             "union_member", "local_member_no", "home_location", "department", "shift",
             "employment_type", "hire_date", "status", "termination_date", "primary_language"]
    return [
        {
            **{col: _text(row.get(col)) for col in plain},
            "sick_days_remaining": _text(row[sick_col]),
            "sick_days_as_of": sick_as_of,
            "clinic_day_used": _text(row[clinic_col]),
            "source_file": path.name,
            "source_row": line,
        }
        for line, row in rows
    ]


# --- Personnel Action Forms ----------------------------------------------------

def read_paf_document(path: Path) -> dict:
    """Register one scanned form: its bytes, hash, page count and whether it
    has a text layer.

    The bytes are kept so the resolution step reads the form from `raw` like
    every other source. The hash identifies the form's content, so reading it
    with a model (which costs money) is never repeated for the same file.
    """
    data = path.read_bytes()
    reader = PdfReader(path)
    has_text = any((page.extract_text() or "").strip() for page in reader.pages)
    return {
        "file_name": path.name,
        "content": data,
        "sha256": hashlib.sha256(data).hexdigest(),
        "page_count": len(reader.pages),
        "has_text_layer": has_text,
        "source_file": path.name,
        "source_row": 1,
    }


# --- Time clock -----------------------------------------------------------------

# Header of each known clock export layout, in our column order:
# badge, employee_name, site, event, punch_time, device.
PUNCH_LAYOUTS = {
    "v1": ["badge_no", "employee_name", "site", "punch_type", "punch_time", "device_id"],
    "v2": ["EmpBadge", "Name", "SiteCode", "Event", "Timestamp", "Terminal"],
}


def read_ta_punches(path: Path) -> list[dict]:
    """One clock export. The layout is recognised from the header, not the file name."""
    header, rows = _read_csv(path)
    layout = next((name for name, cols in PUNCH_LAYOUTS.items() if header == cols), None)
    if layout is None:
        raise SourceFormatError(f"{path.name}: unknown clock export header {header}")
    cols = PUNCH_LAYOUTS[layout]
    targets = ["badge", "employee_name", "site", "event", "punch_time", "device"]
    return [
        {
            "layout": layout,
            # Badge kept verbatim, leading zeros included ("0010041" vs "10041").
            **{target: _text(row[col]) for target, col in zip(targets, cols)},
            "source_file": path.name,
            "source_row": line,
        }
        for line, row in rows
    ]


def read_ta_site_codes(path: Path) -> list[dict]:
    header, rows = _read_csv(path)
    if header[:2] != ["SiteCode", "SiteName"]:
        raise SourceFormatError(f"{path.name}: unexpected header {header}")
    return [
        {"site_code": _text(row["SiteCode"]), "site_name": _text(row["SiteName"]),
         "status": _text(row.get("Status")), "source_file": path.name, "source_row": line}
        for line, row in rows
    ]


# --- Spreadsheets ---------------------------------------------------------------

def _sheet_rows(path: Path, required: set[str]) -> list[tuple[int, dict]]:
    """Rows below the header row of the first sheet, keyed by header name.

    The header is the first row containing every name in `required`; title
    rows above it (e.g. "LABOR BUDGET - FY26") are skipped. Returns
    (spreadsheet row number, row) pairs, skipping fully empty rows.
    """
    sheet = openpyxl.load_workbook(path, read_only=True, data_only=True).worksheets[0]
    header: list[str] | None = None
    result = []
    for number, values in enumerate(sheet.iter_rows(values_only=True), start=1):
        if header is None:
            names = [_text(v) for v in values]
            if required <= set(names):
                header = names
            continue
        if all(v is None for v in values):
            continue
        result.append((number, {name: v for name, v in zip(header, values) if name}))
    if header is None:
        raise SourceFormatError(f"{path.name}: no header row with columns {sorted(required)}")
    return result


def read_callout_log(path: Path) -> list[dict]:
    """Reception's call-out spreadsheet. source_row = spreadsheet row number."""
    columns = {"Date": "date", "Time": "time", "Taken By": "taken_by", "Channel": "channel",
               "VM Received": "vm_received", "Caller": "caller", "Message": "message",
               "Sent to Ops": "sent_to_ops"}
    rows = _sheet_rows(path, {"Date", "Caller", "Message"})
    return [
        {**{target: _text(row.get(source)) for source, target in columns.items()},
         "source_file": path.name, "source_row": number}
        for number, row in rows
    ]


def read_labor_budget(path: Path) -> list[dict]:
    """The old labor budget. Only employee lines: subtotal rows have no Employee."""
    columns = {"Building": "building", "Position": "position", "Employee": "employee",
               "Shift": "shift", "Status": "status", "Wkly Hrs": "weekly_hours", "Rate": "rate"}
    rows = _sheet_rows(path, {"Building", "Employee"})
    return [
        {**{target: _text(row.get(source)) for source, target in columns.items()},
         "source_file": path.name, "source_row": number}
        for number, row in rows
        if _text(row.get("Employee"))
    ]


# --- Group chat export ----------------------------------------------------------

# "[10/07/26, 9:47:00 AM] Carmen Ortiz: Jelena just texted me, ..."
# Some exports put a narrow no-break space before AM/PM; \s matches it.
_CHAT_LINE = re.compile(r"^\[(?P<at>\d{1,2}/\d{1,2}/\d{2,4},\s*\d{1,2}:\d{2}(?::\d{2})?\s*[AP]M)\]\s(?P<rest>.*)$")
# A sender is a short name before the first ": ". System lines
# ("Paul Brennan created group ...") have no such separator.
_SENDER = re.compile(r"^(?P<sender>[^:]{1,60}?):\s(?P<text>.*)$", re.DOTALL)


def read_chat_export(path: Path) -> list[dict]:
    """Messaging-app export. A line not starting with "[date, time]" continues
    the previous message (multi-line messages)."""
    messages: list[dict] = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), start=1):
        match = _CHAT_LINE.match(line)
        if match is None:
            if messages and line.strip():
                messages[-1]["text"] += "\n" + line
            continue
        rest = match["rest"]
        sender_match = _SENDER.match(rest)
        messages.append({
            "sent_at": match["at"],
            "sender": sender_match["sender"].strip() if sender_match else None,
            "text": sender_match["text"] if sender_match else rest,
            "source_file": path.name,
            "source_row": line_no,
        })
    return messages


# --- Contracts ------------------------------------------------------------------

def read_contract_pages(path: Path) -> list[dict]:
    """Text of each page of a signed agreement, amendment or wage schedule."""
    reader = PdfReader(path)
    return [
        {"file_name": path.name, "page_no": number, "text": page.extract_text() or "",
         "source_file": path.name, "source_row": number}
        for number, page in enumerate(reader.pages, start=1)
    ]

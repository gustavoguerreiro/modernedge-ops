"""Coverage backup notes: one per billable coverage shift (Part B7).

Cost-plus clients pay for coverage labor only when the invoice line carries a
backup note for the shift (docs/backup_note_templates.md of the package).
Each client's Exhibit C picks the template (core.client.backup_template, D-012):

  * Template A, full detail: the replacement's name and their time on site,
    from the covering employee's first clock-in and last clock-out.
  * Template B, no names: confirms that a replacement was provided.

A billable coverage shift is a row of core.coverage_billing: a filled posting
at a building whose agreement makes coverage billable, with its billable
amount (billing.py, the KPI definition). Billed or not, it gets a note: the
note is what lets the invoice line be paid.

Rules for both templates, applied here:
  * the absent employee is never named, and the reason for the absence is
    never stated: neither is even passed to the template;
  * a value that cannot be found is written "Not recorded", and the shift is
    listed in exceptions.csv. The templates require this for a missing
    clock-in or clock-out; the same is done for any other missing value,
    rather than leaving a blank or skipping the note.
"""

from __future__ import annotations

import datetime as dt
import re

from app.metrics.billing import HOURS
from app.resolve import schema as core
from app.resolve.attendance import SHIFT_LENGTH, SHIFTS
from app.resolve.exceptions import Flags

SOURCE = "backup_notes"
NOT_RECORDED = "Not recorded"
SHIFT_START = dict(SHIFTS)
LABEL_WIDTH = 19   # "Posting reference: " is the longest label; values line up after it

# A note is saved as <posting_id>.txt. The id comes from the dispatch API, so
# it must be a plain file name before it is used as one (no "/" or "..").
_SAFE_FILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def _line(label: str, value: str) -> str:
    return f"{label}:".ljust(LABEL_WIDTH) + value


def _time(moment: dt.datetime | dt.time | None) -> str:
    """24-hour clock time, as the shifts are written (07:00, 16:00)."""
    return NOT_RECORDED if moment is None else moment.strftime("%H:%M")


def scheduled_hours(day: dt.date, shift: str) -> tuple[dt.time, dt.time]:
    """Start and end of a shift from the KPI definitions (Night ends at 00:00)."""
    start = dt.datetime.combine(day, SHIFT_START[shift])
    return start.time(), (start + SHIFT_LENGTH).time()


def render(template: str, note: dict) -> str:
    """The note's text in the template's layout. `note` holds display values
    only; nothing about the absent employee is in it."""
    shift = note["shift"].title()   # DAY -> Day
    lines = ["COVERAGE BACKUP NOTE",
             _line("Client", note["client"]),
             _line("Building", note["building"]),
             _line("Date of service", note["date"].strftime("%m/%d/%Y"))]
    if template == "A":
        start, end = scheduled_hours(note["date"], note["shift"])
        lines += [_line("Shift", f"{shift}, {_time(start)} to {_time(end)}"),
                  _line("Position covered", note["position"]),
                  _line("Coverage type", note["coverage_type"]),
                  _line("Replacement", note["replacement"]),
                  _line("On site", f"{_time(note['first_in'])} to {_time(note['last_out'])}")]
    else:
        lines += [_line("Shift", shift),
                  _line("Position covered", note["position"]),
                  _line("Coverage", "Replacement provided")]
    lines += [_line("Billable hours", f"{HOURS:.2f}"),
              _line("Billable amount", note["amount"]),
              _line("Posting reference", note["posting_id"])]
    return "\n".join(lines) + "\n"


def backup_notes(billing: list[dict], coverage: list[dict], buildings: list[dict], clients: list[dict],
                 employees: dict[str, dict], attendance: list[dict]) -> tuple[dict, Flags]:
    """billing: core.coverage_billing rows (the billable coverage shifts).
    Returns core.backup_note rows, one per shift, and the flags."""
    flags = Flags()
    postings = {c["posting_id"]: c for c in coverage}
    client_of = {b["building_name"]: b["client_name"] for b in buildings}
    template_of = {c["client_name"]: c["backup_template"] for c in clients}
    worked = {(a["employee_id"], a["shift_date"], a["shift"]): a for a in attendance}

    rows = []
    for shift in billing:
        posting_id = shift["posting_id"]
        if not _SAFE_FILE_NAME.match(posting_id):
            flags.add(SOURCE, posting_id, "Posting id cannot be used as a file name",
                      "No backup note written; needs a person", 0.2)
            continue

        building = shift["building_name"]
        client = client_of.get(building)
        template = template_of.get(client)
        if template not in ("A", "B"):
            # terms.py already chooses B when Exhibit C is unclear; this only
            # guards against a building whose client is missing.
            flags.add(SOURCE, posting_id, f"No backup note template known for {building}",
                      "Template B (no names) used", 0.5)
            template = "B"

        posting = postings.get(posting_id, {})
        absent = employees.get(posting.get("absent_employee_id"))
        covering = employees.get(shift["covering_employee_id"])
        punches = worked.get((shift["covering_employee_id"], shift["shift_date"], shift["shift"]), {})
        amount = shift["billable_amount"]

        note = {
            "posting_id": posting_id, "client": client or NOT_RECORDED, "building": building,
            "date": shift["shift_date"], "shift": shift["shift"],
            # The post covered is the absent employee's job; their name and why
            # they were out are never put in the note.
            "position": (absent or {}).get("job_class") or NOT_RECORDED,
            "coverage_type": "Overtime" if shift["fill_type"] == "OT" else "Replacement",
            "replacement": covering["full_name"] if covering else NOT_RECORDED,
            "first_in": punches.get("first_in"), "last_out": punches.get("last_out"),
            "amount": f"${amount:,.2f}" if amount is not None else NOT_RECORDED,
        }

        # What the note could not state. Times and the name only appear in Template A.
        missing = []
        if note["client"] == NOT_RECORDED:
            missing.append("client")
        if note["position"] == NOT_RECORDED:
            missing.append("position covered")
        if note["amount"] == NOT_RECORDED:
            missing.append("billable amount")
        if template == "A":
            if note["replacement"] == NOT_RECORDED:
                missing.append("replacement")
            if note["first_in"] is None:
                missing.append("clock-in")
            if note["last_out"] is None:
                missing.append("clock-out")
        if missing:
            only_times = set(missing) <= {"clock-in", "clock-out"}
            flags.add(SOURCE, posting_id,
                      f"Backup note (Template {template}) for {building} on {shift['shift_date']}: "
                      f"{', '.join(missing)} not recorded",
                      "Note written with \"Not recorded\"; the invoice line needs a person to confirm it",
                      # A missing punch is the case the templates foresee; any
                      # other gap means the note cannot back the invoice yet.
                      0.9 if only_times else 0.3)

        rows.append({"posting_id": posting_id, "client_name": client, "building_name": building,
                     "shift_date": shift["shift_date"], "template": template,
                     "missing": ", ".join(missing) or None, "text": render(template, note)})

    return {core.backup_note: rows}, flags

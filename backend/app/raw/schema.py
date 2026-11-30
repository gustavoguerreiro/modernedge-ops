"""Tables of the `raw` schema, one per source.

Conventions:
  * Every table records where each row came from: `source_file` (file name or
    API endpoint) and `source_row` (row/line number in the file, or the item's
    position in the API response). Together they are the row's provenance.
  * Values from client files are stored as the text the client wrote. Typing
    and cleaning happen in the next layer, where each conversion can be
    checked and, if it fails, reported as an exception instead of lost.
  * Finance reports are the exception: they are print layouts, so parsing
    them into rows (with amounts as numbers) is part of loading them. The
    parsers check the printed control totals, and the full report text is
    kept in `finance_report` for reference.
  * API records also keep the full JSON `payload`, so no field is dropped
    even if we did not anticipate needing it.

The whole schema is dropped and rebuilt on every run (see ingest/load.py), so
these definitions are always the truth: no migrations are needed for raw.
"""

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    Table,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB

SCHEMA = "raw"
metadata = MetaData(schema=SCHEMA)

# Money: 14 digits, 2 decimals. Exact decimal arithmetic, never float.
Money = Numeric(14, 2)


def _provenance() -> list[Column]:
    """Columns every raw table carries to point back at its source."""
    return [
        Column("source_file", Text, nullable=False),
        Column("source_row", Integer, nullable=False),
    ]


# --- Client files -------------------------------------------------------------

hr_roster = Table(
    "hr_roster", metadata,
    Column("employee_id", Text), Column("last_name", Text), Column("first_name", Text),
    Column("middle_initial", Text), Column("job_class", Text), Column("union_member", Text),
    Column("local_member_no", Text), Column("home_location", Text), Column("department", Text),
    Column("shift", Text), Column("employment_type", Text), Column("hire_date", Text),
    Column("status", Text), Column("termination_date", Text),
    Column("sick_days_remaining", Text),   # sick_days_remaining_<date> in the file
    Column("sick_days_as_of", Text),       # the <date> part of that header
    Column("clinic_day_used", Text),       # clinic_day_used_<year> in the file
    Column("primary_language", Text),
    *_provenance(),
)

# Scanned forms. Text is extracted later (they are images), here we only
# register each document so it can be referenced and checked for changes.
paf_document = Table(
    "paf_document", metadata,
    Column("file_name", Text, nullable=False),
    Column("content", LargeBinary, nullable=False),   # the PDF itself
    Column("sha256", Text, nullable=False),
    Column("page_count", Integer, nullable=False),
    Column("has_text_layer", Boolean, nullable=False),
    *_provenance(),
)

# Both clock export layouts in one table. `layout` says which one the row came
# from; the columns hold that layout's fields verbatim, by position:
#   v1 (before the firmware update): badge_no, employee_name, site, punch_type, punch_time, device_id
#   v2 (after):                      EmpBadge, Name, SiteCode, Event, Timestamp, Terminal
ta_punch = Table(
    "ta_punch", metadata,
    Column("layout", Text, nullable=False),
    Column("badge", Text), Column("employee_name", Text), Column("site", Text),
    Column("event", Text), Column("punch_time", Text), Column("device", Text),
    *_provenance(),
)

ta_site_code = Table(
    "ta_site_code", metadata,
    Column("site_code", Text), Column("site_name", Text), Column("status", Text),
    *_provenance(),
)

labor_budget_line = Table(
    "labor_budget_line", metadata,
    Column("building", Text), Column("position", Text), Column("employee", Text),
    Column("shift", Text), Column("status", Text),
    Column("weekly_hours", Text), Column("rate", Text),
    *_provenance(),
)

# Reception's call-out spreadsheet. source_row is the spreadsheet row number
# (header = row 1), i.e. the row a person sees when opening the file.
callout_log = Table(
    "callout_log", metadata,
    Column("date", Text), Column("time", Text), Column("taken_by", Text),
    Column("channel", Text), Column("vm_received", Text), Column("caller", Text),
    Column("message", Text), Column("sent_to_ops", Text),
    *_provenance(),
)

# Area managers' group chat. source_row is the line where the message starts.
chat_message = Table(
    "chat_message", metadata,
    Column("sent_at", Text, nullable=False),   # as printed, e.g. "10/07/26, 9:47:00 AM"
    Column("sender", Text),                    # null for system lines
    Column("text", Text, nullable=False),
    *_provenance(),
)

contract_page = Table(
    "contract_page", metadata,
    Column("file_name", Text, nullable=False),
    Column("page_no", Integer, nullable=False),
    Column("text", Text, nullable=False),
    *_provenance(),
)

# --- Dispatch API ---------------------------------------------------------------

dispatch_site = Table(
    "dispatch_site", metadata,
    Column("site_id", Text, nullable=False), Column("name", Text),
    Column("timezone", Text), Column("active", Boolean),
    Column("payload", JSONB, nullable=False),
    *_provenance(),
)

dispatch_worker = Table(
    "dispatch_worker", metadata,
    Column("worker_id", Text, nullable=False), Column("display_name", Text),
    Column("hr_employee_no", Text), Column("phone_last4", Text), Column("active", Boolean),
    Column("payload", JSONB, nullable=False),
    *_provenance(),
)

dispatch_posting = Table(
    "dispatch_posting", metadata,
    Column("posting_id", Text, nullable=False), Column("site_id", Text),
    Column("shift_date", Text), Column("shift", Text), Column("start_local", Text),
    Column("reason", Text), Column("absent_employee_text", Text), Column("status", Text),
    Column("created_at", Text), Column("updated_at", Text),
    Column("payload", JSONB, nullable=False),
    *_provenance(),
)

# One row per event in a posting's history, in the order the API returned them
# (`seq`), so the latest ASSIGNED/UNASSIGNED can be determined later.
dispatch_posting_event = Table(
    "dispatch_posting_event", metadata,
    Column("posting_id", Text, nullable=False), Column("seq", Integer, nullable=False),
    Column("type", Text), Column("at", Text), Column("worker_id", Text),
    Column("fill_type", Text), Column("by", Text),
    Column("payload", JSONB, nullable=False),
    *_provenance(),
)

# --- Finance API ----------------------------------------------------------------

finance_entity = Table(
    "finance_entity", metadata,
    Column("entity_code", Text, nullable=False), Column("name", Text),
    Column("payload", JSONB, nullable=False),
    *_provenance(),
)

finance_customer = Table(
    "finance_customer", metadata,
    Column("entity_code", Text), Column("customer_no", Text), Column("customer_name", Text),
    Column("terms", Text), Column("status", Text),
    Column("payload", JSONB, nullable=False),
    *_provenance(),
)

finance_site = Table(
    "finance_site", metadata,
    Column("site_name", Text), Column("department", Text), Column("description", Text),
    Column("payload", JSONB, nullable=False),
    *_provenance(),
)

# Each report file exactly as the ERP printed it.
finance_report = Table(
    "finance_report", metadata,
    Column("report_code", Text, nullable=False), Column("entity_code", Text, nullable=False),
    Column("period", Text, nullable=False), Column("content", Text, nullable=False),
    *_provenance(),
)

invoice_line = Table(
    "invoice_line", metadata,
    Column("entity_code", Text, nullable=False),
    Column("invoice_no", Text), Column("invoice_date", Date), Column("customer_no", Text),
    Column("customer_name", Text), Column("service_period", Text), Column("site", Text),
    Column("line_no", Integer), Column("line_type", Text), Column("service_date", Date),
    Column("description", Text), Column("amount", Money),
    *_provenance(),
)

ar_item = Table(
    "ar_item", metadata,
    Column("entity_code", Text), Column("customer_no", Text), Column("customer_name", Text),
    Column("doc_type", Text), Column("doc_no", Text), Column("apply_to", Text),
    Column("doc_date", Date), Column("due_date", Date),
    Column("amount", Money),   # signed: payments and credit memos are negative
    *_provenance(),
)

gl_labor_line = Table(
    "gl_labor_line", metadata,
    Column("entity_code", Text, nullable=False),
    Column("department", Text), Column("account", Text), Column("account_name", Text),
    Column("week_ending", Date), Column("amount", Money),
    *_provenance(),
)

# --- Payroll API ----------------------------------------------------------------

payroll_employee = Table(
    "payroll_employee", metadata,
    Column("employee_id", Integer, nullable=False), Column("name", Text), Column("status", Text),
    Column("payload", JSONB, nullable=False),
    *_provenance(),
)

payroll_code = Table(
    "payroll_code", metadata,
    Column("code", Text, nullable=False), Column("description", Text),
    Column("paid", Boolean), Column("union_only", Boolean),
    Column("payload", JSONB, nullable=False),
    *_provenance(),
)

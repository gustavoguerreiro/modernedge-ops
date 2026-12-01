"""Tables of the `core` schema: resolved records.

Like `raw`, the schema is rebuilt from scratch on every run (it is entirely
derived from `raw`), so these definitions are always the truth. Every table
names the document or rows it was resolved from, so a figure built on it can
be traced back.
"""

from sqlalchemy import Boolean, Column, Date, DateTime, Float, Integer, MetaData, Numeric, Table, Text

SCHEMA = "core"
metadata = MetaData(schema=SCHEMA)

Money = Numeric(14, 2)
Rate = Numeric(8, 4)  # percentages as fractions, e.g. 0.1500


# The month being reported on. One row.
period = Table(
    "period", metadata,
    Column("period", Text, nullable=False),         # YYYY-MM
    Column("start_date", Date, nullable=False),
    Column("end_date", Date, nullable=False),
)

# One row per client agreement.
client = Table(
    "client", metadata,
    Column("client_name", Text, primary_key=True),   # as written in the agreement
    Column("contractor", Text, nullable=False),      # signing legal entity
    Column("entity_code", Text),                     # that entity's code in finance
    Column("effective_date", Date, nullable=False),
    Column("backup_template", Text),                 # A, B, or null if coverage not billable
    Column("source_file", Text, nullable=False),
)

# One row per building, with its terms in force at the end of the period.
building = Table(
    "building", metadata,
    Column("building_name", Text, primary_key=True),  # exactly as in Schedule B
    Column("client_name", Text, nullable=False),
    Column("day_posts", Integer, nullable=False),
    Column("night_posts", Integer, nullable=False),
    Column("contracted_headcount", Integer, nullable=False),  # day + night posts
    Column("pricing_basis", Text, nullable=False),     # FIXED_FEE or COST_PLUS
    Column("monthly_fee", Money),
    Column("markup", Rate),
    Column("coverage_billable", Boolean, nullable=False),
    Column("source_file", Text, nullable=False),
    Column("source_ref", Text, nullable=False),        # where in the file, incl. amendments applied
)

# Every dated change to a building's posts, from amendments.
building_post_change = Table(
    "building_post_change", metadata,
    Column("building_name", Text, nullable=False),
    Column("shift", Text, nullable=False),             # DAY or NIGHT
    Column("old_posts", Integer, nullable=False),
    Column("new_posts", Integer, nullable=False),
    Column("effective_date", Date, nullable=False),
    Column("applied", Boolean, nullable=False),        # in force by the end of the period?
    Column("source_file", Text, nullable=False),
)

# Hourly rates. rate_group: UNION (CBA Appendix A) or NON_UNION (rate card).
wage_rate = Table(
    "wage_rate", metadata,
    Column("classification", Text, nullable=False),
    Column("rate_group", Text, nullable=False),
    Column("effective_date", Date, nullable=False),
    Column("hourly_rate", Money, nullable=False),
    Column("source_file", Text, nullable=False),
)

labor_burden = Table(
    "labor_burden", metadata,
    Column("rate_group", Text, primary_key=True),      # UNION or NON_UNION
    Column("burden", Rate, nullable=False),
    Column("source_file", Text, nullable=False),
)

# How each system refers to a building: a site code, an abbreviation, a
# description. Look up with (source, alias); source is timeclock, dispatch,
# finance or labor_budget. Unmapped aliases have no row (they are exceptions).
building_alias = Table(
    "building_alias", metadata,
    Column("source", Text, primary_key=True),
    Column("alias", Text, primary_key=True),          # exactly as the source writes it
    Column("building_name", Text, nullable=False),
    Column("match_method", Text, nullable=False),     # EXACT, ALL_WORDS, SOME_WORDS (names.py)
    Column("confidence", Float, nullable=False),
    Column("active", Boolean, nullable=False),        # as the source marks the code
    Column("source_ref", Text, nullable=False),
)

# Cost centres: the department numbers used by HR and the general ledger.
# building_name is null for a department that is not a building (float pool).
department = Table(
    "department", metadata,
    Column("department_code", Text, primary_key=True),
    Column("department_name", Text),
    Column("building_name", Text),
    Column("entity_code", Text),                      # entity booking its labor (ledger)
    Column("hr_location", Text),                      # HR home location code, e.g. BLD-04
    Column("match_method", Text),                     # FINANCE_SITE or ELIMINATION
    Column("confidence", Float),
    Column("source_ref", Text, nullable=False),
)

# Finance customer records and the client each one belongs to. A client can
# have several; `billing` marks the one its invoices are issued to.
customer = Table(
    "customer", metadata,
    Column("entity_code", Text, primary_key=True),
    Column("customer_no", Text, primary_key=True),
    Column("customer_name", Text, nullable=False),
    Column("client_name", Text),                      # null: matches no agreement
    Column("status", Text),                           # from the customer master
    Column("in_master", Boolean, nullable=False),     # listed by the customers API
    Column("billing", Boolean, nullable=False),
    Column("match_method", Text),
    Column("confidence", Float),
    Column("source_ref", Text, nullable=False),
)

# One row per employee: the HR roster, with approved personnel forms applied.
# Department, building and shift are as of the end of the period.
employee = Table(
    "employee", metadata,
    Column("employee_id", Text, primary_key=True),    # HR id, e.g. E10044
    Column("payroll_id", Text),                       # null: payroll does not know them
    Column("first_name", Text, nullable=False),
    Column("last_name", Text, nullable=False),
    Column("middle_initial", Text),
    Column("full_name", Text, nullable=False),        # "Brian Walker"
    Column("job_class", Text),
    Column("union_member", Boolean, nullable=False),
    Column("rate_group", Text, nullable=False),       # UNION or NON_UNION (wage_rate)
    Column("employment_type", Text),                  # PERMANENT, FLOATER, TEMP
    Column("department_code", Text),
    Column("roster_department_code", Text),           # as the roster says, before forms
    Column("building_name", Text),                    # null for the float pool
    Column("shift", Text),
    Column("hire_date", Date),
    Column("status", Text),                           # HR status after forms
    Column("termination_date", Date),
    Column("payroll_status", Text),
    Column("primary_language", Text),
    Column("sick_days_remaining", Integer),
    Column("sick_days_as_of", Date),
    Column("clinic_day_used", Boolean),
    Column("source_ref", Text, nullable=False),
)

# How each system refers to an employee. Look up with (source, alias); source
# is payroll (payroll id), dispatch (worker id), timeclock (badge) or
# labor_budget ("building|name").
employee_alias = Table(
    "employee_alias", metadata,
    Column("source", Text, primary_key=True),
    Column("alias", Text, primary_key=True),
    Column("employee_id", Text, nullable=False),
    Column("match_method", Text, nullable=False),     # ID or NAME
    Column("confidence", Float, nullable=False),
    Column("source_ref", Text, nullable=False),
)

# Where each employee was assigned, over time. end_date null: still there.
employee_assignment = Table(
    "employee_assignment", metadata,
    Column("employee_id", Text, nullable=False),
    Column("department_code", Text),
    Column("building_name", Text),
    Column("shift", Text),
    Column("start_date", Date),
    Column("end_date", Date),
    Column("source", Text, nullable=False),           # hr_roster or the form applied
)

# Every personnel form read, and what was done with it.
personnel_action = Table(
    "personnel_action", metadata,
    Column("file_name", Text, primary_key=True),
    Column("action", Text, nullable=False),
    Column("employee_id", Text),
    Column("employee_name", Text, nullable=False),    # as written on the form
    Column("effective_date", Date),
    Column("approved", Boolean, nullable=False),      # every approval signed
    Column("applied", Boolean, nullable=False),
    Column("outcome", Text),
)

# Shifts worked, from clock punches: one row per employee, date and shift.
# A night shift is dated the day it starts. Paid at 8 hours (KPI definitions).
attendance = Table(
    "attendance", metadata,
    Column("employee_id", Text, nullable=False),
    Column("shift_date", Date, nullable=False),
    Column("shift", Text, nullable=False),            # DAY or NIGHT
    Column("building_name", Text),                    # where the punches were
    Column("first_in", DateTime),                     # local time; null if no clock-in
    Column("last_out", DateTime),                     # local time; null if no clock-out
    Column("punch_count", Integer, nullable=False),
    Column("source_ref", Text, nullable=False),       # first punch's file and row
)

# Dispatch postings: each open shift, who was out, who covered and how.
coverage = Table(
    "coverage", metadata,
    Column("posting_id", Text, primary_key=True),
    Column("building_name", Text),
    Column("shift_date", Date, nullable=False),
    Column("shift", Text, nullable=False),            # DAY or NIGHT
    Column("reason", Text),                           # CALLOUT or VACATION
    Column("status", Text),                           # FILLED, EXPIRED, CANCELLED
    Column("absent_employee_text", Text),             # as dispatch wrote it
    Column("absent_employee_id", Text),
    Column("covering_worker_id", Text),
    Column("covering_employee_id", Text),
    Column("fill_type", Text),                        # STANDARD or OT
    Column("covering_attendance", Text),              # the punch that confirms it, if any
    Column("source_ref", Text, nullable=False),
)

# Labor tie-out: the ledger's labor cost next to the cost rebuilt from the
# records, by department, week and account. rebuilt_amount is null for an
# account not yet rebuilt (paid leave and its burden come with the call-outs).
labor_tieout = Table(
    "labor_tieout", metadata,
    Column("department_code", Text),
    Column("week_ending", Date, nullable=False),
    Column("account", Text, nullable=False),
    Column("ledger_amount", Money, nullable=False),
    Column("rebuilt_amount", Money),
    Column("difference", Money),                      # ledger minus rebuilt
    Column("explanation", Text),
)

# Every call-out message read, and what it turned out to be.
callout_message = Table(
    "callout_message", metadata,
    Column("source", Text, nullable=False),           # reception_log or area_manager_chat
    Column("source_ref", Text, nullable=False),       # log row number or chat timestamp
    Column("logged_at", DateTime, nullable=False),
    Column("received_at", DateTime, nullable=False),  # when the company received it (notice)
    Column("received_basis", Text, nullable=False),   # how received_at was established
    Column("kind", Text, nullable=False),             # ABSENCE, LATE_ARRIVAL, CONFIRMATION, OTHER
    Column("employee_name", Text),                    # as written
    Column("reason", Text),
    Column("reason_detail", Text),
    Column("employee_id", Text),
    Column("outcome", Text),
)

# One coded absence per employee and date, from the call-outs. decision WRITE
# goes to payroll (Part B6); HOLD goes to the review queue with hold_reason.
absence = Table(
    "absence", metadata,
    Column("source", Text, nullable=False),           # the earliest report of it
    Column("source_ref", Text, nullable=False),
    Column("employee_id", Text),
    Column("payroll_id", Text),
    Column("employee_match", Text),                   # NAME, FIRST_NAME+BUILDING, ...
    Column("shift_date", Date),
    Column("shift", Text),
    Column("building_name", Text),
    Column("reason", Text),
    Column("reason_detail", Text),
    Column("code", Text),                             # payroll code, null if it cannot be told
    Column("received_at", DateTime, nullable=False),
    Column("received_basis", Text, nullable=False),
    Column("notice_hours", Float),
    Column("duplicates", Text),                       # later reports of the same absence
    Column("decision", Text, nullable=False),         # WRITE or HOLD
    Column("hold_reason", Text),
    Column("confidence", Float, nullable=False),
)

# Every filled coverage posting at a building whose agreement makes coverage
# billable: what it may bill and the invoice line that billed it, if any.
coverage_billing = Table(
    "coverage_billing", metadata,
    Column("posting_id", Text, primary_key=True),
    Column("building_name", Text, nullable=False),
    Column("shift_date", Date, nullable=False),
    Column("shift", Text, nullable=False),
    Column("covering_employee_id", Text),
    Column("fill_type", Text),
    Column("base_rate", Money),
    Column("billable_amount", Money),                 # 8h x rate x OT x (1+burden) x (1+markup)
    Column("billed", Boolean, nullable=False),
    Column("invoice_no", Text),
    Column("invoice_line_no", Integer),
    Column("billed_amount", Money),
    Column("match_method", Text),                     # REFERENCE, DATE_SHIFT, ..._NAME, ..._AMOUNT
)

# One coverage backup note per billable coverage shift (Part B7), written to
# output/backup_notes/<posting_id>.txt in the template the client requires.
backup_note = Table(
    "backup_note", metadata,
    Column("posting_id", Text, primary_key=True),
    Column("client_name", Text),
    Column("building_name", Text, nullable=False),
    Column("shift_date", Date, nullable=False),
    Column("template", Text, nullable=False),         # A (full detail) or B (no names)
    Column("missing", Text),                          # values written "Not recorded", if any
    Column("text", Text, nullable=False),             # the note, exactly as written to the file
)

# KPIs by building: output/kpis_by_building.csv, column for column.
kpi_building = Table(
    "kpi_building", metadata,
    Column("building", Text, primary_key=True),
    Column("contracted_headcount", Integer),
    Column("active_headcount", Integer),
    Column("headcount_variance", Integer),
    Column("scheduled_shifts", Integer),
    Column("callout_shifts", Integer),                # null until call-outs are decided
    Column("callout_rate", Rate),
    Column("fill_rate", Rate),
    Column("overtime_hours", Integer),
    Column("overtime_dollars", Money),
    Column("revenue", Money),
    Column("labor_cost", Money),
    Column("gross_margin", Money),
    Column("gross_margin_pct", Rate),
    Column("unbilled_coverage_count", Integer),
    Column("unbilled_coverage_dollars", Money),
)

# Open receivables at period end, each aged (output/ar_aging.csv sums them).
ar_open_item = Table(
    "ar_open_item", metadata,
    Column("entity_code", Text, nullable=False),
    Column("customer_no", Text),
    Column("doc_type", Text, nullable=False),         # INV or CM
    Column("doc_no", Text, nullable=False),
    Column("doc_date", Date),
    Column("due_date", Date),
    Column("amount", Money, nullable=False),
    Column("applied", Money, nullable=False),         # payments applied (negative)
    Column("open_amount", Money, nullable=False),
    Column("days_past_due", Integer, nullable=False),
    Column("bucket", Text, nullable=False),
    Column("source_ref", Text, nullable=False),
)

# Everything that could not be resolved or was flagged (output/exceptions.csv).
exception = Table(
    "exception", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("source", Text, nullable=False),
    Column("record_ref", Text, nullable=False),
    Column("issue", Text, nullable=False),
    Column("action_taken", Text, nullable=False),
    Column("confidence", Float, nullable=False),
)

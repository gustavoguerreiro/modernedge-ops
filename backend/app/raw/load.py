"""Load every source into the `raw` schema.

    python -m app.raw.load

Order of work:
  1. Read every client file and call every API, holding the rows in memory.
     This is the slow part (finance report jobs), and nothing is written yet.
  2. In ONE transaction: drop the raw schema, recreate its tables from
     raw/schema.py, insert every row.

Because Postgres DDL is transactional, step 2 is all-or-nothing: if any source
fails, the previous raw data is left exactly as it was. Rebuilding from scratch
each run also means a re-run never leaves stale rows behind, and the raw
tables always match their definitions in code.
"""

from __future__ import annotations

import collections
import datetime as dt
import logging
from pathlib import Path

from sqlalchemy import Engine, Table, text

from app.clients.dispatch import DispatchClient
from app.clients.finance import FinanceClient
from app.clients.payroll import PayrollClient
from app.raw import files, reports, schema

logger = logging.getLogger(__name__)

# Rows per raw table, collected before anything is written.
Batches = dict[Table, list[dict]]


# --- Client files -------------------------------------------------------------------

def collect_files(data_dir: Path) -> Batches:
    """Read every client file in DATA_DIR."""
    batches: Batches = collections.defaultdict(list)

    for path in files.find_files(data_dir, "hr", "*roster*.csv"):
        batches[schema.hr_roster] += files.read_hr_roster(path)
    for path in files.find_files(data_dir, "hr/personnel_action_forms", "*.pdf", required=False):
        batches[schema.paf_document].append(files.read_paf_document(path))

    for path in files.find_files(data_dir, "time_attendance", "*punches*.csv"):
        batches[schema.ta_punch] += files.read_ta_punches(path)
    for path in files.find_files(data_dir, "time_attendance", "*site_codes*.csv", required=False):
        batches[schema.ta_site_code] += files.read_ta_site_codes(path)

    for path in files.find_files(data_dir, "labor_budget", "*.xlsx", required=False):
        batches[schema.labor_budget_line] += files.read_labor_budget(path)

    for path in files.find_files(data_dir, "callouts", "*.xlsx"):
        batches[schema.callout_log] += files.read_callout_log(path)
    for path in files.find_files(data_dir, "callouts", "*.txt", required=False):
        batches[schema.chat_message] += files.read_chat_export(path)

    for path in files.find_files(data_dir, "contracts", "*.pdf"):
        batches[schema.contract_page] += files.read_contract_pages(path)

    return batches


def resolve_period(configured: str | None, punches: list[dict]) -> str:
    """The month being reported on, as YYYY-MM.

    REPORT_PERIOD wins when set. Otherwise it is the month with the most
    clock punches: the client hands over one month of operations, and the
    clock is the densest record of which month that is. Nothing about the
    month is hard-coded, so another dataset for another month still works.
    """
    if configured:
        return configured
    months = collections.Counter()
    for punch in punches:
        stamp = punch["punch_time"] or ""
        # v1: "10/01/2026 06:46" (MM/DD/YYYY); v2: "2026-10-19T06:46:00-04:00" (ISO)
        if "/" in stamp:
            month, _, year = stamp.split(" ")[0].split("/")
            months[f"{year}-{int(month):02d}"] += 1
        elif len(stamp) >= 7:
            months[stamp[:7]] += 1
    if not months:
        raise files.SourceFormatError("cannot infer the reporting period: no clock punches")
    return months.most_common(1)[0][0]


# --- APIs ---------------------------------------------------------------------------

def collect_dispatch(client: DispatchClient) -> Batches:
    batches: Batches = collections.defaultdict(list)
    for i, site in enumerate(client.sites(), start=1):
        batches[schema.dispatch_site].append({
            "site_id": site["site_id"], "name": site.get("name"),
            "timezone": site.get("timezone"), "active": site.get("active"),
            "payload": site, "source_file": "dispatch:/v2/sites", "source_row": i})
    for i, worker in enumerate(client.workers(), start=1):
        batches[schema.dispatch_worker].append({
            "worker_id": worker["worker_id"], "display_name": worker.get("display_name"),
            "hr_employee_no": worker.get("hr_employee_no"), "phone_last4": worker.get("phone_last4"),
            "active": worker.get("active"),
            "payload": worker, "source_file": "dispatch:/v2/workers", "source_row": i})
    for i, posting in enumerate(client.postings(), start=1):
        fields = ["site_id", "shift_date", "shift", "start_local", "reason",
                  "absent_employee_text", "status", "created_at", "updated_at"]
        batches[schema.dispatch_posting].append({
            "posting_id": posting["posting_id"], **{f: posting.get(f) for f in fields},
            "payload": posting, "source_file": "dispatch:/v2/postings", "source_row": i})
        # Events are flattened to one row each, keeping their order (seq).
        for seq, event in enumerate(posting.get("events", []), start=1):
            batches[schema.dispatch_posting_event].append({
                "posting_id": posting["posting_id"], "seq": seq,
                "type": event.get("type"), "at": event.get("at"),
                "worker_id": event.get("worker_id"), "fill_type": event.get("fill_type"),
                "by": event.get("by"), "payload": event,
                "source_file": f"dispatch:/v2/postings/{posting['posting_id']}", "source_row": seq})
    return batches


REPORT_PARSERS = {
    "INV_REG": (reports.parse_invoice_register, schema.invoice_line),
    "AR_OPEN": (reports.parse_open_receivables, schema.ar_item),
    "GL_LABOR": (reports.parse_gl_labor, schema.gl_labor_line),
}


def collect_finance(client: FinanceClient, period: str) -> Batches:
    """Reference data, and every report for every legal entity the ERP lists."""
    batches: Batches = collections.defaultdict(list)
    entities = client.entities()
    for i, entity in enumerate(entities, start=1):
        batches[schema.finance_entity].append({
            "entity_code": entity["entity_code"], "name": entity.get("name"),
            "payload": entity, "source_file": "finance:/api/v1/entities", "source_row": i})
    for i, customer in enumerate(client.customers(), start=1):
        batches[schema.finance_customer].append({
            **{f: customer.get(f) for f in
               ["entity_code", "customer_no", "customer_name", "terms", "status"]},
            "payload": customer, "source_file": "finance:/api/v1/customers", "source_row": i})
    for i, site in enumerate(client.sites(), start=1):
        batches[schema.finance_site].append({
            "site_name": site.get("site_name"), "department": site.get("department"),
            "description": site.get("description"),
            "payload": site, "source_file": "finance:/api/v1/sites", "source_row": i})

    for entity in entities:
        code = entity["entity_code"]
        for report_code, (parse, table) in REPORT_PARSERS.items():
            content = client.run_report(report_code, code, period)
            source = f"finance:{report_code}:{code}:{period}"
            batches[schema.finance_report].append({
                "report_code": report_code, "entity_code": code, "period": period,
                "content": content, "source_file": source, "source_row": 1})
            batches[table] += parse(content, code, source)
    return batches


def collect_payroll(client: PayrollClient) -> Batches:
    batches: Batches = collections.defaultdict(list)
    for i, employee in enumerate(client.list_employees(), start=1):
        batches[schema.payroll_employee].append({
            "employee_id": employee["employee_id"], "name": employee.get("name"),
            "status": employee.get("status"),
            "payload": employee, "source_file": "payroll:/v1/employees", "source_row": i})
    for i, code in enumerate(client.codes(), start=1):
        batches[schema.payroll_code].append({
            "code": code["code"], "description": code.get("description"),
            "paid": code.get("paid"), "union_only": code.get("union_only"),
            "payload": code, "source_file": "payroll:/v1/codes", "source_row": i})
    return batches


# --- Writing ------------------------------------------------------------------------

def write_raw(engine: Engine, batches: Batches) -> None:
    """Replace the raw schema with `batches`, all or nothing."""
    with engine.begin() as conn:  # one transaction; rolled back on any error
        conn.execute(text(f"DROP SCHEMA IF EXISTS {schema.SCHEMA} CASCADE"))
        conn.execute(text(f"CREATE SCHEMA {schema.SCHEMA}"))
        schema.metadata.create_all(conn)
        for table, rows in batches.items():
            if rows:
                conn.execute(table.insert(), rows)


def merge(*parts: Batches) -> Batches:
    merged: Batches = collections.defaultdict(list)
    for part in parts:
        for table, rows in part.items():
            merged[table] += rows
    return merged


def main() -> None:
    from app.config import settings
    from app.db import get_engine

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request is noise

    started = dt.datetime.now()
    file_batches = collect_files(settings.data_dir)
    period = resolve_period(settings.report_period, file_batches[schema.ta_punch])
    logger.info("reporting period: %s", period)

    batches = merge(
        file_batches,
        collect_dispatch(DispatchClient.from_settings(settings)),
        collect_finance(FinanceClient.from_settings(settings), period),
        collect_payroll(PayrollClient.from_settings(settings)),
    )
    write_raw(get_engine(), batches)

    for table in schema.metadata.sorted_tables:
        logger.info("raw.%-24s %6d rows", table.name, len(batches.get(table, [])))
    logger.info("raw load finished in %.1fs", (dt.datetime.now() - started).total_seconds())


if __name__ == "__main__":
    main()

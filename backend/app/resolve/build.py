"""Build the `core` schema from `raw`.

    python -m app.resolve.build

Same pattern as the raw load: compute everything in memory from the raw
tables, then drop, recreate and fill `core` in one transaction.

Resolution steps run in order, each adding rows and exceptions:
  1. period          the month reported on
  2. contract terms  clients, buildings as amended, wage rates, burden
  3. forms           scanned personnel forms, read once by Claude (cached)
  4. places          building aliases, departments, customers
  5. employees       one record per person, aliases, assignments over time
  6. attendance      clock punches turned into worked shifts
  7. coverage        dispatch postings: who was out, who covered
  8. call-outs       messages read by Claude, coded by Article 14 (app/callouts)
  9. labor tie-out   the ledger's labor cost rebuilt from the records, paid
                     leave included (so after the call-outs)
 10. metrics         coverage billing, backup notes, KPIs by building, AR aging
                     (app/metrics)
  (further steps are added as the layer grows)
"""

from __future__ import annotations

import calendar
import collections
import datetime as dt
import logging
import re
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, Engine, select, text

from app.raw import schema as raw
from app.resolve import schema as core
from app.callouts.decide import Report, decide
from app.callouts.extract import Message, extract_callouts
from app.llm.client import ExtractionUnavailable
from app.metrics.ar import age_receivables
from app.metrics.backup_notes import backup_notes
from app.metrics.billing import bill_coverage
from app.metrics.kpis import compute_kpis
from app.resolve.attendance import Punch, build_attendance
from app.resolve.coverage import Posting, PostingEvent, resolve_coverage
from app.resolve.employees import BudgetLine, EmployeeSources, HrRecord, SystemPerson, resolve_employees
from app.resolve.exceptions import Flags
from app.resolve.labor import Rates, paid_leave_days, tie_out_labor
from app.resolve.paf import PafDocument, department_evidence, read_pafs
from app.resolve.places import Customer, FinanceSite, PlaceSources, Site, resolve_places
from app.resolve.terms import resolve_terms

logger = logging.getLogger(__name__)


def read_period(conn: Connection) -> dict:
    """The period the raw load fetched finance reports for (see D-008)."""
    periods = {row.period for row in conn.execute(select(raw.finance_report.c.period).distinct())}
    if len(periods) != 1:
        raise RuntimeError(f"expected one reporting period in raw.finance_report, found {sorted(periods)}")
    period = periods.pop()
    year, month = map(int, period.split("-"))
    return {"period": period, "start_date": dt.date(year, month, 1),
            "end_date": dt.date(year, month, calendar.monthrange(year, month)[1])}


def read_documents(conn: Connection) -> dict[str, str]:
    """Full text of each contract document, pages in order."""
    pages = collections.defaultdict(list)
    query = select(raw.contract_page).order_by(raw.contract_page.c.file_name, raw.contract_page.c.page_no)
    for row in conn.execute(query):
        pages[row.file_name].append(row.text)
    return {name: "\n".join(texts) for name, texts in pages.items()}


def _ref(row) -> str:
    """Where a raw row came from: "file.csv:12" or "dispatch:/api/v1/sites:3"."""
    return f"{row.source_file}:{row.source_row}"


def read_place_sources(conn: Connection) -> PlaceSources:
    """Every site, department and customer reference, out of `raw`."""
    sources = PlaceSources()
    for r in conn.execute(select(raw.ta_site_code).order_by(raw.ta_site_code.c.source_row)):
        sources.timeclock_sites.append(Site(r.site_code, r.site_name, r.status == "ACTIVE", _ref(r)))
    for r in conn.execute(select(raw.dispatch_site).order_by(raw.dispatch_site.c.source_row)):
        sources.dispatch_sites.append(Site(r.site_id, r.name, bool(r.active), _ref(r)))
    for r in conn.execute(select(raw.finance_site).order_by(raw.finance_site.c.source_row)):
        sources.finance_sites.append(FinanceSite(r.site_name, r.department, r.description or None, _ref(r)))

    invoice = raw.invoice_line.c
    sources.invoice_sites = sorted(
        {r.site for r in conn.execute(select(invoice.site).distinct()) if r.site})

    budget = collections.OrderedDict()
    for r in conn.execute(select(raw.labor_budget_line).order_by(raw.labor_budget_line.c.source_row)):
        if r.building:
            budget.setdefault(r.building, _ref(r))  # first row naming it
    sources.budget_buildings = list(budget.items())

    roster = raw.hr_roster.c
    sources.hr_departments = [(r.home_location, r.department)
                              for r in conn.execute(select(roster.home_location, roster.department))]
    gl = raw.gl_labor_line.c
    sources.ledger_departments = [(r.entity_code, r.department) for r in
                                  conn.execute(select(gl.entity_code, gl.department).distinct())]
    sources.customers = _read_customers(conn)
    return sources


def _read_customers(conn: Connection) -> list[Customer]:
    """The customer master, plus any customer that is billed but not in it."""
    master = {(r.entity_code, r.customer_no): r for r in conn.execute(select(raw.finance_customer))}
    names, sites, active = {}, collections.defaultdict(set), set()
    invoice, ar = raw.invoice_line.c, raw.ar_item.c
    for r in conn.execute(select(invoice.entity_code, invoice.customer_no,
                                 invoice.customer_name, invoice.site).distinct()):
        key = (r.entity_code, r.customer_no)
        names.setdefault(key, r.customer_name)
        active.add(key)
        if r.site:
            sites[key].add(r.site)
    for r in conn.execute(select(ar.entity_code, ar.customer_no, ar.customer_name).distinct()):
        key = (r.entity_code, r.customer_no)
        names.setdefault(key, r.customer_name)
        active.add(key)

    customers = []
    for key in sorted(set(master) | active):
        listed = master.get(key)
        customers.append(Customer(
            entity_code=key[0], customer_no=key[1],
            customer_name=listed.customer_name if listed else names[key],
            status=listed.status if listed else None, in_master=listed is not None,
            has_activity=key in active, invoiced_sites=frozenset(sites[key]),
            ref=_ref(listed) if listed else "invoice register / open receivables"))
    return customers


def _parse_date(value: str | None) -> dt.date | None:
    """Dates as the roster writes them: 2026-10-26, and also 2026_10_01."""
    match = re.fullmatch(r"\s*(\d{4})\D(\d{1,2})\D(\d{1,2})\s*", value or "")
    return dt.date(*map(int, match.groups())) if match else None


def _parse_int(value: str | None) -> int | None:
    return int(value) if value and value.strip().lstrip("-").isdigit() else None


def _yes(value: str | None) -> bool | None:
    return None if not value else value.strip().upper() in ("Y", "YES", "TRUE", "1")


def read_paf_documents(conn: Connection) -> list[PafDocument]:
    doc = raw.paf_document.c
    return [PafDocument(r.file_name, r.sha256, r.content)
            for r in conn.execute(select(doc.file_name, doc.sha256, doc.content).order_by(doc.file_name))]


def read_employee_sources(conn: Connection) -> tuple[EmployeeSources, list[tuple[str, str, str]]]:
    """The roster, the other systems' people, and the budget lines as
    (building as written, name, ref): their building is resolved later."""
    sources = EmployeeSources()
    for r in conn.execute(select(raw.hr_roster).order_by(raw.hr_roster.c.source_row)):
        sources.hr.append(HrRecord(
            employee_id=r.employee_id.strip(), first_name=r.first_name, last_name=r.last_name,
            middle_initial=r.middle_initial or None, job_class=r.job_class,
            union_member=bool(_yes(r.union_member)), department=r.department, shift=r.shift,
            employment_type=r.employment_type, hire_date=_parse_date(r.hire_date),
            status=r.status, termination_date=_parse_date(r.termination_date),
            primary_language=r.primary_language,
            sick_days_remaining=_parse_int(r.sick_days_remaining),
            sick_days_as_of=_parse_date(r.sick_days_as_of),
            clinic_day_used=_yes(r.clinic_day_used), ref=_ref(r)))

    for r in conn.execute(select(raw.payroll_employee).order_by(raw.payroll_employee.c.source_row)):
        key = str(r.employee_id)
        sources.people.append(SystemPerson("payroll", key, r.name, key, r.status, _ref(r)))
    for r in conn.execute(select(raw.dispatch_worker).order_by(raw.dispatch_worker.c.source_row)):
        sources.people.append(SystemPerson("dispatch", r.worker_id, r.display_name, r.hr_employee_no,
                                           "ACTIVE" if r.active else "INACTIVE", _ref(r)))

    # A badge is one person: keep the name it is most often punched under.
    names = collections.defaultdict(collections.Counter)
    first_ref = {}
    punch = raw.ta_punch.c
    query = (select(punch.badge, punch.employee_name, punch.source_file, punch.source_row)
             .order_by(punch.source_file, punch.source_row))
    for r in conn.execute(query):
        names[r.badge][r.employee_name] += 1
        first_ref.setdefault(r.badge, _ref(r))
    for badge, counter in names.items():
        sources.people.append(SystemPerson("timeclock", badge, counter.most_common(1)[0][0],
                                           badge, None, first_ref[badge]))

    budget = [(r.building, r.employee, _ref(r))
              for r in conn.execute(select(raw.labor_budget_line).order_by(raw.labor_budget_line.c.source_row))
              if r.employee]
    return sources, budget


def read_punches(conn: Connection) -> list[Punch]:
    p = raw.ta_punch.c
    query = select(p.badge, p.site, p.event, p.punch_time, p.source_file, p.source_row)         .order_by(p.source_file, p.source_row)
    return [Punch(r.badge, r.site, r.event, r.punch_time, _ref(r)) for r in conn.execute(query)]


def read_postings(conn: Connection) -> list[Posting]:
    """Postings with their event history in order."""
    ev = raw.dispatch_posting_event.c
    events = collections.defaultdict(list)
    for r in conn.execute(select(raw.dispatch_posting_event).order_by(ev.posting_id, ev.seq)):
        events[r.posting_id].append(PostingEvent(r.type, r.worker_id, r.fill_type))
    p = raw.dispatch_posting.c
    return [Posting(r.posting_id, r.site_id, r.shift_date, r.shift, r.reason, r.status,
                    r.absent_employee_text, tuple(events[r.posting_id]), _ref(r))
            for r in conn.execute(select(raw.dispatch_posting).order_by(p.shift_date, p.posting_id))]


def read_ledger(conn: Connection) -> list[dict]:
    gl = raw.gl_labor_line.c
    return [dict(r._mapping) for r in conn.execute(
        select(gl.entity_code, gl.department, gl.account, gl.account_name, gl.week_ending, gl.amount,
               gl.source_file, gl.source_row))]


def read_invoice_lines(conn: Connection) -> list[dict]:
    return [dict(r._mapping) for r in conn.execute(select(raw.invoice_line))]


def read_ar_items(conn: Connection) -> list[dict]:
    return [dict(r._mapping) for r in conn.execute(select(raw.ar_item))]


def read_callout_messages(conn: Connection) -> list[tuple[Message, dict]]:
    """Every reception log row and every chat message written by a person,
    as (message for the model, the facts code needs about it)."""
    found = []
    for r in conn.execute(select(raw.callout_log).order_by(raw.callout_log.c.source_row)):
        logged = dt.datetime.strptime(f"{r.date} {r.time}", "%m/%d/%Y %I:%M %p")
        voicemail = None
        if r.vm_received:  # "10/02 00:21": the log's year, or the year before for a December call
            stamp = dt.datetime.strptime(f"{logged.year}/{r.vm_received}", "%Y/%m/%d %H:%M")
            voicemail = stamp.replace(year=stamp.year - 1) if stamp > logged + dt.timedelta(days=1) else stamp
        channel = "VOICEMAIL" if (r.channel or "").strip().upper().startswith("VOICE") else "PHONE"
        text = f"Caller: {r.caller}\nChannel: {r.channel}\nMessage: {r.message}"
        found.append((Message("reception_log", str(r.source_row), text),
                      {"logged_at": logged, "channel": channel, "voicemail_at": voicemail, "caller": r.caller}))
    for r in conn.execute(select(raw.chat_message).order_by(raw.chat_message.c.source_row)):
        if not r.sender:
            continue  # system lines ("created group", "encrypted")
        sent = dt.datetime.strptime(r.sent_at.strip(), "%m/%d/%y, %I:%M:%S %p")
        found.append((Message("area_manager_chat", r.sent_at, f"Sender: {r.sender}\nMessage: {r.text}"),
                      {"logged_at": sent, "channel": "CHAT", "voicemail_at": None, "caller": None}))
    return found


def read_timezone(conn: Connection) -> ZoneInfo:
    """The buildings' time zone, as dispatch records it for its sites."""
    zones = collections.Counter(r.timezone for r in conn.execute(select(raw.dispatch_site.c.timezone))
                                if r.timezone)
    if not zones:
        raise RuntimeError("dispatch lists no site time zone; clock times cannot be placed")
    return ZoneInfo(zones.most_common(1)[0][0])


def _callout_shifts(absences: list[dict], period: dict) -> dict[str, int]:
    """Call-out shifts by building (KPI definitions): every absence reported
    through the log or the chat, already one per employee per date, at the
    building the employee was assigned to that day. Held absences count too:
    the shift was lost even while its payroll code waits for a person."""
    counts = collections.Counter()
    for a in absences:
        if a["employee_id"] and a["building_name"] and a["shift_date"]                 and period["start_date"] <= a["shift_date"] <= period["end_date"]:
            counts[a["building_name"]] += 1
    return dict(counts)


def build(engine: Engine, extractor=None) -> tuple[dict, Flags]:
    """`extractor` reads the scanned forms (a CachedExtractor); None skips them."""
    with engine.connect() as conn:
        period = read_period(conn)
        documents = read_documents(conn)
        entities = [(r.entity_code, r.name) for r in conn.execute(select(raw.finance_entity))]
        place_sources = read_place_sources(conn)
        paf_documents = read_paf_documents(conn)
        employee_sources, budget = read_employee_sources(conn)
        punches = read_punches(conn)
        postings = read_postings(conn)
        ledger = read_ledger(conn)
        invoice_lines = read_invoice_lines(conn)
        ar_items = read_ar_items(conn)
        callout_messages = read_callout_messages(conn)
        tz = read_timezone(conn)
        # Which payroll codes are paid, as payroll itself lists them.
        paid_codes = {r.code for r in conn.execute(select(raw.payroll_code)) if r.paid}

    rows, flags = resolve_terms(documents, entities, period["end_date"])

    forms, form_flags = read_pafs(paf_documents, extractor)
    flags.extend(form_flags)

    # The forms also say which building each department is (see places.py).
    place_sources.document_departments = department_evidence(forms)
    place_rows, place_flags = resolve_places(rows[core.building], rows[core.client], place_sources)
    rows.update(place_rows)
    flags.extend(place_flags)

    budget_building = {a["alias"]: a["building_name"]
                       for a in rows[core.building_alias] if a["source"] == "labor_budget"}
    employee_sources.budget = [BudgetLine(budget_building.get(b), b, name, ref) for b, name, ref in budget]
    employee_sources.forms = forms
    employee_rows, employee_flags = resolve_employees(employee_sources, rows[core.department],
                                                      period["end_date"])
    rows.update(employee_rows)
    flags.extend(employee_flags)

    badge_employee = {a["alias"]: a["employee_id"]
                      for a in rows[core.employee_alias] if a["source"] == "timeclock"}
    site_building = {a["alias"]: a["building_name"]
                     for a in rows[core.building_alias] if a["source"] == "timeclock"}
    employees = {e["employee_id"]: e for e in rows[core.employee]}
    attendance_rows, attendance_flags = build_attendance(punches, badge_employee, site_building,
                                                         employees, tz, period)
    rows.update(attendance_rows)
    flags.extend(attendance_flags)

    worker_employee = {a["alias"]: a["employee_id"]
                       for a in rows[core.employee_alias] if a["source"] == "dispatch"}
    dispatch_building = {a["alias"]: a["building_name"]
                         for a in rows[core.building_alias] if a["source"] == "dispatch"}
    coverage_rows, coverage_flags = resolve_coverage(
        postings, worker_employee, dispatch_building, employees,
        rows[core.employee_assignment], rows[core.attendance])
    rows.update(coverage_rows)
    flags.extend(coverage_flags)

    # Call-outs (app/callouts): read by Claude, then coded by rule.
    readings, reading_flags = extract_callouts([m for m, _ in callout_messages], extractor)
    flags.extend(reading_flags)
    reports = [Report(m.source, m.source_ref, facts["logged_at"], facts["channel"], facts["voicemail_at"],
                      readings[m.source_ref], facts["caller"])
               for m, facts in callout_messages if m.source_ref in readings]
    callout_rows, callout_flags = decide(reports, employees, rows[core.employee_assignment],
                                         rows[core.attendance], [b["building_name"] for b in rows[core.building]],
                                         period)
    rows.update(callout_rows)
    flags.extend(callout_flags)

    # Labor tie-out, with paid leave from the coded call-outs and vacations.
    rates = Rates(rows[core.wage_rate], rows[core.labor_burden])
    leave_days = paid_leave_days(rows[core.absence], rows[core.coverage], paid_codes)
    tieout_rows, tieout_flags = tie_out_labor(
        rows[core.attendance], rows[core.coverage], employees, rows[core.employee_assignment],
        rows[core.department], rates, ledger, period, leave_days)
    rows.update(tieout_rows)
    flags.extend(tieout_flags)

    # Metrics (app/metrics): billing of coverage, its backup notes, KPIs, AR aging.
    line_building = {a["alias"]: a["building_name"]
                     for a in rows[core.building_alias] if a["source"] == "finance"}
    billing_rows, billing_flags = bill_coverage(rows[core.coverage], rows[core.building], employees, rates,
                                                invoice_lines, line_building)
    rows.update(billing_rows)
    flags.extend(billing_flags)
    note_rows, note_flags = backup_notes(rows[core.coverage_billing], rows[core.coverage], rows[core.building],
                                         rows[core.client], employees, rows[core.attendance])
    rows.update(note_rows)
    flags.extend(note_flags)
    kpi_rows, kpi_flags = compute_kpis(
        buildings=rows[core.building], employees=employees, assignments=rows[core.employee_assignment],
        coverage=rows[core.coverage], billing=rows[core.coverage_billing], rates=rates,
        invoice_lines=invoice_lines, line_building=line_building, ledger=ledger,
        departments=rows[core.department], period=period,
        callout_shifts=_callout_shifts(rows[core.absence], period))
    rows.update(kpi_rows)
    flags.extend(kpi_flags)
    ar_rows, ar_flags = age_receivables(ar_items, period["end_date"])
    rows.update(ar_rows)
    flags.extend(ar_flags)

    rows[core.period] = [period]
    rows[core.exception] = [flag.row() for flag in flags]
    return rows, flags


def write_core(engine: Engine, rows: dict) -> None:
    """Replace the core schema with `rows`, all or nothing."""
    with engine.begin() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {core.SCHEMA} CASCADE"))
        conn.execute(text(f"CREATE SCHEMA {core.SCHEMA}"))
        core.metadata.create_all(conn)
        for table, table_rows in rows.items():
            if table_rows:
                conn.execute(table.insert(), table_rows)


def _extractor(engine: Engine):
    """Claude behind the answer cache, or None when no API key is set."""
    from app.llm.cache import CachedExtractor, PostgresStore
    from app.llm.client import ClaudeExtractor

    try:
        return CachedExtractor(ClaudeExtractor.from_settings(), PostgresStore(engine))
    except ExtractionUnavailable as exc:
        logger.warning("scanned forms will not be read: %s", exc)
        return None


def main() -> None:
    from app.db import get_engine

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    engine = get_engine()
    extractor = _extractor(engine)
    rows, flags = build(engine, extractor)
    write_core(engine, rows)
    for table in core.metadata.sorted_tables:
        logger.info("core.%-22s %5d rows", table.name, len(rows.get(table, [])))
    if extractor is not None:
        logger.info("model calls made: %d (the rest came from the answer cache)", extractor.calls)
    for flag in flags:
        logger.warning("exception: [%s] %s: %s -> %s (confidence %.2f)",
                       flag.source, flag.record_ref, flag.issue, flag.action_taken, flag.confidence)


if __name__ == "__main__":
    main()

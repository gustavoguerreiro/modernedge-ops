"""Build the `core` schema from `raw`.

    python -m app.resolve.build

Same pattern as the raw load: compute everything in memory from the raw
tables, then drop, recreate and fill `core` in one transaction.

Resolution steps run in order, each adding rows and exceptions:
  1. period          the month reported on
  2. contract terms  clients, buildings as amended, wage rates, burden
  3. places          building aliases, departments, customers
  (further steps are added as the layer grows)
"""

from __future__ import annotations

import calendar
import collections
import datetime as dt
import logging

from sqlalchemy import Connection, Engine, select, text

from app.raw import schema as raw
from app.resolve import schema as core
from app.resolve.exceptions import Flags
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


def build(engine: Engine) -> tuple[dict, Flags]:
    with engine.connect() as conn:
        period = read_period(conn)
        documents = read_documents(conn)
        entities = [(r.entity_code, r.name) for r in conn.execute(select(raw.finance_entity))]
        place_sources = read_place_sources(conn)

    rows, flags = resolve_terms(documents, entities, period["end_date"])
    place_rows, place_flags = resolve_places(rows[core.building], rows[core.client], place_sources)
    rows.update(place_rows)
    flags.extend(place_flags)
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


def main() -> None:
    from app.db import get_engine

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    engine = get_engine()
    rows, flags = build(engine)
    write_core(engine, rows)
    for table in core.metadata.sorted_tables:
        logger.info("core.%-22s %5d rows", table.name, len(rows.get(table, [])))
    for flag in flags:
        logger.warning("exception: [%s] %s: %s -> %s (confidence %.2f)",
                       flag.source, flag.record_ref, flag.issue, flag.action_taken, flag.confidence)


if __name__ == "__main__":
    main()

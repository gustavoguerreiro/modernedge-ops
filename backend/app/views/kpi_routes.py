"""HTTP routes for the KPI panel.

    GET /api/kpis                               KPIs by building, AR aging totals
    GET /api/kpis/{building}/sources?metric=    the records behind one figure
    GET /api/ar?bucket=                         open receivables, each aged

Every figure on the panel can be opened to the records it was computed from,
each with its source file and row (brief, item 9).
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from app.db import get_engine
from app.metrics.ar import BUCKETS, aging_totals
from app.metrics.kpis import COLUMNS
from app.raw import schema as raw
from app.resolve import schema as core

router = APIRouter(prefix="/api")

# Which records each figure is built from.
METRICS = ("headcount", "scheduled_shifts", "fill_rate", "overtime", "revenue", "labor_cost", "unbilled_coverage")


def _rows(conn, query) -> list[dict]:
    return [dict(r._mapping) for r in conn.execute(query)]


@router.get("/kpis")
def kpis() -> dict:
    with get_engine().connect() as conn:
        period = conn.execute(select(core.period)).first()
        if period is None:
            raise HTTPException(503, "The core schema has not been built yet")
        rows = _rows(conn, select(core.kpi_building).order_by(core.kpi_building.c.building))
        items = _rows(conn, select(core.ar_open_item))
    return {"period": period.period, "as_of": period.end_date, "columns": COLUMNS, "buildings": rows,
            "ar_aging": aging_totals(items)}


@router.get("/kpis/{building}/sources")
def sources(building: str, metric: str) -> dict:
    """The records behind one building's figure, with where each came from."""
    if metric not in METRICS:
        raise HTTPException(422, f"metric must be one of {', '.join(METRICS)}")
    with get_engine().connect() as conn:
        if conn.execute(select(core.building).where(core.building.c.building_name == building)).first() is None:
            raise HTTPException(404, f"No building named {building!r}")
        return {"building": building, "metric": metric, "records": _sources(conn, building, metric)}


def _sources(conn, building: str, metric: str) -> list[dict]:
    if metric in ("headcount", "scheduled_shifts"):
        e = core.employee.c
        return _rows(conn, select(e.employee_id, e.full_name, e.job_class, e.employment_type, e.hire_date,
                                  e.termination_date, e.status, e.source_ref)
                     .where(e.building_name == building).order_by(e.full_name))
    if metric in ("fill_rate", "overtime"):
        c = core.coverage.c
        query = select(c.posting_id, c.shift_date, c.shift, c.reason, c.status, c.absent_employee_text,
                       c.covering_employee_id, c.fill_type, c.source_ref).where(c.building_name == building)
        if metric == "overtime":
            query = query.where(c.status == "FILLED", c.fill_type == "OT")
        return _rows(conn, query.order_by(c.shift_date, c.posting_id))
    if metric == "revenue":
        aliases = [a.alias for a in conn.execute(select(core.building_alias.c.alias).where(
            core.building_alias.c.source == "finance", core.building_alias.c.building_name == building))]
        i = raw.invoice_line.c
        return _rows(conn, select(i.entity_code, i.invoice_no, i.invoice_date, i.line_no, i.line_type,
                                  i.service_date, i.description, i.amount, i.source_file, i.source_row)
                     .where(i.site.in_(aliases)).order_by(i.invoice_no, i.line_no))
    if metric == "labor_cost":
        departments = [d.department_code for d in conn.execute(select(core.department.c.department_code)
                                                                .where(core.department.c.building_name == building))]
        g = raw.gl_labor_line.c
        return _rows(conn, select(g.entity_code, g.department, g.account, g.account_name, g.week_ending,
                                  g.amount, g.source_file, g.source_row)
                     .where(g.department.in_(departments)).order_by(g.week_ending, g.account))
    b = core.coverage_billing.c  # unbilled_coverage
    return _rows(conn, select(core.coverage_billing).where(b.building_name == building, b.billed.is_(False))
                 .order_by(b.shift_date, b.posting_id))


@router.get("/ar")
def ar(bucket: str | None = None) -> list[dict]:
    if bucket is not None and bucket not in BUCKETS:
        raise HTTPException(422, f"bucket must be one of {', '.join(BUCKETS)}")
    a = core.ar_open_item.c
    query = select(core.ar_open_item).order_by(a.days_past_due.desc(), a.doc_no)
    if bucket:
        query = query.where(a.bucket == bucket)
    with get_engine().connect() as conn:
        return _rows(conn, query)

"""The only way the chatbot reads data: a structured query over a fixed list
of tables (brief, A4: "answers ... from the data only").

The model never writes SQL. It asks for a table, columns, filters, and
optionally a grouping with counts or sums; this module checks every name
against the table definitions and builds the query with SQLAlchemy, so values
are always bound parameters. Queries run in a read-only transaction with a
time limit, and return at most MAX_ROWS rows.

Every row comes back with its key (the columns that identify the record) so
the chatbot can cite it, and with its `source_ref` / `source_file` columns, so
the citation reaches the client file or system record it came from.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import Boolean, Date, DateTime, Float, Integer, Numeric, Select, Table, Text, func, select, text

from app.payroll import store as payroll
from app.raw import schema as raw
from app.resolve import schema as core

MAX_ROWS = 200

# Columns that say where a record came from (client file and row, or the
# system record). Always returned with a record, so a citation reaches them.
SOURCE_COLUMNS = ("source_ref", "source_file", "source_row", "covering_attendance")

# What each table holds, for the model. Column names come from the table
# definitions themselves (catalog()), so they can never drift from the schema.
TABLE_NOTES: dict[str, str] = {
    "core.period": "The month reported on (one row).",
    "core.client": "One row per client agreement, with its backup note template.",
    "core.building": "One row per building: client, contracted day/night posts and headcount, pricing basis, "
                     "monthly fee or cost-plus markup, whether coverage is billable.",
    "core.building_post_change": "Changes to a building's posts from contract amendments.",
    "core.wage_rate": "Hourly rates by job class and rate group (UNION, NON_UNION), with effective dates.",
    "core.labor_burden": "Payroll taxes and benefits as a fraction of wages, by rate group.",
    "core.building_alias": "How each system (timeclock, dispatch, finance, labor_budget) names each building.",
    "core.department": "Cost centres (department_code) and the building each one is.",
    "core.customer": "Finance customer records and the client each belongs to.",
    "core.employee": "One row per employee (HR id E10044; payroll_id 10044): name, job class, union, "
                     "department, building and shift at period end, status, hire/termination dates, "
                     "sick days remaining.",
    "core.employee_alias": "How each system (payroll, dispatch, timeclock, labor_budget) refers to an employee.",
    "core.employee_assignment": "Where each employee was assigned over time (department, building, shift, "
                                "start_date, end_date null = still there).",
    "core.personnel_action": "Every scanned personnel form read, and whether it was applied.",
    "core.attendance": "Shifts worked, from clock punches: one row per employee, date and shift, with "
                       "first clock-in and last clock-out. A night shift is dated the day it starts.",
    "core.coverage": "Dispatch postings: an open shift (reason CALLOUT or VACATION), who was absent, who "
                     "covered (covering_employee_id), fill_type STANDARD or OT, status FILLED/EXPIRED/CANCELLED.",
    "core.labor_tieout": "Ledger labor cost next to the cost rebuilt from the records, by department, week "
                         "and account, with the explanation of any difference.",
    "core.callout_message": "Every call-out message read (reception log row or chat timestamp) and what it was.",
    "core.absence": "One coded absence per employee and date from the call-outs: reason, notice_hours, payroll "
                    "code, decision WRITE (to payroll) or HOLD (review queue) with hold_reason.",
    "core.coverage_billing": "Filled postings at buildings where coverage is billable: billable amount, and "
                             "the invoice line that billed it (billed false = unbilled coverage).",
    "core.backup_note": "The coverage backup note written for each billable coverage shift.",
    "core.kpi_building": "The KPIs by building for the period, exactly as in kpis_by_building.csv.",
    "core.ar_open_item": "Open receivables by document, with days past due and aging bucket.",
    "core.exception": "Every record the system could not resolve or chose to flag, with confidence.",
    "payroll.submission": "Each decided absence and what payroll holds for it: decision written or "
                          "held_for_review, submission_id, final_status.",
    "raw.callout_log": "The reception call-out log as written (date, time, caller, message).",
    "raw.chat_message": "The area managers' chat as written (sent_at, sender, text).",
}

_ALL = {t.fullname: t for t in list(core.metadata.sorted_tables) + [payroll.submission, raw.callout_log,
                                                                      raw.chat_message]}
TABLES: dict[str, Table] = {name: _ALL[name] for name in TABLE_NOTES}

# The columns that identify a record in a table without a primary key.
TABLE_KEYS: dict[str, tuple[str, ...]] = {
    "core.period": ("period",),
    "core.building_post_change": ("building_name", "shift", "effective_date"),
    "core.wage_rate": ("classification", "rate_group", "effective_date"),
    "core.employee_assignment": ("employee_id", "start_date", "source"),
    "core.attendance": ("employee_id", "shift_date", "shift"),
    "core.labor_tieout": ("department_code", "week_ending", "account"),
    "core.callout_message": ("source", "source_ref"),
    "core.absence": ("source", "source_ref"),
    "core.ar_open_item": ("entity_code", "doc_no"),
    "payroll.submission": ("source", "source_ref"),
    "raw.callout_log": ("source_file", "source_row"),
    "raw.chat_message": ("source_file", "source_row"),
}


class QueryError(ValueError):
    """The query names something that does not exist, or a value of the wrong
    type. The message goes back to the model so it can correct the query."""


class Filter(BaseModel):
    column: str
    op: Literal["eq", "ne", "lt", "lte", "gt", "gte", "contains", "in", "is_null", "not_null"]
    value: Any = None   # a list for "in"; unused for is_null / not_null


class Metric(BaseModel):
    fn: Literal["count", "sum", "avg", "min", "max"]
    column: str | None = None   # count with no column counts rows


class Order(BaseModel):
    column: str                 # a column, or a metric as "sum_amount" / "count"
    descending: bool = False


class Query(BaseModel):
    table: str
    columns: list[str] = Field(default_factory=list)   # empty: every column
    filters: list[Filter] = Field(default_factory=list)
    group_by: list[str] = Field(default_factory=list)
    metrics: list[Metric] = Field(default_factory=list)
    order_by: list[Order] = Field(default_factory=list)
    limit: int = Field(default=50, ge=1, le=MAX_ROWS)

    @property
    def aggregate(self) -> bool:
        return bool(self.metrics or self.group_by)


def catalog() -> str:
    """Every table the chatbot may read, its columns and types, and what it
    holds. Built from the table definitions."""
    lines = []
    for name, table in TABLES.items():
        columns = ", ".join(f"{c.name} {_type_name(c.type)}" for c in table.columns)
        lines.append(f"{name}: {TABLE_NOTES[name]}\n  columns: {columns}")
    return "\n".join(lines)


def key_columns(name: str) -> tuple[str, ...]:
    table = TABLES[name]
    return tuple(c.name for c in table.primary_key) or TABLE_KEYS.get(name) or (table.columns[0].name,)


def build(q: Query) -> Select:
    """The SQLAlchemy query for `q`. Raises QueryError naming what is wrong."""
    table = TABLES.get(q.table)
    if table is None:
        raise QueryError(f"Unknown table {q.table!r}. Tables: {', '.join(TABLES)}")
    col = lambda name: _column(table, q.table, name)   # noqa: E731

    if q.aggregate:
        selected = [col(c) for c in q.group_by]
        for m in q.metrics:
            if m.fn == "count" and m.column is None:
                selected.append(func.count().label("count"))
            elif m.column is None:
                raise QueryError(f"{m.fn} needs a column")
            else:
                selected.append(getattr(func, m.fn)(col(m.column)).label(f"{m.fn}_{m.column}"))
        query = select(*selected).select_from(table)
        if q.group_by:
            query = query.group_by(*[col(c) for c in q.group_by])
        labels = {c.name: c for c in selected}
    else:
        # The key and source columns are always returned, so every row can be
        # cited and traced to where it came from.
        sources = [c for c in SOURCE_COLUMNS if c in table.columns]
        names = list(dict.fromkeys(list(key_columns(q.table)) + (q.columns or [c.name for c in table.columns])
                                   + sources))
        selected = [col(c) for c in names]
        query = select(*selected)
        labels = {c.name: c for c in selected}

    for f in q.filters:
        query = query.where(_condition(col(f.column), f))
    for o in q.order_by:
        target = labels.get(o.column)
        if target is None:
            target = col(o.column)
        query = query.order_by(target.desc().nulls_last() if o.descending else target.asc().nulls_last())
    return query.limit(q.limit + 1)   # one more than asked, to tell the answer was cut


def run(engine, q: Query) -> dict:
    """Run `q` read-only. Returns {"rows": [...], "truncated": bool,
    "keys": [...]}: `keys` names the identifying columns of each row (empty
    for a grouped query, whose rows are totals, not records)."""
    query = build(q)
    with engine.connect() as conn, conn.begin():
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '5s'"))
        rows = [{k: plain(v) for k, v in r._mapping.items()} for r in conn.execute(query)]
    return {"rows": rows[:q.limit], "truncated": len(rows) > q.limit,
            "keys": [] if q.aggregate else list(key_columns(q.table))}


def plain(value):
    """JSON-ready: dates as ISO text, money as text with its exact digits."""
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


def _column(table: Table, name: str, column: str):
    if column not in table.columns:
        raise QueryError(f"{name} has no column {column!r}. Columns: {', '.join(c.name for c in table.columns)}")
    return table.columns[column]


def _condition(column, f: Filter):
    if f.op == "is_null":
        return column.is_(None)
    if f.op == "not_null":
        return column.is_not(None)
    if f.op == "contains":
        # Case-insensitive, on the text of any column; % and _ are literal.
        return column.cast(Text).icontains(str(f.value), autoescape=True)
    if f.op == "in":
        if not isinstance(f.value, list) or not f.value:
            raise QueryError(f"'in' on {column.name} needs a non-empty list")
        return column.in_([_coerce(column, v) for v in f.value])
    value = _coerce(column, f.value)
    return {"eq": column.__eq__, "ne": column.__ne__, "lt": column.__lt__, "lte": column.__le__,
            "gt": column.__gt__, "gte": column.__ge__}[f.op](value)


def _coerce(column, value):
    """The value as the column's type, so "2026-10-19" compares with a date."""
    if value is None:
        raise QueryError(f"{column.name}: use is_null / not_null to compare with null")
    kind = column.type
    try:
        if isinstance(kind, DateTime):
            return dt.datetime.fromisoformat(str(value))
        if isinstance(kind, Date):
            return dt.date.fromisoformat(str(value))
        if isinstance(kind, Boolean):
            if isinstance(value, bool):
                return value
            return {"true": True, "false": False}[str(value).lower()]
        if isinstance(kind, Integer):
            return int(value)
        if isinstance(kind, Float):
            return float(value)
        if isinstance(kind, Numeric):
            return Decimal(str(value))
    except (ValueError, KeyError, InvalidOperation) as exc:
        raise QueryError(f"{column.name} is {_type_name(kind)}; {value!r} is not a valid value") from exc
    return str(value)


def _type_name(kind) -> str:
    for cls, name in ((DateTime, "timestamp"), (Date, "date"), (Boolean, "boolean"), (Integer, "integer"),
                      (Float, "number"), (Numeric, "decimal")):
        if isinstance(kind, cls):
            return name
    try:
        return "text" if kind.python_type is str else "json"
    except NotImplementedError:   # e.g. JSONB has no single Python type
        return "json"

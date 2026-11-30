"""Build the `core` schema from `raw`.

    python -m app.resolve.build

Same pattern as the raw load: compute everything in memory from the raw
tables, then drop, recreate and fill `core` in one transaction.

Resolution steps run in order, each adding rows and exceptions:
  1. period          the month reported on
  2. contract terms  clients, buildings as amended, wage rates, burden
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


def build(engine: Engine) -> tuple[dict, Flags]:
    with engine.connect() as conn:
        period = read_period(conn)
        documents = read_documents(conn)
        entities = [(r.entity_code, r.name) for r in conn.execute(select(raw.finance_entity))]

    rows, flags = resolve_terms(documents, entities, period["end_date"])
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

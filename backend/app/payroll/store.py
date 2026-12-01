"""The payroll step of the pipeline, and what it keeps.

    python -m app.payroll.store

Reads the decided absences (core.absence), runs the writer against the
payroll API and keeps, in the `payroll` schema:

  audit_log    every request to payroll and its result, appended, never
               deleted: what was sent, when, by which run, and what payroll
               answered (D-007 kept this out of the raw and core rebuilds)
  submission   the outcome of each absence in the latest run, the rows of
               output/payroll_submissions.csv; replaced every run
  review       what a reviewer decided about a held absence: write it with
               a code, or dismiss it. Kept across runs, so every later run
               applies it too (the review queue, app/views/review_routes.py)

Payroll itself, not this schema, is the record of what was written: the
writer reads it before writing (see writer.py), so a reset payroll or a lost
database cannot lead to a duplicate.

Only one writer may run at a time: a Postgres advisory lock stops a second
run (another `docker compose up`, a manual run) from writing alongside.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import uuid

from sqlalchemy import (BigInteger, Boolean, Column, Date, DateTime, Engine, Float, Integer, MetaData, Table,
                        Text, select, text)
from sqlalchemy.dialects.postgresql import JSONB

from app.payroll.writer import Outcome, PayrollWriter
from app.resolve import schema as core

logger = logging.getLogger(__name__)

SCHEMA = "payroll"
metadata = MetaData(schema=SCHEMA)
LOCK_ID = 640_014  # any constant shared by every writer; identifies "the payroll writer"

audit_log = Table(
    "audit_log", metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("run_id", Text, nullable=False),
    Column("at", DateTime(timezone=True), nullable=False),
    Column("dry_run", Boolean, nullable=False),
    Column("action", Text, nullable=False),     # POST, POST_ACCEPTED, POST_UNCERTAIN, VOID, ...
    Column("source", Text),                     # the absence it is about, if any
    Column("source_ref", Text),
    Column("employee_id", Integer),             # payroll employee ID
    Column("date", Date),
    Column("code", Text),
    Column("submission_id", Text),
    Column("detail", Text),
    Column("request", JSONB),                   # the body sent
    Column("response", JSONB),                  # payroll's answer
)

submission = Table(
    "submission", metadata,
    Column("run_id", Text, nullable=False),
    Column("dry_run", Boolean, nullable=False),
    Column("source", Text, nullable=False),
    Column("source_ref", Text, nullable=False),
    Column("employee_id", Integer),
    Column("date", Date),
    Column("code", Text),
    Column("decision", Text, nullable=False),   # written or held_for_review
    Column("submission_id", Text),
    Column("final_status", Text),
    Column("reason", Text),
    Column("issues", JSONB, nullable=False),    # [{issue, action_taken, confidence}], for exceptions.csv
)


# A reviewer's decision about one held absence, keyed like the absence.
review = Table(
    "review", metadata,
    Column("source", Text, primary_key=True),
    Column("source_ref", Text, primary_key=True),
    Column("action", Text, nullable=False),     # WRITE or DISMISS
    Column("code", Text),                       # the code to write, for WRITE
    Column("note", Text, nullable=False),       # the reviewer's reason, kept with the decision
    Column("reviewed_at", DateTime(timezone=True), nullable=False),
)


def ensure_schema(engine: Engine) -> None:
    """Create the schema and tables if missing. Never drops anything."""
    with engine.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
        metadata.create_all(conn)


def _json(value):
    """A response body as JSON: parsed when it is JSON text, else wrapped."""
    if value is None or isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return {"text": str(value)}


class Auditor:
    """The writer's audit callable. Each row is committed on its own, at once,
    so the trail survives a crash in the middle of a run."""

    def __init__(self, engine: Engine, run_id: str, dry_run: bool):
        self.engine, self.run_id, self.dry_run = engine, run_id, dry_run

    def __call__(self, action: str, outcome: Outcome | None = None, *, submission_id: str | None = None,
                 detail: str | None = None, request=None, response=None) -> None:
        row = {"run_id": self.run_id, "at": dt.datetime.now(dt.timezone.utc), "dry_run": self.dry_run,
               "action": action, "submission_id": submission_id, "detail": detail,
               "request": _json(request), "response": _json(response),
               "source": None, "source_ref": None, "employee_id": None, "date": None, "code": None}
        if outcome is not None:
            row.update(source=outcome.source, source_ref=outcome.source_ref, employee_id=outcome.employee_id,
                       date=outcome.date, code=outcome.code)
        with self.engine.begin() as conn:
            conn.execute(audit_log.insert(), row)


@contextlib.contextmanager
def writer_lock(engine: Engine):
    """Hold the payroll writer's lock for the duration, or fail at once."""
    with engine.connect() as conn:
        if not conn.execute(select(text(f"pg_try_advisory_lock({LOCK_ID})"))).scalar():
            raise RuntimeError("another payroll writer is running; try again when it has finished")
        try:
            yield
        finally:
            conn.execute(select(text(f"pg_advisory_unlock({LOCK_ID})")))


def read_absences(engine: Engine) -> list[dict]:
    """The decided absences, in date order (the order they are written in)."""
    a = core.absence.c
    with engine.connect() as conn:
        rows = conn.execute(select(core.absence).order_by(a.shift_date.asc().nulls_last(),
                                                          a.employee_id.asc().nulls_last(),
                                                          a.source, a.source_ref))
        return [dict(r._mapping) for r in rows]


def read_reviews(engine: Engine) -> dict[tuple[str, str], dict]:
    with engine.connect() as conn:
        return {(r.source, r.source_ref): dict(r._mapping) for r in conn.execute(select(review))}


def save_review(engine: Engine, source: str, source_ref: str, action: str, code: str | None, note: str) -> None:
    """Record (or change) the reviewer's decision about one absence."""
    with engine.begin() as conn:
        conn.execute(review.delete().where(review.c.source == source, review.c.source_ref == source_ref))
        conn.execute(review.insert(), {"source": source, "source_ref": source_ref, "action": action,
                                       "code": code, "note": note,
                                       "reviewed_at": dt.datetime.now(dt.timezone.utc)})


def apply_reviews(absences: list[dict], reviews: dict[tuple[str, str], dict]) -> list[dict]:
    """A reviewer's decision replaces the rules' HOLD. Only held absences are
    reviewed: what the rules decided to write is never overridden here."""
    applied = []
    for a in absences:
        r = reviews.get((a["source"], a["source_ref"]))
        if r is None or a["decision"] != "HOLD":
            applied.append(a)
        elif r["action"] == "WRITE":
            applied.append({**a, "decision": "WRITE", "code": r["code"],
                            "review_note": f"written by a reviewer ({a['hold_reason']}): {r['note']}"})
        else:
            applied.append({**a, "hold_reason": f"{a['hold_reason']}; dismissed by a reviewer: {r['note']}"})
    return applied


def save_outcomes(engine: Engine, run_id: str, dry_run: bool, outcomes: list[Outcome],
                  replace_all: bool = True) -> None:
    """Store the run's outcomes: all of them, or only the rows of the
    absences this run handled (a single review)."""
    rows = [{"run_id": run_id, "dry_run": dry_run, "source": o.source, "source_ref": o.source_ref,
             "employee_id": o.employee_id, "date": o.date, "code": o.code, "decision": o.decision,
             "submission_id": o.submission_id, "final_status": o.final_status, "reason": o.reason,
             "issues": [vars(i) for i in o.issues]} for o in outcomes]
    with engine.begin() as conn:
        if replace_all:
            conn.execute(submission.delete())
        else:
            for o in outcomes:
                conn.execute(submission.delete().where(submission.c.source == o.source,
                                                       submission.c.source_ref == o.source_ref))
        if rows:
            conn.execute(submission.insert(), rows)


def run(engine: Engine, settings, only: tuple[str, str] | None = None) -> list[Outcome]:
    """One payroll run: every decided absence, or `only` the one with that
    (source, source_ref), as the review queue does after a decision."""
    from app.clients.payroll import PayrollClient

    ensure_schema(engine)
    run_id = f"{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}"
    dry_run = settings.payroll_dry_run
    absences = apply_reviews(read_absences(engine), read_reviews(engine))
    if only is not None:
        absences = [a for a in absences if (a["source"], a["source_ref"]) == only]
    logger.info("payroll run %s: %d absences%s", run_id, len(absences), " (DRY RUN: nothing is sent)" * dry_run)

    with writer_lock(engine):
        writer = PayrollWriter(PayrollClient.from_settings(settings), Auditor(engine, run_id, dry_run),
                               dry_run=dry_run, poll_seconds=settings.payroll_poll_seconds)
        outcomes = writer.sync(absences)
    save_outcomes(engine, run_id, dry_run, outcomes, replace_all=only is None)
    return outcomes


def main() -> None:
    from app.config import settings
    from app.db import get_engine

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    outcomes = run(get_engine(), settings)

    written = [o for o in outcomes if o.decision == "written"]
    logger.info("payroll run: %d written, %d held for review; final status: %s", len(written),
                len(outcomes) - len(written),
                ", ".join(f"{s} {sum((o.final_status or 'none') == s for o in written)}"
                          for s in sorted({o.final_status or "none" for o in written})))


if __name__ == "__main__":
    main()

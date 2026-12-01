"""HTTP routes for the review queue and the payroll audit log (Part B6).

    GET  /api/review           held absences, what each needs, payroll's issues
    POST /api/review           a reviewer's decision: write with a code, or dismiss
    GET  /api/payroll/audit    the audit log, newest first

A decision is kept (payroll.review) and applied at once by running the payroll
writer for that one absence, with the same checks, retries and audit as the
pipeline. Every later run applies it again, so it is neither lost nor written
twice. Only absences the rules held can be reviewed: the queue is for what the
rules could not decide, not a way around them.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import inspect, select

from app.config import settings
from app.db import get_engine
from app.payroll import store as payroll
from app.raw import schema as raw
from app.resolve import schema as core

router = APIRouter(prefix="/api")


def _require_payroll_run(engine) -> None:
    if not inspect(engine).has_table(payroll.submission.name, schema=payroll.SCHEMA):
        raise HTTPException(503, "The payroll step has not run yet")
    payroll.ensure_schema(engine)   # tables added since that run (CREATE IF NOT EXISTS; never drops)


def _message(conn, source: str, source_ref: str) -> dict | None:
    """The message as it was written, and where it is in the source."""
    if source == "reception_log":
        if not source_ref.isdigit():
            return None
        r = conn.execute(select(raw.callout_log).where(raw.callout_log.c.source_row == int(source_ref))).first()
        return r and {"text": r.message, "sender": r.caller, "at": f"{r.date} {r.time}", "channel": r.channel,
                      "vm_received": r.vm_received, "ref": f"{r.source_file} row {r.source_row}"}
    r = conn.execute(select(raw.chat_message).where(raw.chat_message.c.sent_at == source_ref,
                                                    raw.chat_message.c.sender.is_not(None))).first()
    return r and {"text": r.text, "sender": r.sender, "at": r.sent_at, "channel": "chat", "vm_received": None,
                  "ref": f"{r.source_file} line {r.source_row}"}


def _state(row: dict, review: dict | None) -> str:
    """open: waits for a reviewer. written / dismissed: a reviewer decided.
    issue: written by the rules, but payroll flagged something."""
    if review is not None and row["decision"] == "written":
        return "written"
    if review is not None and review["action"] == "DISMISS":
        return "dismissed"
    return "open" if row["decision"] == "held_for_review" else "issue"


@router.get("/review")
def queue() -> dict:
    engine = get_engine()
    _require_payroll_run(engine)
    reviews = payroll.read_reviews(engine)
    s, a, e = payroll.submission.c, core.absence.c, core.employee.c
    query = (select(payroll.submission, a.employee_id.label("hr_employee_id"), e.full_name, a.building_name,
                    a.shift, a.reason.label("absence_reason"), a.reason_detail, a.received_at, a.received_basis,
                    a.notice_hours, a.confidence, a.employee_match)
             .select_from(payroll.submission
                          .outerjoin(core.absence, (a.source == s.source) & (a.source_ref == s.source_ref))
                          .outerjoin(core.employee, e.employee_id == a.employee_id))
             .order_by(s.date.asc().nulls_last(), s.source, s.source_ref))
    items = []
    with engine.connect() as conn:
        for r in conn.execute(query):
            row = dict(r._mapping)
            review = reviews.get((row["source"], row["source_ref"]))
            if row["decision"] == "written" and not row["issues"] and review is None:
                continue   # written by the rules, nothing to look at
            items.append({**row, "state": _state(row, review), "review": review,
                          "message": _message(conn, row["source"], row["source_ref"])})
        codes = [dict(c._mapping) for c in conn.execute(
            select(raw.payroll_code.c.code, raw.payroll_code.c.description, raw.payroll_code.c.paid))]
    return {"dry_run": settings.payroll_dry_run, "codes": codes, "items": items}


class Decision(BaseModel):
    source: str
    source_ref: str
    action: Literal["WRITE", "DISMISS"]
    code: str | None = None           # required to write
    note: str = Field(min_length=3)   # why: kept with the decision and in payroll's CSV reason


@router.post("/review")
def decide(decision: Decision) -> dict:
    engine = get_engine()
    _require_payroll_run(engine)
    a = core.absence.c
    with engine.connect() as conn:
        absence = conn.execute(select(core.absence).where(a.source == decision.source,
                                                          a.source_ref == decision.source_ref)).first()
        codes = {c for (c,) in conn.execute(select(raw.payroll_code.c.code))}
    if absence is None:
        raise HTTPException(404, "No absence from that message")
    if absence.decision != "HOLD":
        raise HTTPException(409, "Only held absences are reviewed; the rules decided to write this one")
    if decision.action == "WRITE":
        if decision.code not in codes:
            raise HTTPException(422, f"code must be one payroll accepts: {', '.join(sorted(codes))}")
        if not absence.payroll_id or absence.shift_date is None:
            raise HTTPException(422, "The employee or the date is not known, so it cannot be written from here")

    payroll.save_review(engine, decision.source, decision.source_ref, decision.action,
                        decision.code if decision.action == "WRITE" else None, decision.note)
    try:
        [outcome] = payroll.run(engine, settings, only=(decision.source, decision.source_ref))
    except RuntimeError as exc:   # the pipeline is writing right now
        raise HTTPException(409, str(exc)) from exc
    return {"decision": outcome.decision, "submission_id": outcome.submission_id,
            "final_status": outcome.final_status, "reason": outcome.reason, "dry_run": settings.payroll_dry_run}


@router.get("/payroll/audit")
def audit(limit: int = 200) -> list[dict]:
    engine = get_engine()
    _require_payroll_run(engine)
    log = payroll.audit_log.c
    with engine.connect() as conn:
        rows = conn.execute(select(payroll.audit_log).order_by(log.id.desc()).limit(min(max(limit, 1), 1000)))
        return [dict(r._mapping) for r in rows]

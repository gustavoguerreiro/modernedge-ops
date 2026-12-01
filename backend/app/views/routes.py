"""HTTP routes for the building view.

    GET /api/period                         the period and the default day to show
    GET /api/buildings?date=&shift=&at=     every building's summary for one shift
    GET /api/buildings/{name}?date=&shift=&at=   one building, person by person

`date` defaults to the last day with punches; `shift` to DAY; `at` (a local
date-time) is optional and asks for the situation at that moment.
"""

from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import Connection, select

from app.db import get_engine
from app.resolve import schema as core
from app.views.building import building_shift

router = APIRouter(prefix="/api")


def _rows(conn: Connection, query) -> list[dict]:
    return [dict(r._mapping) for r in conn.execute(query)]


def _load(conn: Connection, day: dt.date) -> dict:
    """The core rows a building view needs for one day."""
    att, cov, ab = core.attendance.c, core.coverage.c, core.absence.c
    return {
        "buildings": _rows(conn, select(core.building).order_by(core.building.c.building_name)),
        "changes": _rows(conn, select(core.building_post_change)),
        "employees": {e["employee_id"]: e for e in _rows(conn, select(core.employee))},
        "assignments": _rows(conn, select(core.employee_assignment)),
        "attendance": _rows(conn, select(core.attendance).where(att.shift_date == day)),
        "coverage": _rows(conn, select(core.coverage).where(cov.shift_date == day)),
        "absences": _rows(conn, select(core.absence).where(ab.shift_date == day)),
    }


def _default_day(conn: Connection) -> dt.date:
    """The last day anyone punched for, within the period."""
    period = conn.execute(select(core.period)).first()
    if period is None:
        raise HTTPException(503, "The core schema has not been built yet")
    att = core.attendance.c
    last = conn.execute(select(att.shift_date).where(att.shift_date <= period.end_date)
                        .order_by(att.shift_date.desc()).limit(1)).scalar()
    return last or period.end_date


def _views(day: dt.date | None, shift: str, at: dt.datetime | None, only: str | None = None) -> list[dict]:
    shift = shift.upper()
    if shift not in ("DAY", "NIGHT"):
        raise HTTPException(422, "shift must be DAY or NIGHT")
    with get_engine().connect() as conn:
        day = day or _default_day(conn)
        data = _load(conn, day)
    buildings = [b for b in data.pop("buildings") if only is None or b["building_name"] == only]
    if only and not buildings:
        raise HTTPException(404, f"No building named {only!r}")
    return [building_shift(b, day, shift, at=at, **data) for b in buildings]


@router.get("/period")
def period() -> dict:
    with get_engine().connect() as conn:
        row = conn.execute(select(core.period)).first()
        if row is None:
            raise HTTPException(503, "The core schema has not been built yet")
        return {"period": row.period, "start_date": row.start_date, "end_date": row.end_date,
                "default_date": _default_day(conn)}


@router.get("/buildings")
def buildings(date: dt.date | None = None, shift: str = "DAY",
              at: dt.datetime | None = Query(None, description="Local time, e.g. 2026-10-30T18:00")) -> list[dict]:
    """Summary per building: the people lists are left out."""
    return [{k: v for k, v in view.items() if k != "people"} for view in _views(date, shift, at)]


@router.get("/buildings/{name}")
def building(name: str, date: dt.date | None = None, shift: str = "DAY",
             at: dt.datetime | None = None) -> dict:
    return _views(date, shift, at, only=name)[0]

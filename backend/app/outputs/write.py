"""Write the output files from the core schema.

    python -m app.outputs.write

Each file is written to a temporary name and then renamed, so a reader never
sees half a file, and a failed run leaves the previous file in place. The
backup notes are written the same way, as a whole folder.
"""

from __future__ import annotations

import csv
import logging
import os
import shutil
from pathlib import Path

from sqlalchemy import Engine, inspect, select

from app.metrics.ar import aging_totals
from app.metrics.kpis import COLUMNS as KPI_COLUMNS
from app.payroll import store as payroll
from app.resolve import schema as core

logger = logging.getLogger(__name__)

EXCEPTION_COLUMNS = ["source", "record_ref", "issue", "action_taken", "confidence"]
PAYROLL_COLUMNS = ["source", "source_ref", "employee_id", "date", "code", "decision", "submission_id",
                   "final_status", "reason"]


def write_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows({c: row[c] for c in columns} for row in rows)
    os.replace(temporary, path)


def _payroll_ran(engine: Engine) -> bool:
    """Whether the payroll step has run against this database yet."""
    return inspect(engine).has_table(payroll.submission.name, schema=payroll.SCHEMA)


def _payroll_rows(engine: Engine) -> list[dict]:
    if not _payroll_ran(engine):
        return []
    s = payroll.submission.c
    with engine.connect() as conn:
        result = conn.execute(select(payroll.submission).order_by(
            s.date.asc().nulls_last(), s.employee_id.asc().nulls_last(), s.source, s.source_ref))
        return [dict(row._mapping) for row in result]


def exceptions(engine: Engine) -> list[dict]:
    """Every flag of the last build, in the order it was raised, then what
    the last payroll run flagged."""
    with engine.connect() as conn:
        result = conn.execute(select(core.exception).order_by(core.exception.c.id))
        rows = [{**row._mapping, "confidence": f"{row.confidence:.2f}"} for row in result]
    for sub in _payroll_rows(engine):
        for issue in sub["issues"]:
            rows.append({"source": "payroll", "record_ref": f"{sub['source']} {sub['source_ref']}",
                         "issue": issue["issue"], "action_taken": issue["action_taken"],
                         "confidence": f"{issue['confidence']:.2f}"})
    return rows


def payroll_submissions(engine: Engine) -> list[dict]:
    """One row per decided absence, written or held, as the last run left it."""
    return [{c: _cell(row[c]) for c in PAYROLL_COLUMNS} for row in _payroll_rows(engine)]


def _cell(value) -> str:
    """CSV text: blank for unknown, plain decimals (no symbols or separators)."""
    return "" if value is None else str(value)


def write_backup_notes(engine: Engine, folder: Path) -> int:
    """One <posting_id>.txt per billable coverage shift (core.backup_note).
    The folder is rebuilt whole, so a note from an earlier run whose posting is
    no longer billable does not linger."""
    with engine.connect() as conn:
        notes = conn.execute(select(core.backup_note.c.posting_id, core.backup_note.c.text)
                             .order_by(core.backup_note.c.posting_id)).all()
    temporary = folder.with_name(folder.name + ".tmp")
    shutil.rmtree(temporary, ignore_errors=True)
    temporary.mkdir(parents=True)
    for posting_id, text in notes:   # ids were checked as safe file names in the build
        (temporary / f"{posting_id}.txt").write_text(text, encoding="utf-8", newline="\n")
    shutil.rmtree(folder, ignore_errors=True)
    os.replace(temporary, folder)
    return len(notes)


def kpis(engine: Engine) -> list[dict]:
    with engine.connect() as conn:
        result = conn.execute(select(core.kpi_building).order_by(core.kpi_building.c.building))
        return [{k: _cell(v) for k, v in row._mapping.items()} for row in result]


def ar_aging(engine: Engine) -> list[dict]:
    with engine.connect() as conn:
        items = [dict(r._mapping) for r in conn.execute(select(core.ar_open_item))]
    return [{"bucket": t["bucket"], "open_amount": _cell(t["open_amount"])} for t in aging_totals(items)]


# The decisions log is written by people, in docs/, and copied out with the
# other outputs. Compose mounts docs/ at /srv/docs (the working directory).
DECISIONS_LOG = Path("docs/decisions_log.md")


def write_outputs(engine: Engine, output_dir: Path) -> None:
    files = [("exceptions.csv", EXCEPTION_COLUMNS, exceptions(engine)),
             ("kpis_by_building.csv", KPI_COLUMNS, kpis(engine)),
             ("ar_aging.csv", ["bucket", "open_amount"], ar_aging(engine)),
             ("payroll_submissions.csv", PAYROLL_COLUMNS, payroll_submissions(engine))]
    for name, columns, rows in files:
        write_csv(output_dir / name, columns, rows)
        logger.info("wrote %s (%d rows)", output_dir / name, len(rows))
    notes = write_backup_notes(engine, output_dir / "backup_notes")
    logger.info("wrote %s (%d notes)", output_dir / "backup_notes", notes)
    if DECISIONS_LOG.exists():
        shutil.copyfile(DECISIONS_LOG, output_dir / "decisions_log.md")
        logger.info("wrote %s", output_dir / "decisions_log.md")
    else:
        logger.warning("%s not found; decisions_log.md not written", DECISIONS_LOG)


def main() -> None:
    from app.config import settings
    from app.db import get_engine

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    write_outputs(get_engine(), Path(settings.output_dir))


if __name__ == "__main__":
    main()

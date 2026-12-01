"""Write the output files from the core schema.

    python -m app.outputs.write

Each file is written to a temporary name and then renamed, so a reader never
sees half a file, and a failed run leaves the previous file in place.
"""

from __future__ import annotations

import csv
import logging
import os
import shutil
from pathlib import Path

from sqlalchemy import Engine, select

from app.metrics.ar import aging_totals
from app.metrics.kpis import COLUMNS as KPI_COLUMNS
from app.resolve import schema as core

logger = logging.getLogger(__name__)

EXCEPTION_COLUMNS = ["source", "record_ref", "issue", "action_taken", "confidence"]


def write_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows({c: row[c] for c in columns} for row in rows)
    os.replace(temporary, path)


def exceptions(engine: Engine) -> list[dict]:
    """Every flag of the last build, in the order it was raised."""
    with engine.connect() as conn:
        result = conn.execute(select(core.exception).order_by(core.exception.c.id))
        return [{**row._mapping, "confidence": f"{row.confidence:.2f}"} for row in result]


def _cell(value) -> str:
    """CSV text: blank for unknown, plain decimals (no symbols or separators)."""
    return "" if value is None else str(value)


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
             ("ar_aging.csv", ["bucket", "open_amount"], ar_aging(engine))]
    for name, columns, rows in files:
        write_csv(output_dir / name, columns, rows)
        logger.info("wrote %s (%d rows)", output_dir / name, len(rows))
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

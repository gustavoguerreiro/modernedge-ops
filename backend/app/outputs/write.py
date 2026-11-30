"""Write the output files from the core schema.

    python -m app.outputs.write

Each file is written to a temporary name and then renamed, so a reader never
sees half a file, and a failed run leaves the previous file in place.
"""

from __future__ import annotations

import csv
import logging
import os
from pathlib import Path

from sqlalchemy import Engine, select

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


def write_outputs(engine: Engine, output_dir: Path) -> None:
    rows = exceptions(engine)
    write_csv(output_dir / "exceptions.csv", EXCEPTION_COLUMNS, rows)
    logger.info("wrote %s (%d rows)", output_dir / "exceptions.csv", len(rows))


def main() -> None:
    from app.config import settings
    from app.db import get_engine

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    write_outputs(get_engine(), Path(settings.output_dir))


if __name__ == "__main__":
    main()

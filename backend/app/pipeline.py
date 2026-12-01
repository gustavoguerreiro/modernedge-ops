"""Run the whole system once, from the client's sources to the output files.

    python -m app.pipeline

This is what `docker compose up` runs (the `pipeline` service). Each step
reads only what the step before it wrote, so a step can also be run on its
own while working on it:

  1. raw load     every file in DATA_DIR and every API, into the raw schema
  2. core build   resolution, tie-out and metrics, into the core schema
  3. payroll      decided absences written to the payroll API (app/payroll)
  4. outputs      the files the package README defines, into OUTPUT_DIR

A failed step stops the run with a non-zero exit, so Compose reports it and
the previous raw and core data stay as they were (each is replaced in a single
transaction).
"""

from __future__ import annotations

import datetime as dt
import logging
import sys

from app.outputs import write as outputs
from app.payroll import store as payroll
from app.raw import load as raw_load
from app.resolve import build as core_build

logger = logging.getLogger("app.pipeline")

STEPS = (("raw load", raw_load.main), ("core build", core_build.main), ("payroll", payroll.main),
         ("outputs", outputs.main))


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    started = dt.datetime.now()
    for number, (name, step) in enumerate(STEPS, 1):
        logger.info("step %d/%d: %s", number, len(STEPS), name)
        try:
            step()
        except Exception:
            logger.exception("step %d/%d (%s) failed; the run stops here", number, len(STEPS), name)
            return 1
    logger.info("pipeline finished in %.1fs", (dt.datetime.now() - started).total_seconds())
    return 0


if __name__ == "__main__":
    sys.exit(main())

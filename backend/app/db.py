"""Database connection.

The engine is created on demand rather than at import time, so importing a
module that defines tables never needs a configured environment (tests import
table definitions without a database).
"""

from __future__ import annotations

from functools import lru_cache

from sqlalchemy import Engine, create_engine


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """The process-wide SQLAlchemy engine (one connection pool per process)."""
    from app.config import settings  # imported here: see module docstring

    # pool_pre_ping: test a pooled connection before using it, so a database
    # restart does not surface as a "connection closed" error mid-run.
    return create_engine(settings.database_url, pool_pre_ping=True)

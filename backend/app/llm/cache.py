"""Remember every model answer, keyed by exactly what was asked.

The key is a hash of: the task name, the model, the system prompt, the output
schema and the input's own hash. Asking the same thing again returns the
stored answer for free. Change any of those (a new prompt, a new schema field,
another model, a different scan) and the key changes, so the question is
asked again. Nothing has to be invalidated by hand.

The answers live in their own schema, `llm`, which the raw and core rebuilds
never touch. That also makes runs reproducible: a rebuild uses the same
reading of each document as the run before it.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from typing import Protocol, TypeVar

from pydantic import BaseModel
from sqlalchemy import Column, DateTime, Engine, Integer, MetaData, Table, Text, select, text
from sqlalchemy.dialects.postgresql import JSONB

from app.llm.client import Extractor

T = TypeVar("T", bound=BaseModel)

SCHEMA = "llm"
metadata = MetaData(schema=SCHEMA)

answer = Table(
    "answer", metadata,
    Column("cache_key", Text, primary_key=True),
    Column("task", Text, nullable=False),            # e.g. "paf"
    Column("model", Text, nullable=False),
    Column("input_ref", Text, nullable=False),       # e.g. the file name, for people
    Column("output", JSONB, nullable=False),         # the validated answer
    Column("input_tokens", Integer),
    Column("output_tokens", Integer),
    Column("created_at", DateTime(timezone=True), nullable=False),
)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def cache_key(task: str, model: str, system: str, output_type: type[BaseModel], input_sha256: str) -> str:
    schema = json.dumps(output_type.model_json_schema(), sort_keys=True)
    return _sha256("\n".join([task, model, _sha256(system), _sha256(schema), input_sha256]))


class Store(Protocol):
    def get(self, key: str) -> dict | None: ...
    def put(self, key: str, row: dict) -> None: ...


class PostgresStore:
    """The `llm.answer` table. Created on first use, never dropped."""

    def __init__(self, engine: Engine):
        self.engine = engine
        with engine.begin() as conn:
            conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
            metadata.create_all(conn)

    def get(self, key: str) -> dict | None:
        with self.engine.connect() as conn:
            row = conn.execute(select(answer.c.output).where(answer.c.cache_key == key)).first()
        return row.output if row else None

    def put(self, key: str, row: dict) -> None:
        with self.engine.begin() as conn:
            conn.execute(answer.delete().where(answer.c.cache_key == key))
            conn.execute(answer.insert(), {"cache_key": key, **row})


class CachedExtractor:
    """An `Extractor` that asks the model only for answers it does not have."""

    def __init__(self, extractor: Extractor, store: Store):
        self.extractor = extractor
        self.store = store
        self.calls = 0  # model calls made, for the run log

    def extract(self, *, task: str, input_ref: str, input_sha256: str, system: str,
                content: list[dict], output_type: type[T]) -> T:
        key = cache_key(task, self.extractor.model, system, output_type, input_sha256)
        stored = self.store.get(key)
        if stored is not None:
            return output_type.model_validate(stored)

        parsed, usage = self.extractor.extract(system=system, content=content, output_type=output_type)
        self.calls += 1
        self.store.put(key, {
            "task": task, "model": self.extractor.model, "input_ref": input_ref,
            "output": parsed.model_dump(mode="json"), **usage,
            "created_at": dt.datetime.now(dt.timezone.utc),
        })
        return parsed

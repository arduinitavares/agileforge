"""Copy immutable SQLite bytes for tests that start after Sprint creation."""

from __future__ import annotations

import sqlite3
from functools import cache
from typing import TYPE_CHECKING

from tests.conftest import fresh_test_engine
from tests.workflow.execution_fixtures import seed_started_execution

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine

type ExecutionIds = tuple[int, int, int, int]


@cache
def started_execution_template(
    checklist_items: tuple[str, ...] = ("Run focused tests",),
) -> tuple[bytes, ExecutionIds]:
    """Build a real, unbound Sprint once per checklist in this pytest worker."""
    with fresh_test_engine("sqlite:///:memory:") as source:
        ids = seed_started_execution(source, checklist_items=checklist_items)
        with source.connect() as connection:
            db = connection.connection.driver_connection
            if not isinstance(db, sqlite3.Connection) or db.in_transaction:
                message = "Expected a committed SQLite execution fixture."
                raise ValueError(message)
            return db.serialize(), ids


def copy_started_execution(engine: Engine) -> ExecutionIds:
    """Populate only a fresh test database, keeping file-backed tests on real setup."""
    if engine.url.database != ":memory:":
        return seed_started_execution(engine)
    data, ids = started_execution_template()
    with engine.connect() as connection:
        db = connection.connection.driver_connection
        if (
            not isinstance(db, sqlite3.Connection)
            or db.in_transaction
            or db.total_changes
            or db.execute("SELECT 1 FROM projects LIMIT 1").fetchone()
        ):
            message = "Expected a fresh SQLite execution fixture."
            raise ValueError(message)
        db.deserialize(data)
    return ids

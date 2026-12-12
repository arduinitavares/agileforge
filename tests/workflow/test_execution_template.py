"""Isolation checks for disposable task-completion databases."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sqlmodel import Session

from models.core import Task
from models.enums import TaskStatus
from tests.conftest import fresh_test_engine
from tests.workflow import execution_templates

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine


def test_started_execution_copies_are_isolated(engine: Engine) -> None:
    """Writes in a prior test must not leak into the next copy."""
    ids = execution_templates.copy_started_execution(engine)
    with Session(engine) as session:
        task = session.get_one(Task, ids[-1])
        task.description = "modified after copy"
        session.commit()
    with pytest.raises(ValueError, match="fresh"):
        execution_templates.copy_started_execution(engine)
    with fresh_test_engine("sqlite:///:memory:") as other:
        assert execution_templates.copy_started_execution(other) == ids
        with Session(other) as session:
            original = session.get_one(Task, ids[-1])
            assert original.description != "modified after copy"
            assert original.status == TaskStatus.IN_PROGRESS

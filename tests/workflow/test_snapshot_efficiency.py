"""Bound repeated contract reads to a single consistent workflow snapshot."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from repositories.workflow import WorkflowFactLoadError, WorkflowFactRepository
from services.specs.accepted_specification import (
    AcceptedSpecificationIntegrityError,
    load_accepted_specification,
    workflow_specification_read,
)
from tests.workflow.test_superseded_story_dependencies import _replace, _seed

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.engine import Engine

_MAX_DECISION_READS = 2


def test_snapshot_reuses_only_its_own_verified_contract(engine: Engine) -> None:
    """History adds Stories but never needs a second copy of the same proof."""
    scenario = _seed(engine, count=2)
    _replace(engine, scenario.artifact_ids[0])
    with Session(engine) as session:
        repository = WorkflowFactRepository(session)
        ordinary = repository.load(scenario.project_id)
        session.rollback()
        connection = session.connection()
        connection.exec_driver_sql("BEGIN")
        statements: list[str] = []

        @event.listens_for(connection, "before_cursor_execute")
        def count_decisions(
            _conn: object, _cursor: object, statement: str, *_args: object
        ) -> None:
            if "FROM specification_decisions" in statement:
                statements.append(statement)

        assert repository.load(scenario.project_id) == ordinary
        first = len(statements)
        assert first > 0
        assert repository.load(scenario.project_id) == ordinary
        assert len(statements) == 2 * first
        connection.exec_driver_sql(
            "UPDATE specification_decisions SET decision = 'rejected'"
        )
        with pytest.raises(WorkflowFactLoadError):
            repository.load(scenario.project_id)
        session.rollback()
        assert repository.load(scenario.project_id) == ordinary
        # One exact contract proof and one independent product history query.
        assert first <= _MAX_DECISION_READS


def test_read_scope_observes_concurrent_commits_outside_transaction(
    tmp_path: Path,
) -> None:
    """A legacy-mode SELECT alone does not freeze SQLite state."""
    engine = create_engine(f"sqlite:///{tmp_path / 'read.db'}")
    try:
        SQLModel.metadata.create_all(engine)
        scenario = _seed(engine, count=1)
        with Session(engine) as session:
            story = WorkflowFactRepository(session).load(scenario.project_id).stories[0]

            def load_contract() -> None:
                load_accepted_specification(
                    session,
                    project_id=scenario.project_id,
                    spec_version_id=story.accepted_spec_version_id,
                    spec_hash=story.accepted_spec_hash,
                )

            with workflow_specification_read(session):
                load_contract()
                with engine.begin() as writer:
                    writer.exec_driver_sql(
                        "UPDATE specification_decisions SET decision = 'rejected'"
                    )
                with pytest.raises(AcceptedSpecificationIntegrityError):
                    load_contract()
    finally:
        engine.dispose()

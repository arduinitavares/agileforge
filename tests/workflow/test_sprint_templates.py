"""Isolation contracts for reusable, provider-free Sprint history."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sqlmodel import Session, select

from models.core import Task, UserStory
from tests.conftest import fresh_test_engine
from tests.workflow import execution_retry_support as retry
from tests.workflow import retry_execution_fixtures as multi
from tests.workflow import test_superseded_story_dependencies as stories

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.engine import Engine


def test_scenario_copies_keep_exact_history_and_reject_nonempty_targets(
    engine: Engine,
) -> None:
    """Reusing one starting point cannot revert a test's edits or leak them."""
    scenario = stories._seed(engine)
    before = stories._snapshot(engine, scenario)
    with Session(engine) as session:
        story = session.get_one(UserStory, scenario.story_ids[0])
        story.title = "only in the first copy"
        session.commit()
    with pytest.raises(ValueError, match="fresh"):
        stories._seed(engine)
    with fresh_test_engine("sqlite:///:memory:") as other:
        assert stories._seed(other) == scenario
        assert stories._snapshot(other, scenario) == before
    with Session(engine) as session:
        assert session.get_one(UserStory, scenario.story_ids[0]).title == (
            "only in the first copy"
        )


def test_closed_sprint_copies_isolate_changes_and_keep_real_domains(
    engine: Engine,
) -> None:
    """Only the immutable history is shared, even after a committed edit."""
    first, *ids = retry.copy_completed_sprint(engine)
    with Session(engine) as session:
        task = session.exec(select(Task)).one()
        original = task.description
        task.description = "changed in this case"
        session.commit()
    with pytest.raises(ValueError, match="fresh"):
        retry.copy_completed_sprint(engine)
    with fresh_test_engine("sqlite:///:memory:") as other:
        second, *other_ids = retry.copy_completed_sprint(other)
        assert second is not first
        assert other_ids == ids
        with Session(other) as session:
            assert session.exec(select(Task)).one().description == original
    with Session(engine) as session:
        assert session.exec(select(Task)).one().description == "changed in this case"


def test_closed_sprint_files_are_private_and_never_overwritten(tmp_path: Path) -> None:
    """Use a real file per retry test, including across reconnects."""
    first_path = tmp_path / "first.sqlite"
    first, _, *ids = retry.completed_sprint_file(first_path)
    try:
        with Session(first) as session:
            task = session.exec(select(Task)).one()
            original = task.description
            task.description = "edited"
            session.commit()
    finally:
        first.dispose()
    with pytest.raises(FileExistsError):
        retry.completed_sprint_file(first_path)
    second, _, *other_ids = retry.completed_sprint_file(tmp_path / "second.sqlite")
    try:
        assert other_ids == ids
        with Session(second) as session:
            assert session.exec(select(Task)).one().description == original
        with Session(first) as session:
            assert session.exec(select(Task)).one().description == "edited"
    finally:
        second.dispose()
        first.dispose()


def test_multi_sprint_retry_copies_preserve_replay_without_shared_objects(
    tmp_path: Path,
) -> None:
    """History is shared as bytes, including the original task replay inputs."""
    first, one = multi.completed_retry_file(tmp_path / "a.sqlite")
    try:
        assert one.domain.transition(one.original_first_task_request).ok
        saved = dict(one.original_first_task_output)
        one.original_first_task_output.clear()
        one.original_first_task_request.checklist_result.clear()
    finally:
        first.dispose()
    second, two = multi.completed_retry_file(tmp_path / "b.sqlite")
    try:
        assert two.domain is not one.domain
        assert two.original_first_task_output == saved
        assert two.original_first_task_request.checklist_result
        replay = two.domain.transition(two.original_first_task_request)
        assert replay.ok
        assert replay.output == saved
    finally:
        second.dispose()

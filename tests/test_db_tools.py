# tests/test_db_tools.py
"""Database fixture ownership and provider-free Project hierarchy tools."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from threading import Barrier
from typing import TYPE_CHECKING, cast
from unittest.mock import patch

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, create_engine, select

import agile_sqlmodel
from agile_sqlmodel import Project
from models import db
from models.core import Epic, Feature, Theme
from models.product_definition import VisionInterviewTurn
from tests.conftest import build_schema_image, fresh_test_engine
from tests.vision_lineage_fixtures import seed_accepted_vision
from tools import db_tools
from tools.db_tools import (
    CreateOrGetProjectInput,
    QueryProjectStructureFailure,
    QueryProjectStructureSuccess,
    create_or_get_project,
    persist_roadmap,
    query_project_structure,
)

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.engine import Engine


EXPECTED_FEATURE_COUNT = 2


def _created_roadmap_count(result: object, kind: str) -> int:
    """Read one successful roadmap collection without exporting a test-only type."""
    assert isinstance(result, dict)
    result_mapping = cast("dict[str, object]", result)
    assert result_mapping["success"] is True
    created = result_mapping["created"]
    assert isinstance(created, dict)
    created_mapping = cast("dict[str, object]", created)
    entries = created_mapping[kind]
    assert isinstance(entries, list)
    return len(entries)


def _roadmap() -> list[dict[str, object]]:
    return [
        {
            "quarter": "Q1",
            "theme_title": "Authentication",
            "theme_description": "User identity and access",
            "epics": [
                {
                    "epic_title": "Login System",
                    "epic_summary": "Email and OAuth login",
                    "features": [
                        {"title": "Email Login", "description": "Basic email/password"},
                        {"title": "OAuth 2.0", "description": "Third-party login"},
                    ],
                }
            ],
        }
    ]


def test_create_project_new(engine: Engine) -> None:
    """Create one Project through the retained project tool."""
    del engine

    result = create_or_get_project(
        CreateOrGetProjectInput(
            project_name="Test Project",
            vision="To revolutionize testing",
            description=None,
        )
    )

    assert result == {
        "success": True,
        "project_id": 1,
        "action": "created",
        "message": "Created project 'Test Project' with ID 1",
    }


def test_create_project_existing(engine: Engine) -> None:
    """Keep the Project tool idempotent by name."""
    first = create_or_get_project(
        CreateOrGetProjectInput(
            project_name="Existing Project", vision=None, description=None
        )
    )
    second = create_or_get_project(
        CreateOrGetProjectInput(
            project_name="Existing Project", vision=None, description=None
        )
    )

    assert first["action"] == "created"
    assert second["action"] == "updated"
    assert second["project_id"] == first["project_id"]
    with Session(engine) as session:
        assert len(session.exec(select(Project)).all()) == 1


def test_persist_roadmap_retains_only_theme_epic_feature_hierarchy(
    engine: Engine,
) -> None:
    """Persist the honest hierarchy without a false Feature-to-Story edge."""
    project_id = create_or_get_project(
        CreateOrGetProjectInput(
            project_name="Roadmap Project", vision=None, description=None
        )
    )["project_id"]

    result = persist_roadmap(project_id, _roadmap())

    assert result["success"] is True
    assert _created_roadmap_count(result, "themes") == 1
    assert _created_roadmap_count(result, "epics") == 1
    assert _created_roadmap_count(result, "features") == EXPECTED_FEATURE_COUNT
    with Session(engine) as session:
        assert len(session.exec(select(Theme)).all()) == 1
        assert len(session.exec(select(Epic)).all()) == 1
        assert len(session.exec(select(Feature)).all()) == EXPECTED_FEATURE_COUNT


def test_benchmark_override_isolates_reads_and_writes(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The benchmark scripts install a tool-local getter before calling DB tools."""
    with fresh_test_engine("sqlite:///:memory:") as benchmark:
        for target, name in ((engine, "Configured"), (benchmark, "Synthetic")):
            with Session(target) as session:
                session.add(Project(project_id=1, name=name))
                session.commit()
        monkeypatch.setitem(vars(db_tools), "get_engine", lambda: benchmark)
        assert persist_roadmap(1, _roadmap())["success"]
        with Session(engine) as session:
            assert session.exec(select(Theme)).all() == []
        result = query_project_structure(1)
        assert result["success"]
        summary = cast("QueryProjectStructureSuccess", result)["structure"]
        assert summary["project"]["name"] == "Synthetic"
        assert len(summary["themes"]) == 1


def test_query_project_structure_returns_only_current_hierarchy(engine: Engine) -> None:
    """Expose exactly Theme, Epic, and Feature records for a Project."""
    project_id = create_or_get_project(
        CreateOrGetProjectInput(
            project_name="Query Project",
            vision="Test vision statement",
            description=None,
        )
    )["project_id"]
    with Session(engine) as session:
        seed_accepted_vision(
            session,
            project_id=project_id,
            statement="Test vision statement",
        )
    persist_roadmap(project_id, _roadmap())

    result = query_project_structure(project_id)

    assert result["success"] is True
    success = cast("QueryProjectStructureSuccess", result)
    structure = success["structure"]
    assert structure["project"]["name"] == "Query Project"
    assert structure["project"]["vision"] == "Test vision statement"
    feature = structure["themes"][0]["epics"][0]["features"][0]
    assert feature == {"id": 1, "title": "Email Login"}


def test_query_project_structure_fails_closed_on_ambiguous_vision(
    engine: Engine,
) -> None:
    """Reject two accepted Vision roots instead of selecting one arbitrarily."""
    project_id = create_or_get_project(
        CreateOrGetProjectInput(
            project_name="Ambiguous Vision Project", vision=None, description=None
        )
    )["project_id"]
    with Session(engine) as session:
        seed_accepted_vision(session, project_id=project_id, statement="First root.")
        seed_accepted_vision(
            session,
            project_id=project_id,
            statement="Second root.",
            version_number=2,
        )

    result = query_project_structure(project_id)

    assert result["success"] is False
    failure = cast("QueryProjectStructureFailure", result)
    assert "Vision lineage is invalid" in failure["error"]


def test_query_project_structure_fails_closed_on_corrupt_vision_source_turn(
    engine: Engine,
) -> None:
    """Expose corrupt durable Vision source evidence through the tool envelope."""
    project_id = create_or_get_project(
        CreateOrGetProjectInput(
            project_name="Corrupt Vision Source Project", vision=None, description=None
        )
    )["project_id"]
    with Session(engine) as session:
        artifact = seed_accepted_vision(
            session,
            project_id=project_id,
            statement="Trust immutable Vision evidence.",
        )
        turn = session.get(VisionInterviewTurn, artifact.source_interview_turn_id)
        assert turn is not None
        turn.output_fingerprint = "corrupt"
        session.add(turn)
        session.commit()

    result = query_project_structure(project_id)

    assert result["success"] is False
    failure = cast("QueryProjectStructureFailure", result)
    assert "Vision lineage is invalid" in failure["error"]


def test_pure_test_does_not_construct_an_engine(request: pytest.FixtureRequest) -> None:
    """The always-installed database guard does not allocate unused databases."""
    assert "engine" not in request.node.funcargs


def test_implicit_engine_access_uses_the_same_function_fixture(
    request: pytest.FixtureRequest,
) -> None:
    """Implicit callers stay isolated even without an explicit engine argument."""
    assert "engine" not in request.node.funcargs
    implicit = agile_sqlmodel.get_engine()
    assert implicit is db.get_engine()
    assert implicit is request.getfixturevalue("engine")
    with implicit.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1


def test_fresh_engines_preserve_constraints_and_discard_all_rows() -> None:
    """Commit real rows, enforce an FK, then close the actual SQLite connection."""
    with (
        fresh_test_engine("sqlite:///:memory:") as first,
        first.begin() as connection,
    ):
        connection.exec_driver_sql(
            "CREATE TABLE fixture_parent (id INTEGER PRIMARY KEY)"
        )
        connection.exec_driver_sql(
            "CREATE TABLE fixture_child "
            "(parent_id INTEGER REFERENCES fixture_parent(id))"
        )
        connection.exec_driver_sql("INSERT INTO fixture_parent VALUES (1)")
        connection.exec_driver_sql("INSERT INTO fixture_child VALUES (1)")
        with pytest.raises(IntegrityError):
            connection.exec_driver_sql("INSERT INTO fixture_child VALUES (2)")
        raw = connection.connection.driver_connection
        assert isinstance(raw, sqlite3.Connection)
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        raw.execute("SELECT 1")
    with fresh_test_engine("sqlite:///:memory:") as second:
        assert second is not first
        with second.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
            assert (
                connection.exec_driver_sql(
                    "SELECT count(*) FROM sqlite_master WHERE name LIKE 'fixture_%'"
                ).scalar_one()
                == 0
            )
            assert (
                connection.exec_driver_sql("SELECT count(*) FROM projects").scalar_one()
                == 0
            )


def test_empty_schema_matches_real_ddl_and_isolates_changes(
    engine: Engine, empty_schema: bytes | None
) -> None:
    """Both creation paths include all tables and indexes without prior writes."""
    with (
        fresh_test_engine("sqlite:///:memory:") as reference,
        reference.connect() as original,
        engine.begin() as first,
    ):
        query = "SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name"
        expected = original.exec_driver_sql(query).all()
        assert first.exec_driver_sql(query).all() == expected
        first.exec_driver_sql("CREATE TABLE fixture_only (id INTEGER PRIMARY KEY)")
        first.exec_driver_sql("INSERT INTO fixture_only VALUES (1)")
    with (
        fresh_test_engine("sqlite:///:memory:", schema=empty_schema) as other,
        other.connect() as second,
    ):
        assert second.exec_driver_sql(query).all() == expected
        assert second.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1


def test_schema_refuses_file_databases(tmp_path: Path) -> None:
    """Never detach or replace the contents of a file-backed test database."""
    path = tmp_path / "fixture.sqlite3"
    with (
        pytest.raises(ValueError, match="in-memory"),
        fresh_test_engine(f"sqlite:///{path}", schema=b"unused"),
    ):
        pass
    assert not path.exists()


def test_sqlite_without_image_support_uses_real_schema(test_db_url: str) -> None:
    """A missing SQLite image API must leave ordinary database tests usable."""
    with patch("tests.conftest.sqlite3.Connection", object):
        image = build_schema_image(test_db_url)
    assert image is None
    with (
        fresh_test_engine(test_db_url, schema=image) as database,
        database.connect() as c,
    ):
        assert c.exec_driver_sql("SELECT count(*) FROM projects").scalar_one() == 0
        assert c.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1


@pytest.mark.usefixtures("empty_schema")
def test_concurrent_implicit_callers_construct_one_engine() -> None:
    """Simultaneous first requests share one function-scoped database."""
    # Count the engines handed to tests separately from the session's DDL source.
    callers = Barrier(4)

    def get_concurrently() -> Engine:
        callers.wait(timeout=10)
        return agile_sqlmodel.get_engine()

    with (
        patch("tests.conftest.create_engine", wraps=create_engine) as construct,
        ThreadPoolExecutor(max_workers=4) as executor,
    ):
        futures = [executor.submit(get_concurrently) for _ in range(4)]
        engines = [future.result(timeout=10) for future in futures]
    construct.assert_called_once()
    assert all(engine is engines[0] for engine in engines)


def test_failed_schema_setup_closes_the_owned_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A schema construction error propagates and still disposes the pool."""
    connections: list[sqlite3.Connection] = []

    def fail_setup(engine: Engine) -> None:
        with engine.connect() as connection:
            raw = connection.connection.driver_connection
            assert isinstance(raw, sqlite3.Connection)
            connections.append(raw)
        message = "schema setup failed"
        raise RuntimeError(message)

    monkeypatch.setattr(SQLModel.metadata, "create_all", fail_setup)
    with (
        pytest.raises(RuntimeError, match="schema setup failed"),
        fresh_test_engine("sqlite:///:memory:"),
    ):
        pass
    assert len(connections) == 1
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connections[0].execute("SELECT 1")


def test_engine_lifecycles_do_not_accumulate_global_connection_listeners(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fixture connections neither duplicate nor accumulate global PRAGMAs."""
    statements: list[str] = []

    def trace_connection() -> sqlite3.Connection:
        connection = sqlite3.connect(":memory:")
        connection.set_trace_callback(statements.append)
        return connection

    probe = create_engine("sqlite://", creator=trace_connection)
    try:
        with probe.connect():
            pass
        before = statements.count("PRAGMA foreign_keys=ON")
        assert before >= 1
        probe.dispose()
        statements.clear()
        monkeypatch.setattr(
            "tests.conftest.create_engine",
            partial(create_engine, creator=trace_connection),
        )
        for _ in range(3):
            with fresh_test_engine("sqlite:///:memory:"):
                pass
            assert statements.count("PRAGMA foreign_keys=ON") == before
            statements.clear()
        with probe.connect():
            pass
        assert statements.count("PRAGMA foreign_keys=ON") == before
    finally:
        probe.dispose()

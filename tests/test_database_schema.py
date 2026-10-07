import sqlite3
from pathlib import Path

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = (
    PROJECT_ROOT
    / "worker-agents"
    / "database-agent"
    / "db"
    / "schema.sql"
)


@pytest.fixture
def db():
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")

    with open(SCHEMA_PATH, "r", encoding="utf-8") as schema_file:
        connection.executescript(schema_file.read())

    yield connection
    connection.close()


def test_required_tables_exist(db):
    rows = db.execute(
        """
        SELECT name
        FROM sqlite_master
        WHERE type = 'table'
        """
    ).fetchall()

    tables = {row[0] for row in rows}

    assert "requirements" in tables
    assert "agents" in tables
    assert "tasks" in tables
    assert "task_routing" in tables


@pytest.mark.parametrize(
    "category",
    ["frontend", "backend", "database", "testing"],
)
def test_valid_task_categories_are_accepted(db, category):
    cursor = db.execute(
        """
        INSERT INTO requirements (requirement_text)
        VALUES (?)
        """,
        ("Example requirement",),
    )

    requirement_id = cursor.lastrowid

    db.execute(
        """
        INSERT INTO tasks
            (task_id, requirement_id, category, title, description)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            f"task-{category}",
            requirement_id,
            category,
            "Example task",
            "Example description",
        ),
    )

    db.commit()


def test_invalid_task_category_is_rejected(db):
    cursor = db.execute(
        """
        INSERT INTO requirements (requirement_text)
        VALUES (?)
        """,
        ("Example requirement",),
    )

    requirement_id = cursor.lastrowid

    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            """
            INSERT INTO tasks
                (task_id, requirement_id, category, title, description)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                "task-invalid",
                requirement_id,
                "invalid-category",
                "Invalid task",
                "This must fail",
            ),
        )


def test_task_routing_relationships(db):
    requirement = db.execute(
        """
        INSERT INTO requirements (requirement_text)
        VALUES (?)
        """,
        ("Develop an online library management system.",),
    )

    agent = db.execute(
        """
        INSERT INTO agents
            (agent_name, category, status)
        VALUES (?, ?, ?)
        """,
        ("Database Agent", "database", "online"),
    )

    task = db.execute(
        """
        INSERT INTO tasks
            (task_id, requirement_id, category, title, description)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            "task-001",
            requirement.lastrowid,
            "database",
            "Design database",
            "Create the database schema.",
        ),
    )

    db.execute(
        """
        INSERT INTO task_routing
            (task_id, agent_id, payload, dispatch_status)
        VALUES (?, ?, ?, ?)
        """,
        (
            task.lastrowid,
            agent.lastrowid,
            '{"task": "Design database"}',
            "pending",
        ),
    )

    result = db.execute(
        """
        SELECT t.task_id, a.agent_name, tr.dispatch_status
        FROM task_routing tr
        JOIN tasks t ON tr.task_id = t.id
        JOIN agents a ON tr.agent_id = a.id
        """
    ).fetchone()

    assert result == ("task-001", "Database Agent", "pending")
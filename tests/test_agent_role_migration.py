
import importlib.util
import sqlite3
from pathlib import Path

DB_DIR = (
    Path(__file__).resolve().parents[1]
    / "worker-agents"
    / "database-agent"
    / "db"
)

spec = importlib.util.spec_from_file_location(
    "migrate_agent_roles",
    DB_DIR / "migrate_agent_roles.py",
)
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


def create_old_database(db_path):
    schema = (DB_DIR / "schema.sql").read_text(encoding="utf-8")

    new_categories = """CHECK (category IN (
        'frontend',
        'backend',
        'database',
        'testing',
        'integration',
        'review',
        'master',
        'scrum_master'
    ))"""

    old_categories = (
        "CHECK (category IN "
        "('frontend', 'backend', 'database', 'testing'))"
    )

    assert new_categories in schema

    start = schema.index("CREATE TABLE IF NOT EXISTS agents")
    end = schema.index(";", start) + 1

    old_schema = (
        schema[:start]
        + schema[start:end].replace(
            new_categories, old_categories
        )
        + schema[end:]
    )

    with sqlite3.connect(db_path) as conn:
        conn.executescript(old_schema)

        conn.execute(
            "INSERT INTO agents (agent_name, category) "
            "VALUES (?, ?)",
            ("agent_esra", "database"),
        )

        conn.execute(
            "INSERT INTO requirements (requirement_text) "
            "VALUES (?)",
            ("Test requirement",),
        )

        conn.execute(
            """
            INSERT INTO tasks
            (task_id, requirement_id, category, title, description)
            VALUES (?, ?, ?, ?, ?)
            """,
            ("T1", 1, "database", "Test", "Test task"),
        )

        conn.execute(
            """
            INSERT INTO task_routing (task_id, agent_id, payload)
            VALUES (?, ?, ?)
            """,
            (1, 1, "{}"),
        )


def test_migration_preserves_existing_data(tmp_path):
    db_path = tmp_path / "old_agents.db"
    create_old_database(db_path)

    migration.migrate_agent_roles(db_path)

    with sqlite3.connect(db_path) as conn:
        agents = conn.execute(
            "SELECT id, agent_name, category FROM agents"
        ).fetchall()

        routing = conn.execute(
            "SELECT task_id, agent_id FROM task_routing"
        ).fetchall()

        assert agents == [(1, "agent_esra", "database")]
        assert routing == [(1, 1)]
        assert conn.execute(
            "PRAGMA foreign_key_check"
        ).fetchall() == []


def test_migration_accepts_new_roles(tmp_path):
    db_path = tmp_path / "roles.db"
    create_old_database(db_path)

    migration.migrate_agent_roles(db_path)

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO agents (agent_name, category) "
            "VALUES (?, ?)",
            ("agent_mahmut", "master"),
        )
        conn.execute(
            "INSERT INTO agents (agent_name, category) "
            "VALUES (?, ?)",
            ("agent_turgay", "scrum_master"),
        )

        categories = {
            row[0]
            for row in conn.execute(
                "SELECT category FROM agents"
            )
        }

        assert "master" in categories
        assert "scrum_master" in categories


def test_migration_is_idempotent(tmp_path):
    db_path = tmp_path / "repeat.db"
    create_old_database(db_path)

    migration.migrate_agent_roles(db_path)
    migration.migrate_agent_roles(db_path)

    with sqlite3.connect(db_path) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM agents"
        ).fetchone()[0]

        assert count == 1

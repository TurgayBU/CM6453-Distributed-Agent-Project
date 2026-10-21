import importlib.util
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB_DIR = ROOT / "worker-agents" / "database-agent" / "db"

spec = importlib.util.spec_from_file_location(
    "migrate_capabilities",
    DB_DIR / "migrate_capabilities.py",
)
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


def test_migration_preserves_existing_agents(tmp_path):
    db_path = tmp_path / "old_agents.db"

    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE agents (
                id INTEGER PRIMARY KEY,
                agent_name TEXT NOT NULL UNIQUE,
                category TEXT NOT NULL,
                status TEXT DEFAULT 'offline',
                model_name TEXT
            )
        """)
        conn.execute("""
            INSERT INTO agents (agent_name, category, model_name)
            VALUES ('Database Agent', 'database', 'llama3.2')
        """)

    migration.migrate_database(db_path)

    with sqlite3.connect(db_path) as conn:
        columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(agents)")
        }

        assert {
            "coding_score",
            "reasoning_score",
            "context_score",
            "evaluated_at",
        }.issubset(columns)

        agent = conn.execute(
            "SELECT agent_name, model_name FROM agents"
        ).fetchone()

        assert agent == ("Database Agent", "llama3.2")


def test_migration_is_idempotent(tmp_path):
    db_path = tmp_path / "agents.db"

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE agents (id INTEGER PRIMARY KEY)"
        )

    migration.migrate_database(db_path)
    migration.migrate_database(db_path)

    with sqlite3.connect(db_path) as conn:
        columns = [
            row[1]
            for row in conn.execute("PRAGMA table_info(agents)")
        ]

        assert columns.count("coding_score") == 1
        assert columns.count("reasoning_score") == 1
        assert columns.count("context_score") == 1
        assert columns.count("evaluated_at") == 1
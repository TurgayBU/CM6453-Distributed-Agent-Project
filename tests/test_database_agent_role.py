
"""Sprint 3 - S3-03: Database Agent Tests.

Tests SQL generation, validation, migrations, queries,
error handling and output artifacts for dependent agents.
"""

import importlib.util
import sys
from pathlib import Path

ROLE_PATH = (
    Path(__file__).resolve().parents[1]
    / "worker-agents"
    / "database-agent"
    / "role.py"
)

spec = importlib.util.spec_from_file_location(
    "database_agent_role", ROLE_PATH
)
role = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = role
spec.loader.exec_module(role)


# ---------------------------------------------------------
# Fake LLM implementations
# ---------------------------------------------------------

class FakeLLM:
    """Returns a valid CREATE TABLE statement."""

    def generate(self, prompt, json_mode=False):
        return """```sql
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL,
    email TEXT UNIQUE
);
```"""


class MigrationLLM:
    """Returns a valid SQLite migration."""

    def generate(self, prompt, json_mode=False):
        return """```sql
ALTER TABLE users ADD COLUMN email TEXT;
```"""


class QueryLLM:
    """Returns a SELECT statement."""

    def generate(self, prompt, json_mode=False):
        return """```sql
SELECT * FROM users;
```"""


# ---------------------------------------------------------
# SQL validation tests
# ---------------------------------------------------------

def test_create_table():
    """Database Agent should accept valid CREATE TABLE SQL."""
    result = role.validate(
        "CREATE TABLE users (id INTEGER PRIMARY KEY);"
    )

    assert result.ok


def test_migration():
    """Database Agent should validate ALTER TABLE with existing schema."""
    context = {
        "files": {
            "database/schema.sql":
                "CREATE TABLE users (id INTEGER PRIMARY KEY);"
        }
    }

    result = role.validate(
        "ALTER TABLE users ADD COLUMN email TEXT;",
        context,
    )

    assert result.ok


def test_select_query():
    """Database Agent should validate SELECT with existing schema."""
    context = {
        "files": {
            "database/schema.sql":
                "CREATE TABLE users (id INTEGER PRIMARY KEY);"
        }
    }

    result = role.validate(
        "SELECT * FROM users;",
        context,
    )

    assert result.ok


def test_invalid_sql():
    """Database Agent should reject invalid SQL."""
    result = role.validate(
        "CREATE TABLE broken ("
    )

    assert not result.ok


# ---------------------------------------------------------
# LLM SQL generation tests
# ---------------------------------------------------------

def test_agent_generates_sql():
    """TaskRunner should generate SQL using Database Agent."""
    common = ROLE_PATH.parents[1] / "common"
    sys.path.insert(0, str(common))

    from task_runner import run_with_retries

    task = {
        "title": "Create users table",
        "description": "Create a SQLite users table",
    }

    context = {
        "requirement": "User management application"
    }

    result = run_with_retries(
        role,
        task,
        context,
        FakeLLM(),
    )

    assert result["status"] == "done"
    assert "CREATE TABLE" in result["files"]["database/schema.sql"]
    assert result["attempts"] == 1


def test_agent_generates_migration():
    """Database Agent should generate and return a migration file."""
    context = {
        "files": {
            "database/schema.sql":
                "CREATE TABLE users (id INTEGER PRIMARY KEY);"
        }
    }

    task = {
        "title": "Add email column",
        "description": "Add email TEXT column to users table",
    }

    result = role.run(
        task,
        context,
        MigrationLLM(),
    )

    assert result["status"] == "done"
    assert result["sql_type"] == "migration"
    assert result["attempts"] == 1
    assert "ALTER TABLE" in result["files"]["database/migration.sql"]
    assert "database/schema.sql" in result["files"]


def test_agent_generates_query():
    """Database Agent should generate and return SQL queries."""
    context = {
        "files": {
            "database/schema.sql":
                "CREATE TABLE users (id INTEGER PRIMARY KEY);"
        }
    }

    task = {
        "title": "Get users",
        "description": "Select all users from the database",
    }

    result = role.run(
        task,
        context,
        QueryLLM(),
    )

    assert result["status"] == "done"
    assert result["sql_type"] == "query"
    assert result["attempts"] == 1
    assert "SELECT" in result["files"]["database/queries.sql"]
    assert "database/schema.sql" in result["files"]


# ---------------------------------------------------------
# Pipeline output: database/schema.sql for the Backend Agent
# ---------------------------------------------------------

class SequenceLLM:
    """Returns the given answers in order and keeps the prompts."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts = []

    def generate(self, prompt, json_mode=False):
        self.prompts.append(prompt)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return f"```sql\n{answer}\n```"


PIPELINE_TASK = {"title": "Veritabanı şeması", "description": "Üye, kitap, ödünç tabloları"}
PIPELINE_CONTEXT = {"requirement": "Online kütüphane sistemi"}


def test_create_and_alter_still_gives_backend_a_schema():
    """CREATE + ALTER used to be saved only as migration.sql; the backend got no schema."""
    result = role.run(PIPELINE_TASK, PIPELINE_CONTEXT, SequenceLLM(
        "CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT);\n"
        "ALTER TABLE books ADD COLUMN author TEXT;"))
    assert result["status"] == "done"
    schema = result["files"]["database/schema.sql"]
    assert "author" in schema and "ALTER" not in schema
    assert "database/migration.sql" not in result["files"]  # first task: nothing to migrate
    assert result["tables"] == ["books"]


def test_no_table_is_rejected_and_retried():
    llm = SequenceLLM("SELECT 1;", "CREATE TABLE IF NOT EXISTS books (id INTEGER PRIMARY KEY);")
    result = role.run(PIPELINE_TASK, PIPELINE_CONTEXT, llm)
    assert result["status"] == "done" and result["attempts"] == 2
    assert "No table was created" in llm.prompts[1]
    assert "first database task" in llm.prompts[0]


def test_schema_can_run_on_every_backend_start():
    """The backend runs schema.sql at every start: without IF NOT EXISTS the second start failed."""
    import sqlite3

    result = role.run(PIPELINE_TASK, PIPELINE_CONTEXT, SequenceLLM(
        "CREATE TABLE members (id INTEGER PRIMARY KEY, email TEXT UNIQUE);\n"
        "CREATE TABLE loans (id INTEGER PRIMARY KEY,"
        " member_id INTEGER REFERENCES members(id));\n"
        "CREATE INDEX idx_loans_member ON loans(member_id);"))
    schema = result["files"]["database/schema.sql"]
    assert schema.count("IF NOT EXISTS") == 3
    conn = sqlite3.connect(":memory:")
    conn.executescript(schema)
    conn.executescript(schema)
    assert result["summary"] == "2 tablo: members, loans"


def test_sample_data_goes_to_seed_file_not_schema():
    """INSERTs in schema.sql would hit UNIQUE constraints on the backend's second start."""
    result = role.run(PIPELINE_TASK, PIPELINE_CONTEXT, SequenceLLM(
        "CREATE TABLE IF NOT EXISTS members (id INTEGER PRIMARY KEY, email TEXT UNIQUE);\n"
        "INSERT INTO members (email) VALUES ('a;b@example.com');"))
    assert "INSERT" not in result["files"]["database/schema.sql"]
    assert result["files"]["database/seed.sql"] == \
        "INSERT INTO members (email) VALUES ('a;b@example.com');"
    assert "1 örnek veri" in result["summary"]


def test_migration_updates_schema_for_later_agents():
    context = {"files": {"database/schema.sql": "CREATE TABLE users (id INTEGER PRIMARY KEY);"}}
    result = role.run({"title": "Add email"}, context, SequenceLLM(
        "ALTER TABLE users ADD COLUMN email TEXT;"))
    assert "email" in result["files"]["database/schema.sql"]
    assert result["files"]["database/migration.sql"].startswith("ALTER TABLE")

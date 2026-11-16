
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

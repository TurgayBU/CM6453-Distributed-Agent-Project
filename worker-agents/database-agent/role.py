
"""Sprint 3 - S3-03: Database Agent Task Execution.

Generates SQLite schema, migration and query SQL using a local LLM.
Validates SQL against an in-memory SQLite database and returns
artifacts for downstream agents through the shared TASK_RESULT protocol.
"""

import inspect
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

CATEGORY = "database"
OUTPUT_FILE = "database/schema.sql"
MIGRATION_FILE = "database/migration.sql"
QUERY_FILE = "database/queries.sql"

ROOT = Path(__file__).resolve().parents[2]
COMMON = ROOT / "worker-agents" / "common"
sys.path.insert(0, str(COMMON))

from codegen import extract_code  # noqa: E402


@dataclass
class Validation:
    ok: bool
    reason: str = ""
    details: dict = field(default_factory=dict)


def get_existing_schema(context: Optional[dict]) -> str:
    context = context or {}
    return (
        (context.get("files") or {}).get(OUTPUT_FILE)
        or context.get("schema")
        or ""
    )


def build_prompt(
    task: dict,
    context: dict,
    previous_error: Optional[str] = None,
) -> str:
    """Build the SQL generation prompt for the local LLM."""
    context = context or {}

    requirement = context.get("requirement", "")
    existing_schema = get_existing_schema(context)

    prompt = f"""
You are the Database Agent in a multi-agent software team.

Your task is to generate valid SQLite SQL code.

Project requirement:
{requirement}

Task title:
{task.get("title", "")}

Task description:
{task.get("description", "")}

Existing database schema:
{existing_schema or "No existing schema provided."}

Rules:
1. Generate valid SQLite SQL.
2. Create tables, migrations or queries as required by the task.
3. Use INTEGER PRIMARY KEY, foreign keys and constraints where appropriate.
4. Use CREATE TABLE IF NOT EXISTS for new tables when appropriate.
5. For migrations, generate only the required schema changes.
6. For queries, generate the requested SQL statements.
7. Do not generate Python code or explanations.
8. Do not use ATTACH, DETACH, VACUUM or load_extension.
9. Do not modify unrelated existing tables.
10. Return exactly one ```sql code block.
"""

    if previous_error:
        prompt += (
            "\nYour previous answer failed validation because:\n"
            f"{previous_error}\n"
            "Fix the SQL and return the complete corrected SQL."
        )

    return prompt


def sql_kind(code: str) -> str:
    """Classify the main operation represented by generated SQL."""
    cleaned = re.sub(r"--[^\n]*", "", code).strip().upper()

    if re.search(r"\bALTER\s+TABLE\b", cleaned):
        return "migration"

    if re.search(
        r"\b(CREATE|DROP)\s+(TABLE|INDEX|VIEW)\b",
        cleaned,
    ):
        return "schema"

    if re.search(
        r"\b(SELECT|INSERT|UPDATE|DELETE|WITH)\b",
        cleaned,
    ):
        return "query"

    return "sql"


def validate(code: str, context: Optional[dict] = None) -> Validation:
    """Validate generated SQL without modifying the project database."""
    if not code or not code.strip():
        return Validation(False, "SQL output is empty")

    context = context or {}
    existing_schema = get_existing_schema(context)

    forbidden = re.search(
        r"\b(ATTACH|DETACH|VACUUM|load_extension)\b",
        code,
        re.IGNORECASE,
    )
    if forbidden:
        return Validation(
            False,
            "Disallowed SQLite operation",
        )

    if not sqlite3.complete_statement(code.strip() + "\n"):
        return Validation(
            False,
            "Incomplete SQL statement",
        )

    try:
        with sqlite3.connect(":memory:") as conn:
            conn.execute("PRAGMA foreign_keys = ON")

            # Load the existing schema into temporary memory.
            if existing_schema:
                conn.executescript(existing_schema)

            # Validate generated SQL in the temporary database.
            conn.executescript(code)

            fk_errors = conn.execute(
                "PRAGMA foreign_key_check"
            ).fetchall()

            if fk_errors:
                return Validation(
                    False,
                    "Foreign key validation failed",
                )

    except sqlite3.Error as exc:
        return Validation(
            False,
            f"SQLite error: {exc}",
        )

    tables = re.findall(
        r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"
        r'["`[]?(\w+)',
        code,
        re.IGNORECASE,
    )

    return Validation(
        True,
        details={
            "tables": tables,
            "sql_type": sql_kind(code),
            "summary": "SQL validated successfully",
        },
    )


def run(
    task: dict,
    context: dict,
    llm: Any,
    max_attempts: int = 3,
) -> dict:
    """Generate, validate and return SQL artifacts for other agents."""
    context = context or {}
    existing_schema = get_existing_schema(context)
    previous_error = None

    for attempt in range(1, max_attempts + 1):
        try:
            prompt = build_prompt(
                task,
                context,
                previous_error,
            )

            params = inspect.signature(
                llm.generate
            ).parameters

            if "json_mode" in params:
                raw = llm.generate(
                    prompt,
                    json_mode=False,
                )
            else:
                raw = llm.generate(prompt)

            sql = extract_code(raw, language="sql")

        except Exception as exc:
            return {
                "status": "failed",
                "files": {},
                "attempts": attempt,
                "summary": "",
                "error": f"LLM call failed: {exc}",
            }

        result = validate(sql, context)

        if result.ok:
            operation = result.details["sql_type"]
            files = {}

            if operation == "migration":
                # Keep the original schema and migration separately.
                files[MIGRATION_FILE] = sql.strip()

                if existing_schema:
                    files[OUTPUT_FILE] = existing_schema.strip()

            elif operation == "query":
                files[QUERY_FILE] = sql.strip()

                if existing_schema:
                    files[OUTPUT_FILE] = existing_schema.strip()

            else:
                # New schema: combine with previous schema.
                combined = (
                    existing_schema.rstrip()
                    + "\n\n"
                    + sql.strip()
                    if existing_schema
                    else sql.strip()
                )
                files[OUTPUT_FILE] = combined

            return {
                "status": "done",
                "files": files,
                "attempts": attempt,
                "summary": result.details["summary"],
                "sql_type": operation,
                "tables": result.details["tables"],
                "error": "",
            }

        previous_error = result.reason

    return {
        "status": "failed",
        "files": {},
        "attempts": max_attempts,
        "summary": "",
        "error": (
            f"SQL validation failed: {previous_error}"
        ),
    }

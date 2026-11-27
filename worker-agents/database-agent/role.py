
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
SEED_FILE = "database/seed.sql"

ROOT = Path(__file__).resolve().parents[2]
COMMON = ROOT / "worker-agents" / "common"
sys.path.insert(0, str(COMMON))

from codegen import extract_code  # noqa: E402
import plan_parts  # noqa: E402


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
4. Always write CREATE TABLE IF NOT EXISTS (and CREATE INDEX IF NOT EXISTS): the backend runs this schema every time it starts.
5. For migrations, generate only the required schema changes.
6. For queries, generate the requested SQL statements.
7. Do not generate Python code or explanations.
8. Do not use ATTACH, DETACH, VACUUM or load_extension.
9. Do not modify unrelated existing tables.
10. Do not add sample INSERT data unless the task asks for it.
11. Return exactly one ```sql code block.
"""
    if not existing_schema:
        prompt += (
            "\nThis is the first database task of the project: create every table "
            "the requirement needs with CREATE TABLE IF NOT EXISTS. The backend agent "
            "will build its API on these tables.\n"
        )

    spec = "\n".join(plan_parts.spec_block(context, "database"))
    if spec:
        prompt += "\n" + spec + "\n"
    plan_tables = plan_parts.tables_text(context)
    if plan_tables:
        # Parça parça yapım: Master'ın planı tabloları ve alanları belirledi; bütün parçalar
        # bu tablolar üzerinde çalışacak, o yüzden şema bir kez ve eksiksiz kurulur
        prompt += (
            "\nThe project plan defines these tables and columns. Create exactly these tables "
            "(add id INTEGER PRIMARY KEY AUTOINCREMENT and, if useful, created_at; keep the "
            "table and column names exactly as written):\n" + plan_tables + "\n"
        )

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


_CREATE_RE = re.compile(
    r"^(\s*CREATE\s+(?:TEMP\s+|TEMPORARY\s+)?(?:UNIQUE\s+)?(?:TABLE|INDEX|VIEW|TRIGGER)\s+)"
    r"(?!IF\s+NOT\s+EXISTS)",
    re.IGNORECASE,
)
_DML_RE = re.compile(r"^\s*(INSERT|UPDATE|DELETE|REPLACE)\b", re.IGNORECASE)


def split_statements(sql: str) -> list:
    """SQL metnini tek tek ifadelere ayırır (metin içindeki ';' bölmez)."""
    statements, buffer = [], ""
    for piece in sql.split(";"):
        buffer += piece + ";"
        if sqlite3.complete_statement(buffer):
            stmt = buffer.strip()
            if stmt.strip(";").strip() and not all(
                    ln.strip().startswith("--") or not ln.strip()
                    for ln in stmt.strip(";").splitlines()):
                statements.append(stmt)
            buffer = ""
    return statements


def final_schema(conn: sqlite3.Connection) -> tuple:
    """Uygulanmış SQL'den sonraki son şema ve tablo adları.

    sqlite_master, ALTER TABLE değişikliklerini CREATE ifadesine işler; bu yüzden
    backend'e giden schema.sql her zaman son hâli tek parça CREATE'lerle verir.
    Her ifadeye IF NOT EXISTS eklenir: backend şemayı her açılışta çalıştırır."""
    rows = conn.execute(
        "SELECT type, name, sql FROM sqlite_master "
        "WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY rowid"
    ).fetchall()
    statements = [_CREATE_RE.sub(r"\1IF NOT EXISTS ", sql.strip()) + ";" for _, _, sql in rows]
    tables = [name for kind, name, _ in rows if kind == "table"]
    return "\n\n".join(statements), tables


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

            schema, all_tables = final_schema(conn)

    except sqlite3.Error as exc:
        return Validation(
            False,
            f"SQLite error: {exc}",
        )

    if not all_tables:
        return Validation(
            False,
            "No table was created: the backend needs a schema, "
            "write CREATE TABLE IF NOT EXISTS statements",
        )

    # Backend şemayı her açılışta çalıştırır: iki kez çalışabilmeli.
    try:
        with sqlite3.connect(":memory:") as conn:
            conn.executescript(schema)
            conn.executescript(schema)
    except sqlite3.Error as exc:
        return Validation(
            False,
            f"Final schema cannot be run twice: {exc}",
        )

    planned = list(plan_parts.resources(context))
    lowered = {t.lower() for t in all_tables}
    missing = [t for t in planned if t.lower() not in lowered]
    if missing:
        return Validation(
            False,
            "The plan's tables are missing: " + ", ".join(missing)
            + ". Create them with exactly these names",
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
            "all_tables": all_tables,
            "schema": schema,
            "sql_type": sql_kind(code),
            "summary": f"{len(all_tables)} tablo: {', '.join(all_tables)}",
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
            # schema.sql her zaman son şema: backend'in tek girdisi
            files = {OUTPUT_FILE: result.details["schema"]}
            extras = []

            if operation == "migration" and existing_schema:
                files[MIGRATION_FILE] = sql.strip()
                extras.append("migration")
            elif operation == "query":
                files[QUERY_FILE] = sql.strip()
                extras.append("sorgular")

            if operation != "query":
                seeds = [st for st in split_statements(sql) if _DML_RE.match(st)]
                if seeds:
                    files[SEED_FILE] = "\n".join(seeds)
                    extras.append(f"{len(seeds)} örnek veri")

            summary = result.details["summary"]
            if extras:
                summary += " · " + ", ".join(extras)

            return {
                "status": "done",
                "files": files,
                "attempts": attempt,
                "summary": summary,
                "sql_type": operation,
                "tables": result.details["all_tables"],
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

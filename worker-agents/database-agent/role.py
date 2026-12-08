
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


# ---------------------------------------------------------------- örnek veri (seed)
SAMPLE_ATTEMPTS = 2
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?$")
_INSERT_RE = re.compile(r"^\s*INSERT\s+INTO\s+[\"`]?(\w+)", re.IGNORECASE)


def _contract(context: Optional[dict]) -> dict:
    plan = (context or {}).get("plan") or {}
    return plan.get("contract") or {} if isinstance(plan, dict) else {}


def sample_prompt(context: dict, schema: str, previous_error: Optional[str] = None,
                  previous: str = "") -> str:
    """Uygulama boş açılmasın: modelden gerçekçi örnek kayıtlar istenir (kitap adları, kişiler...)."""
    c = _contract(context)
    lines = [
        "Write realistic sample data so that this application does not start empty.",
        "",
        "Requirement: " + str(context.get("requirement") or c.get("requirement") or ""),
        "",
        "Schema:", "```sql", schema.strip(), "```",
        "",
        "Fields (use these exact names):",
    ]
    for ent in c.get("entities") or []:
        parts = []
        for f in ent.get("fields") or []:
            desc = f["type"]
            if f.get("required"):
                desc += ", required"
            if f.get("max_length"):
                desc += f", at most {f['max_length']} characters"
            if f.get("references"):
                desc += f", id of a row in {f['references']}"
            parts.append(f"{f['name']} ({desc})")
        lines.append(f"- {ent['name']}: " + "; ".join(parts))
    rules = [e["when"] for e in c.get("errors") or [] if e.get("status") == 409 and e.get("when")]
    if rules:
        lines += ["", "Business rules the data must respect:", *[f"- {r}" for r in rules]]
    lines += [
        "",
        "Rules:",
        "1. 4 to 6 rows per table with realistic, varied values that fit the requirement (real-looking titles, "
        "names, e-mails, dates); no placeholders like 'Test 1'.",
        "2. Give every row an explicit id starting at 1; insert referenced tables first and use only ids that exist.",
        "3. Do not set created_at. Dates as YYYY-MM-DD, date-times as YYYY-MM-DD HH:MM, booleans as 0 or 1.",
        "4. Only INSERT INTO statements, one row per statement.",
        "Reply with exactly one ```sql code block.",
    ]
    if previous_error:
        lines += ["", "Your previous answer:", "```sql", previous.strip()[:4000], "```",
                  f"It was rejected because: {previous_error}", "Fix only this problem and return all INSERTs again."]
    return "\n".join(lines)


def check_samples(sql: str, schema: str, context: dict) -> Validation:
    """Örnek veriler şemaya ve sözleşmedeki alan kurallarına uyuyor mu (geçici bellek veritabanında)."""
    statements = [st for st in split_statements(sql) if st.strip()]
    if not statements:
        return Validation(False, "no INSERT statements")
    c = _contract(context)
    entities = {e["name"]: e for e in c.get("entities") or []}
    for st in statements:
        m = _INSERT_RE.match(st)
        if not m:
            return Validation(False, f"only INSERT INTO statements are allowed: {st.strip()[:60]}")
        if entities and m.group(1) not in entities:
            return Validation(False, f"table {m.group(1)} does not exist; tables: {', '.join(entities)}")
    try:
        with sqlite3.connect(":memory:") as conn:
            conn.executescript(schema)
            # bağlantılar aşağıda satır satır denetlenir: modele hangi kaydın neyi aradığı söylenir
            conn.execute("PRAGMA foreign_keys = OFF")
            for st in statements:
                try:
                    conn.execute(st)
                except sqlite3.Error as exc:
                    return Validation(False, f"{exc} in: {st.strip()[:120]}")
            counts = {}
            for name, ent in entities.items():
                rows = conn.execute(f'SELECT * FROM "{name}"').fetchall()
                cols = [d[0] for d in conn.execute(f'SELECT * FROM "{name}" LIMIT 0').description]
                counts[name] = len(rows)
                if not rows:
                    return Validation(False, f"table {name} has no rows")
                for row in rows:
                    rec = dict(zip(cols, row))
                    for f in ent.get("fields") or []:
                        v = rec.get(f["name"])
                        label = f"{name}.{f['name']} (id {rec.get('id')})"
                        if v is None or (isinstance(v, str) and not v.strip()):
                            if f.get("required"):
                                return Validation(False, f"{label} is required but empty")
                            continue
                        if f.get("max_length") and isinstance(v, str) and len(v) > int(f["max_length"]):
                            return Validation(False, f"{label} is longer than {f['max_length']} characters")
                        t = f["type"]
                        if t == "INTEGER" and not isinstance(v, int):
                            return Validation(False, f"{label} must be an integer, got {v!r}")
                        if t == "REAL" and not isinstance(v, (int, float)):
                            return Validation(False, f"{label} must be a number, got {v!r}")
                        if t == "BOOLEAN" and v not in (0, 1):
                            return Validation(False, f"{label} must be 0 or 1, got {v!r}")
                        if t == "DATE" and not _DATE_RE.match(str(v)):
                            return Validation(False, f"{label} must be YYYY-MM-DD, got {v!r}")
                        if t == "DATETIME" and not _DATETIME_RE.match(str(v)):
                            return Validation(False, f"{label} must be YYYY-MM-DD HH:MM, got {v!r}")
                        if f.get("references") and not conn.execute(
                                f'SELECT 1 FROM "{f["references"]}" WHERE id = ?', (v,)).fetchone():
                            return Validation(False, f"{label} refers to a missing {f['references']} row {v}")
            if conn.execute("PRAGMA foreign_key_check").fetchall():
                return Validation(False, "a row refers to an id that does not exist")
    except sqlite3.Error as exc:
        return Validation(False, f"SQLite error: {exc}")
    return Validation(True, details={"rows": sum(counts.values()), "counts": counts})


def sample_data(context: dict, schema: str, llm: Any) -> tuple:
    """(seed.sql ya da None, not). Başarısız olursa yapım sürer: uygulama yalnızca boş açılır."""
    error, previous = None, ""
    for _ in range(SAMPLE_ATTEMPTS):
        try:
            params = inspect.signature(llm.generate).parameters
            prompt = sample_prompt(context, schema, error, previous)
            raw = llm.generate(prompt, json_mode=False) if "json_mode" in params else llm.generate(prompt)
        except Exception as exc:  # noqa: BLE001
            return None, f"örnek veri yazılamadı ({exc})"
        previous = extract_code(raw, language="sql")
        check = check_samples(previous, schema, context)
        if check.ok:
            seeds = [st.strip().rstrip(";") + ";" for st in split_statements(previous) if st.strip()]
            return "\n".join(seeds) + "\n", f"{check.details['rows']} örnek kayıt"
        error = check.reason
    return None, f"örnek veri eklenmedi ({error})"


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

            if plan_parts.tables_text(context) and operation == "schema" and not context.get("no_sample_data"):
                seed, note = sample_data(context, result.details["schema"], llm)
                files.pop(SEED_FILE, None)
                if seed:
                    files[SEED_FILE] = seed
                extras.append(note)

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

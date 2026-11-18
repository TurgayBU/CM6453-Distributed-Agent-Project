
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = BASE_DIR / "agents.db"

CATEGORIES = (
    "frontend",
    "backend",
    "database",
    "testing",
    "integration",
    "master",
    "scrum_master",
)


def migrate_agent_roles(db_path=DATABASE_PATH):
    """Extend agent categories without losing existing records."""

    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")

        row = conn.execute(
            "SELECT sql FROM sqlite_master "
            "WHERE type = 'table' AND name = 'agents'"
        ).fetchone()

        if row is None:
            raise RuntimeError("Agents table does not exist.")

        current_schema = row[0]

        # Skip migration if the new roles are already supported.
        if "'master'" in current_schema and "'scrum_master'" in current_schema:
            print("Agent roles already supported.")
            return

        # Recreate the table using the updated schema.
        schema = (BASE_DIR / "schema.sql").read_text(
            encoding="utf-8"
        )

        start = schema.index("CREATE TABLE IF NOT EXISTS agents")
        end = schema.index(";", start) + 1

        create_sql = schema[start:end].replace(
            "CREATE TABLE IF NOT EXISTS agents",
            "CREATE TABLE agents_new",
            1,
        )

        columns = [
            row[1]
            for row in conn.execute("PRAGMA table_info(agents)")
        ]

        # Verify the target schema can preserve all existing columns.
        with sqlite3.connect(":memory:") as check_conn:
            check_conn.execute(create_sql)
            target_columns = {
                row[1]
                for row in check_conn.execute(
                    "PRAGMA table_info(agents_new)"
                )
            }

        if not set(columns).issubset(target_columns):
            raise RuntimeError(
                "Target schema is missing existing columns."
            )

        # Disable FK enforcement before starting the transaction.
        conn.execute("PRAGMA foreign_keys = OFF")

        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(create_sql)

            column_names = ", ".join(
                f'"{column}"' for column in columns
            )

            conn.execute(
                f"INSERT INTO agents_new ({column_names}) "
                f"SELECT {column_names} FROM agents"
            )

            conn.execute("DROP TABLE agents")
            conn.execute(
                "ALTER TABLE agents_new RENAME TO agents"
            )

            violations = conn.execute(
                "PRAGMA foreign_key_check"
            ).fetchall()

            if violations:
                raise RuntimeError(
                    f"Foreign key violations: {violations}"
                )

            conn.commit()

        except Exception:
            conn.rollback()
            raise

        finally:
            conn.execute("PRAGMA foreign_keys = ON")

    print("Agent role migration completed successfully!")


if __name__ == "__main__":
    migrate_agent_roles()

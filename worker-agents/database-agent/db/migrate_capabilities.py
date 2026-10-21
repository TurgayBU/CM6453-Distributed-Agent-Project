import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = BASE_DIR / "agents.db"

NEW_COLUMNS = {
    "coding_score": "INTEGER CHECK (coding_score BETWEEN 0 AND 100)",
    "reasoning_score": "INTEGER CHECK (reasoning_score BETWEEN 0 AND 100)",
    "context_score": "INTEGER CHECK (context_score BETWEEN 0 AND 100)",
    "evaluated_at": "TIMESTAMP",
}


def migrate_database(db_path=DATABASE_PATH):
    """Add capability columns without deleting existing agent records."""

    with sqlite3.connect(db_path) as conn:
        existing_columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(agents)")
        }

        if not existing_columns:
            raise RuntimeError(
                "Agents table not found. Initialize database first."
            )

        for column, definition in NEW_COLUMNS.items():
            if column not in existing_columns:
                conn.execute(
                    f"ALTER TABLE agents ADD COLUMN {column} {definition}"
                )
                print(f"Added column: {column}")
            else:
                print(f"Already exists: {column}")

    print("Capability migration completed successfully!")


if __name__ == "__main__":
    migrate_database()
import sqlite3
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
SCHEMA_PATH = BASE_DIR / "schema.sql"
DATABASE_PATH = BASE_DIR / "agents.db"


def initialize_database():
    """Create the SQLite database using schema.sql."""

    with sqlite3.connect(DATABASE_PATH) as connection:
        connection.execute("PRAGMA foreign_keys = ON")

        with open(SCHEMA_PATH, "r", encoding="utf-8") as schema_file:
            connection.executescript(schema_file.read())

    print(f"Database initialized successfully: {DATABASE_PATH}")


if __name__ == "__main__":
    initialize_database()
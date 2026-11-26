"""S3-07 migration: task_results ve task_dependencies tablolarını mevcut
veritabanını bozmadan ekler.

- Tablolar yoksa schema.sql'deki tanımla oluşturulur (CREATE TABLE IF NOT EXISTS).
- task_results daha önce eski bir sürümle oluşturulduysa eksik sütunlar
  ALTER TABLE ile eklenir; mevcut kayıtlar silinmez.

Kullanım (proje kökünde):
    python worker-agents/database-agent/db/migrate_task_results.py
"""
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = BASE_DIR / "agents.db"
SCHEMA_PATH = BASE_DIR / "schema.sql"

# Sonradan eklenen task_results sütunları (eski sürümde olmayabilir)
NEW_RESULT_COLUMNS = {
    "attempts": "INTEGER CHECK (attempts IS NULL OR attempts >= 1)",
    "summary": "TEXT",
    "file_path": "TEXT",
    "started_at": "TIMESTAMP",
    "finished_at": "TIMESTAMP",
    "duration_seconds": "REAL CHECK (duration_seconds IS NULL OR duration_seconds >= 0)",
    "details": "TEXT",  # S4-03: TASK_RESULT.details (JSON), ör. testing için test sayıları
}


def _columns(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def migrate_database(db_path=DATABASE_PATH, verbose=True):
    """Yeni tabloları ve eksik sütunları ekler. Döndürür: eklenenlerin listesi."""
    added = []
    with sqlite3.connect(db_path) as conn:
        if not _columns(conn, "tasks"):
            raise RuntimeError("tasks tablosu bulunamadı. Önce init_db.py çalıştırın.")

        before = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        # Şemadaki her şey IF NOT EXISTS; var olan tablo ve kayıtlara dokunulmaz.
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        after = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        added += [f"tablo: {t}" for t in sorted(after - before)]

        existing = _columns(conn, "task_results")
        for column, definition in NEW_RESULT_COLUMNS.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE task_results ADD COLUMN {column} {definition}")
                added.append(f"sütun: task_results.{column}")

    if verbose:
        for item in added:
            print(f"Eklendi -> {item}")
        print("S3-07 migration tamamlandı." if added else "Veritabanı zaten güncel.")
    return added


if __name__ == "__main__":
    migrate_database()

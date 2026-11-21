"""S4-02 migration: agents ve tasks tablolarının category kısıtına 'integration' ekler.

SQLite'ta CHECK kısıtı ALTER TABLE ile değiştirilemez. Bu yüzden tablo schema.sql'deki
yeni tanımla yeniden oluşturulur ve kayıtlar (id'leriyle birlikte) kopyalanır
(sqlite.org, "Making Other Kinds Of Table Schema Changes"). Diğer tablolardaki yabancı
anahtarlar (task_routing, task_results, task_dependencies) aynı id'leri gösterdiği için
bozulmaz; işlem tek transaction'dadır, hata olursa hiçbir şey değişmez.

Kısıt zaten 'integration' içeriyorsa hiçbir şey yapılmaz; tekrar çalıştırmak güvenlidir.
start.py mevcut veritabanında bunu otomatik çalıştırır.

Kullanım (proje kökünde):
    python worker-agents/database-agent/db/migrate_integration.py
"""
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = BASE_DIR / "agents.db"
SCHEMA_PATH = BASE_DIR / "schema.sql"
TABLES = ("agents", "tasks")


def _table_sql(conn, table):
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
                       (table,)).fetchone()
    return row[0] if row else None


def _create_statement(schema, table):
    """schema.sql'deki CREATE TABLE ifadesi, tablo adı <table>_new olarak."""
    marker = f"CREATE TABLE IF NOT EXISTS {table} ("
    start = schema.index(marker)
    end = schema.index(";", start) + 1
    return schema[start:end].replace(marker, f"CREATE TABLE {table}_new (", 1)


def _columns(conn, table):
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def migrate_integration(db_path=DATABASE_PATH, verbose=True):
    """Gereken tabloları yeniden oluşturur. Döndürür: güncellenen tablo adları."""
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    with sqlite3.connect(db_path) as conn:
        todo = [t for t in TABLES
                if (sql := _table_sql(conn, t)) is not None and "'integration'" not in sql]
        if not todo:
            if verbose:
                print("Veritabanı zaten 'integration' kategorisini destekliyor.")
            return []

        # Yabancı anahtar kontrolü transaction dışında kapatılmalı; açıkken DROP TABLE
        # bağlı kayıtları (ON DELETE CASCADE) silerdi.
        conn.execute("PRAGMA foreign_keys = OFF")
        try:
            conn.execute("BEGIN IMMEDIATE")
            for table in todo:
                create = _create_statement(schema, table)
                columns = _columns(conn, table)
                conn.execute(create)
                target = set(_columns(conn, f"{table}_new"))
                if not set(columns) <= target:
                    raise RuntimeError(f"{table}: yeni şemada olmayan sütunlar var: "
                                       f"{sorted(set(columns) - target)}")
                names = ", ".join(f'"{c}"' for c in columns)
                conn.execute(f"INSERT INTO {table}_new ({names}) SELECT {names} FROM {table}")
                conn.execute(f"DROP TABLE {table}")
                conn.execute(f"ALTER TABLE {table}_new RENAME TO {table}")
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(f"Yabancı anahtar hatası: {violations[:5]}")
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.execute("PRAGMA foreign_keys = ON")

    if verbose:
        print(f"S4-02 migration tamamlandı: {', '.join(todo)} tablosu 'integration' kabul ediyor.")
    return todo


if __name__ == "__main__":
    migrate_integration()

"""S4-04 migration: agents tablosunun category kısıtına 'review' ekler ve code_reviews
tablosunu oluşturur.

CHECK kısıtı ALTER TABLE ile değiştirilemediği için agents tablosu schema.sql'deki yeni
tanımla yeniden oluşturulur; yöntem S4-02 migration'ıyla aynıdır (migrate_integration.py).
Kısıt zaten 'review' içeriyorsa tablo yeniden oluşturulmaz; tekrar çalıştırmak güvenlidir.
start.py mevcut veritabanında bunu otomatik çalıştırır.

Kullanım (proje kökünde):
    python worker-agents/database-agent/db/migrate_review.py
"""
import re
import sqlite3
from pathlib import Path

from migrate_integration import _columns, _create_statement, _table_sql

BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = BASE_DIR / "agents.db"
SCHEMA_PATH = BASE_DIR / "schema.sql"


def review_table_sql(schema: str = None) -> str:
    """schema.sql'deki code_reviews tablosu ve indeksi (tek kaynak schema.sql)."""
    schema = schema if schema is not None else SCHEMA_PATH.read_text(encoding="utf-8")
    start = schema.index("CREATE TABLE IF NOT EXISTS code_reviews (")
    end = schema.index(";", start) + 1
    index = re.search(r"CREATE INDEX IF NOT EXISTS idx_code_reviews_task[^;]*;", schema)
    return schema[start:end] + "\n" + (index.group(0) if index else "")


def ensure_review_table(conn) -> None:
    """code_reviews tablosu yoksa oluşturur (agents kısıtına dokunmaz)."""
    conn.executescript(review_table_sql())


def migrate_review(db_path=DATABASE_PATH, verbose=True):
    """Gerekiyorsa agents tablosunu yeniden oluşturur ve code_reviews'u ekler.
    Döndürür: yeniden oluşturulan tablo adları."""
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    rebuilt = []
    with sqlite3.connect(db_path) as conn:
        sql = _table_sql(conn, "agents")
        if sql is not None and "'review'" not in sql:
            # Yabancı anahtar kontrolü transaction dışında kapatılmalı; açıkken DROP TABLE
            # bağlı kayıtları (ON DELETE CASCADE) silerdi.
            conn.execute("PRAGMA foreign_keys = OFF")
            try:
                conn.execute("BEGIN IMMEDIATE")
                columns = _columns(conn, "agents")
                conn.execute(_create_statement(schema, "agents"))
                target = set(_columns(conn, "agents_new"))
                if not set(columns) <= target:
                    raise RuntimeError(f"agents: yeni şemada olmayan sütunlar var: "
                                       f"{sorted(set(columns) - target)}")
                names = ", ".join(f'"{c}"' for c in columns)
                conn.execute(f"INSERT INTO agents_new ({names}) SELECT {names} FROM agents")
                conn.execute("DROP TABLE agents")
                conn.execute("ALTER TABLE agents_new RENAME TO agents")
                violations = conn.execute("PRAGMA foreign_key_check").fetchall()
                if violations:
                    raise RuntimeError(f"Yabancı anahtar hatası: {violations[:5]}")
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.execute("PRAGMA foreign_keys = ON")
            rebuilt.append("agents")
        if _table_sql(conn, "tasks") is not None:
            conn.executescript(review_table_sql(schema))

    if verbose:
        if rebuilt:
            print("S4-04 migration tamamlandı: agents tablosu 'review' kabul ediyor, "
                  "code_reviews tablosu hazır.")
        else:
            print("Veritabanı zaten 'review' kategorisini destekliyor; code_reviews tablosu hazır.")
    return rebuilt


if __name__ == "__main__":
    migrate_review()

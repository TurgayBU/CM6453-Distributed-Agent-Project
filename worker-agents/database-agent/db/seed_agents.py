"""
Ajan kayıtlarını oluşturur (S2-05 demo/kurulum yardımcısı).

import_model_scores.py yalnızca var olan ajanları günceller; bu script boş bir
veritabanında ajan satırlarını (ad + kategori) ekler. Var olan kayıtlara
dokunmaz, tekrar çalıştırmak güvenlidir.

Sıra:  python init_db.py  ->  python seed_agents.py  ->  python import_model_scores.py
"""
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = BASE_DIR / "agents.db"

# Ajan -> kategori (web/js/mock-data.js ve import_model_scores.py ile uyumlu)
AGENTS = {
    "agent_melisa": "frontend",
    "agent_merve": "backend",
    "agent_esra": "database",
    "agent_okan": "testing",
    "agent_ilayda": "integration",   # S4-02
    "agent_melisa_review": "review",  # S4-04
    "agent_mahmut": "master",
}


def seed_agents(conn) -> int:
    """Eksik ajanları ekler, eklenen kayıt sayısını döndürür."""
    added = 0
    for name, category in AGENTS.items():
        cur = conn.execute(
            "INSERT OR IGNORE INTO agents (agent_name, category) VALUES (?, ?)",
            (name, category),
        )
        added += cur.rowcount
    conn.commit()
    return added


if __name__ == "__main__":
    with sqlite3.connect(DATABASE_PATH) as connection:
        print(f"{seed_agents(connection)} ajan eklendi: {DATABASE_PATH}")

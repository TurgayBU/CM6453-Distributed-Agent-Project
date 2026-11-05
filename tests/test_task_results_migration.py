"""S3-07: migrate_task_results.py mevcut veritabanını bozmadan günceller."""
import importlib.util
import sqlite3
import subprocess
import sys
from pathlib import Path

DB_DIR = Path(__file__).resolve().parent.parent / "worker-agents" / "database-agent" / "db"
spec = importlib.util.spec_from_file_location("migrate_task_results",
                                              DB_DIR / "migrate_task_results.py")
mig = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mig)

# Sprint 2 şeması (S3-07 öncesi) + ilk S3-07 sürümündeki eksik task_results tablosu
ESKI_SEMA = """
CREATE TABLE requirements (id INTEGER PRIMARY KEY AUTOINCREMENT, requirement_text TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE agents (id INTEGER PRIMARY KEY AUTOINCREMENT, agent_name TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'offline', model_name TEXT,
    coding_score INTEGER, reasoning_score INTEGER, context_score INTEGER, evaluated_at TIMESTAMP);
CREATE TABLE tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL UNIQUE,
    requirement_id INTEGER NOT NULL, category TEXT NOT NULL, title TEXT NOT NULL,
    description TEXT NOT NULL, requirements_json TEXT, priority INTEGER DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending', created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE task_routing (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL,
    agent_id INTEGER NOT NULL, payload TEXT NOT NULL, dispatch_status TEXT NOT NULL DEFAULT 'pending',
    sent_at TIMESTAMP, error_message TEXT);
"""


def _eski_db(path, eski_sonuc_tablosu=False):
    with sqlite3.connect(path) as c:
        c.executescript(ESKI_SEMA)
        c.execute("INSERT INTO agents (agent_name, category) VALUES ('agent_merve', 'backend')")
        c.execute("INSERT INTO requirements (requirement_text) VALUES ('Kütüphane')")
        c.execute("INSERT INTO tasks (task_id, requirement_id, category, title, description) "
                  "VALUES ('t-1', 1, 'backend', 'API', 'x')")
        if eski_sonuc_tablosu:
            c.execute("""CREATE TABLE task_results (id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL, agent_id INTEGER NOT NULL, model_name TEXT,
                result_status TEXT NOT NULL, output TEXT, error_message TEXT,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
            c.execute("INSERT INTO task_results (task_id, agent_id, result_status, output) "
                      "VALUES (1, 1, 'done', 'eski kod')")


def test_yeni_tablolar_eklenir_kayitlar_korunur(tmp_path):
    db = tmp_path / "agents.db"
    _eski_db(db)
    eklenen = mig.migrate_database(db, verbose=False)
    assert "tablo: task_results" in eklenen and "tablo: task_dependencies" in eklenen
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT agent_name FROM agents").fetchall() == [("agent_merve",)]
        assert c.execute("SELECT task_id FROM tasks").fetchall() == [("t-1",)]
        assert {"file_path", "duration_seconds"} <= mig._columns(c, "task_results")


def test_eski_task_results_tablosuna_sutunlar_eklenir(tmp_path):
    db = tmp_path / "agents.db"
    _eski_db(db, eski_sonuc_tablosu=True)
    eklenen = mig.migrate_database(db, verbose=False)
    assert "sütun: task_results.file_path" in eklenen
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT output FROM task_results").fetchall() == [("eski kod",)]
        assert set(mig.NEW_RESULT_COLUMNS) <= mig._columns(c, "task_results")


def test_ikinci_kez_calistirmak_bir_sey_degistirmez(tmp_path):
    db = tmp_path / "agents.db"
    _eski_db(db)
    mig.migrate_database(db, verbose=False)
    assert mig.migrate_database(db, verbose=False) == []


def test_komut_satirindan_calisir(tmp_path):
    db = tmp_path / "agents.db"
    _eski_db(db)
    kod = (f"import sys; sys.path.insert(0, r'{DB_DIR}'); import migrate_task_results as m; "
           f"m.migrate_database(r'{db}')")
    out = subprocess.run([sys.executable, "-c", kod], capture_output=True, text=True, check=True).stdout
    assert "migration tamamlandı" in out

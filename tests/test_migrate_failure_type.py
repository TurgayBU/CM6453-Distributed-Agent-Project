import sqlite3
from pathlib import Path

from migrate_failure_type import add_failure_type

SCHEMA = (Path(__file__).resolve().parent.parent
          / "worker-agents" / "database-agent" / "db" / "schema.sql")


def kolonlar(conn, tablo):
    return [r[1] for r in conn.execute(f"PRAGMA table_info({tablo})")]


def test_sutun_eklenir_ve_tekrar_calisir():
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    add_failure_type(conn)
    add_failure_type(conn)  # ikinci çalıştırma hata vermemeli
    assert "failure_type" in kolonlar(conn, "task_routing")
    assert "failure_type" in kolonlar(conn, "task_results")
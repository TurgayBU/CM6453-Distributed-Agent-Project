import sqlite3
from pathlib import Path

import pytest

from db_writer import DBWriteError, save_run
from dispatcher import dispatch

SCHEMA = (
    Path(__file__).resolve().parent.parent
    / "worker-agents" / "database-agent" / "db" / "schema.sql"
)

TASKS = [
    {"category": "frontend", "title": "Arayüz", "description": "x", "priority": 1},
    {"category": "backend", "title": "API", "description": "x", "priority": 2},
    {"category": "database", "title": "Şema", "description": "x", "priority": 3},
    {"category": "testing", "title": "Testler", "description": "x", "priority": 4},
]


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text(encoding="utf-8"))
    yield c
    c.close()


def sayi(conn, tablo):
    return conn.execute(f"SELECT COUNT(*) FROM {tablo}").fetchone()[0]


def test_kayitlar_olusur_ve_tutarli(conn):
    routes = dispatch(TASKS)
    save_run(conn, "Kütüphane sistemi", TASKS, routes)
    assert sayi(conn, "requirements") == 1
    assert sayi(conn, "tasks") == 4
    assert sayi(conn, "task_routing") == 4
    rows = conn.execute(
        """SELECT t.category, a.category, tr.dispatch_status
           FROM task_routing tr
           JOIN tasks t ON tr.task_id = t.id
           JOIN agents a ON tr.agent_id = a.id"""
    ).fetchall()
    assert len(rows) == 4
    assert all(g == a and s == "sent" for g, a, s in rows)


def test_gonderim_hatasi_failed_olarak_kaydedilir(conn):
    def bozuk_send(agent, payload):
        raise ConnectionError("ajan kapalı")

    routes = dispatch(TASKS, send=bozuk_send)
    save_run(conn, "Kütüphane sistemi", TASKS, routes)
    durumlar = conn.execute(
        "SELECT dispatch_status, error_message FROM task_routing"
    ).fetchall()
    assert all(d == "failed" and "ajan kapalı" in e for d, e in durumlar)
    task_durumlar = conn.execute("SELECT status FROM tasks").fetchall()
    assert all(s == "failed" for (s,) in task_durumlar)


def test_mevcut_ajan_kullanilir(conn):
    conn.execute(
        "INSERT INTO agents (agent_name, category) VALUES ('Database Agent', 'database')"
    )
    save_run(conn, "Kütüphane sistemi", TASKS, dispatch(TASKS))
    assert sayi(conn, "agents") == 4  # 1 hazır + 3 yeni


def test_sayilar_farkliysa_hata(conn):
    with pytest.raises(DBWriteError):
        save_run(conn, "x", TASKS, dispatch(TASKS)[:2])
    assert sayi(conn, "requirements") == 0
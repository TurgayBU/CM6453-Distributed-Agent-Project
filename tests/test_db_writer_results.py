import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "master-agent"))

import db_writer  # noqa: E402

SCHEMA = ROOT / "worker-agents" / "database-agent" / "db" / "schema.sql"


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text(encoding="utf-8"))
    c.execute("INSERT INTO requirements (requirement_text) VALUES ('x')")
    c.execute(
        "INSERT INTO tasks (task_id, requirement_id, category, title, description) "
        "VALUES ('t-1', 1, 'backend', 'API', 'desc')"
    )
    c.commit()
    yield c
    c.close()


def test_save_result_done_stores_output_and_updates_task(conn):
    db_writer.save_result(conn, "t-1", "backend-agent", "qwen2.5-coder",
                          "done", output="print('hi')")
    row = conn.execute(
        "SELECT result_status, output, model_name FROM task_results"
    ).fetchone()
    assert row == ("done", "print('hi')", "qwen2.5-coder")
    status = conn.execute("SELECT status FROM tasks WHERE task_id='t-1'").fetchone()[0]
    assert status == "done"


def test_save_result_failed_stores_error(conn):
    db_writer.save_result(conn, "t-1", "backend-agent", "qwen2.5-coder",
                          "failed", error="syntax error")
    row = conn.execute(
        "SELECT result_status, error_message FROM task_results"
    ).fetchone()
    assert row == ("failed", "syntax error")
    status = conn.execute("SELECT status FROM tasks WHERE task_id='t-1'").fetchone()[0]
    assert status == "failed"


def test_save_result_unknown_task_raises(conn):
    with pytest.raises(db_writer.DBWriteError):
        db_writer.save_result(conn, "yok", "backend-agent", "m", "done")


def test_save_result_invalid_status_raises(conn):
    with pytest.raises(db_writer.DBWriteError):
        db_writer.save_result(conn, "t-1", "backend-agent", "m", "bitti")

def test_model_verilmezse_ajanin_modeli_yazilir_ve_kod_sozlugu_json_olur(conn):
    conn.execute("INSERT INTO agents (agent_name, category, model_name) "
                 "VALUES ('agent_merve', 'backend', 'qwen2.5-coder:3b')")
    db_writer.save_result(conn, "t-1", "agent_merve", None, "done",
                          output={"backend/app.py": "print('hi')"}, attempts=2,
                          summary="3 endpoint")
    row = conn.execute(
        "SELECT model_name, output, attempts, summary FROM task_results").fetchone()
    assert row == ("qwen2.5-coder:3b", '{"backend/app.py": "print(\'hi\')"}', 2, "3 endpoint")


def test_dosya_yolu_ve_sure_kaydedilir(conn):
    conn.execute("INSERT INTO agents (agent_name, category) VALUES ('agent_merve', 'backend')")
    conn.execute(
        "INSERT INTO task_routing (task_id, agent_id, payload, dispatch_status, sent_at) "
        "VALUES (1, 1, '{}', 'sent', '2026-11-05T10:00:00')")
    db_writer.save_result(conn, "t-1", "agent_merve", "m", "done",
                          output={"backend/app.py": "x", "backend/README.md": "y"},
                          finished_at="2026-11-05T10:01:30")
    row = conn.execute(
        "SELECT file_path, started_at, finished_at, duration_seconds FROM task_results"
    ).fetchone()
    assert row == ("backend/README.md, backend/app.py", "2026-11-05T10:00:00",
                   "2026-11-05T10:01:30", 90.0)


def test_baslangic_bilinmiyorsa_sure_bos_kalir(conn):
    db_writer.save_result(conn, "t-1", "agent_merve", "m", "failed", error="hata",
                          file_path="backend/app.py")
    row = conn.execute(
        "SELECT file_path, started_at, finished_at IS NOT NULL, duration_seconds "
        "FROM task_results").fetchone()
    assert row == ("backend/app.py", None, 1, None)

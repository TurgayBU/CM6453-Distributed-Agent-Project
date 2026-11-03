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
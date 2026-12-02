
import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest


DB_DIR = (
    Path(__file__).resolve().parents[1]
    / "worker-agents"
    / "database-agent"
    / "db"
)

sys.path.insert(0, str(DB_DIR))

spec = importlib.util.spec_from_file_location(
    "import_model_scores",
    DB_DIR / "import_model_scores.py",
)
importer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(importer)


@pytest.fixture
def test_database(tmp_path, monkeypatch):
    db_path = tmp_path / "test_agents.db"

    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            (DB_DIR / "schema.sql").read_text(encoding="utf-8")
        )

        agents = [
            ("agent_esra", "database"),
            ("agent_melisa", "backend"),
            ("agent_okan", "testing"),
            ("agent_merve", "frontend"),
            ("agent_ilayda", "integration"),
            ("agent_melisa_review", "review"),  # S4-04
            ("agent_mahmut", "master"),
            ("agent_turgay", "scrum_master"),
        ]

        conn.executemany(
            "INSERT INTO agents (agent_name, category) VALUES (?, ?)",
            agents,
        )

    monkeypatch.setattr(importer, "DATABASE_PATH", db_path)
    return db_path


def test_import_assigns_correct_scores(test_database):
    importer.import_scores()

    with sqlite3.connect(test_database) as conn:
        rows = conn.execute(
            """
            SELECT agent_name, coding_score,
                   reasoning_score, context_score
            FROM agents
            """
        ).fetchall()

    scores = {row[0]: row[1:] for row in rows}

    assert scores["agent_esra"] == (79, 73, 73)
    assert scores["agent_melisa"] == (79, 73, 73)
    assert scores["agent_okan"] == (79, 73, 73)    # Sprint 5: qwen2.5-coder:7b
    assert scores["agent_merve"] == (79, 73, 73)
    assert scores["agent_mahmut"] == (None, None, None)   # qwen3.5:9b-q8_0 ölçülmedi

    with sqlite3.connect(test_database) as conn:
        model = conn.execute("SELECT model_name FROM agents WHERE agent_name = 'agent_mahmut'").fetchone()[0]
    assert model == "qwen3.5:9b-q8_0"


def test_scrum_master_has_no_scores(test_database):
    importer.import_scores()

    with sqlite3.connect(test_database) as conn:
        row = conn.execute(
            """
            SELECT model_name, coding_score,
                   reasoning_score, context_score
            FROM agents
            WHERE agent_name = ?
            """,
            ("agent_turgay",),
        ).fetchone()

    assert row == (None, None, None, None)


def test_evaluation_dates_are_preserved(test_database):
    importer.import_scores()

    with sqlite3.connect(test_database) as conn:
        row = conn.execute(
            """
            SELECT evaluated_at
            FROM agents
            WHERE agent_name = ?
            """,
            ("agent_esra",),
        ).fetchone()

    assert row[0] == "2026-10-10 18:54:00"


def test_import_can_run_twice(test_database):
    importer.import_scores()
    importer.import_scores()

    with sqlite3.connect(test_database) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM agents"
        ).fetchone()[0]

        scored = conn.execute(
            """
            SELECT COUNT(*)
            FROM agents
            WHERE coding_score IS NOT NULL
            """
        ).fetchone()[0]

    assert count == 8   # S4-04: agent_melisa_review
    assert scored == 6   # Sprint 5: Master (qwen3.5:9b-q8_0) ölçülmedi, puanı boş

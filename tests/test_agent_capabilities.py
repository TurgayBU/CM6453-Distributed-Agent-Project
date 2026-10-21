import importlib.util
import sqlite3
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
DB_DIR = ROOT / "worker-agents" / "database-agent" / "db"

spec = importlib.util.spec_from_file_location(
    "capability_repository",
    DB_DIR / "capability_repository.py",
)
repository = importlib.util.module_from_spec(spec)
spec.loader.exec_module(repository)


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(
        (DB_DIR / "schema.sql").read_text(encoding="utf-8")
    )

    conn.execute(
        """
        INSERT INTO agents (agent_name, category, model_name)
        VALUES (?, ?, ?)
        """,
        ("Database Agent", "database", "llama3.2"),
    )
    conn.commit()

    yield conn
    conn.close()


def test_save_capabilities(db):
    repository.save_capabilities(
        db, "Database Agent", 85, 90, 78
    )

    profile = repository.get_capabilities(
        db, "Database Agent"
    )

    assert profile["coding_score"] == 85
    assert profile["reasoning_score"] == 90
    assert profile["context_score"] == 78
    assert profile["evaluated_at"] is not None


def test_update_capabilities(db):
    repository.save_capabilities(
        db, "Database Agent", 70, 75, 80
    )
    repository.save_capabilities(
        db, "Database Agent", 95, 90, 85
    )

    profile = repository.get_capabilities(
        db, "Database Agent"
    )

    assert profile["coding_score"] == 95
    assert profile["reasoning_score"] == 90


@pytest.mark.parametrize("score", [-1, 101, 50.5, True])
def test_invalid_scores(db, score):
    with pytest.raises(ValueError):
        repository.save_capabilities(
            db, "Database Agent", score, 80, 90
        )


def test_unknown_agent(db):
    with pytest.raises(ValueError):
        repository.save_capabilities(
            db, "Unknown Agent", 80, 80, 80
        )


def test_list_capabilities(db):
    profiles = repository.list_capabilities(db)

    assert len(profiles) == 1
    assert profiles[0]["agent_name"] == "Database Agent"
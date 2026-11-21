import sqlite3
from pathlib import Path

from failure_tracking import OfflineTracker, fail_offline, holding_tasks
from migrate_failure_type import add_failure_type

SCHEMA = (Path(__file__).resolve().parent.parent
          / "worker-agents" / "database-agent" / "db" / "schema.sql")


def kur():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text(encoding="utf-8"))
    add_failure_type(c)
    c.execute("INSERT INTO requirements (requirement_text) VALUES ('x')")
    c.execute("INSERT INTO agents (agent_name, category) VALUES ('a1', 'backend')")
    c.execute("INSERT INTO tasks (task_id, requirement_id, category, title, description, status)"
              " VALUES ('t1', 1, 'backend', 'T', 'D', 'in_progress')")
    c.execute("INSERT INTO task_routing (task_id, agent_id, payload, dispatch_status)"
              " VALUES (1, 1, '{}', 'sent')")
    c.commit()
    return c


def test_uc_yoklama_sonra_kayip():
    t = OfflineTracker(threshold=3)
    assert t.observe({"a1": "offline"}, {"a1"}) == []
    assert t.observe({"a1": "offline"}, {"a1"}) == []
    assert t.observe({"a1": "offline"}, {"a1"}) == ["a1"]
    assert t.observe({"a1": "offline"}, {"a1"}) == []


def test_arada_online_sayaci_sifirlar():
    t = OfflineTracker(threshold=2)
    t.observe({"a1": "offline"}, {"a1"})
    t.observe({"a1": "online"}, {"a1"})
    assert t.observe({"a1": "offline"}, {"a1"}) == []


def test_gorev_failed_ve_tur_yazilir():
    c = kur()
    holding = holding_tasks(c)
    assert holding[0]["agent_name"] == "a1"
    failed = fail_offline(c, holding, ["a1"])
    c.commit()
    assert len(failed) == 1
    assert c.execute("SELECT status FROM tasks").fetchone()[0] == "failed"
    assert c.execute("SELECT failure_type FROM task_routing").fetchone()[0] == "agent_offline"
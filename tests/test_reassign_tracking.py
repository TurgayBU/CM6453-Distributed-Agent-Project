"""S4-06 Adım 1: migration ve failure_tracking aktarma yardımcıları birim testleri."""
import sqlite3
from datetime import datetime
from pathlib import Path

from failure_tracking import (
    due_retries,
    mark_retry_sent,
    reassignments_used,
    retries_used,
    schedule_reassign,
    schedule_retry,
    tried_agents,
)
from failure_types import (
    INTEGRATION_MISMATCH,
    LLM_UNREACHABLE,
    MODEL_MISSING,
    VALIDATION_FAILED,
    can_reassign,
)
from migrate_failure_type import add_failure_type
from migrate_reassign import add_reassign_columns

SCHEMA = (Path(__file__).resolve().parent.parent
          / "worker-agents" / "database-agent" / "db" / "schema.sql")
T0 = datetime(2026, 11, 25, 12, 0, 0)


def kur():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text(encoding="utf-8"))
    add_failure_type(c)
    add_reassign_columns(c)
    c.execute("INSERT INTO requirements (requirement_text) VALUES ('Online kütüphane')")
    c.execute("INSERT INTO agents (agent_name, category) VALUES ('agent_merve', 'backend')")
    c.execute("INSERT INTO agents (agent_name, category) VALUES ('agent_okan', 'testing')")
    c.execute("INSERT INTO agents (agent_name, category) VALUES ('agent_melisa', 'frontend')")
    c.execute(
        "INSERT INTO tasks (task_id, requirement_id, category, title, description, status)"
        " VALUES ('t1', 1, 'backend', 'API', 'Backend API', 'in_progress')"
    )
    c.execute(
        "INSERT INTO task_routing (task_id, agent_id, payload, dispatch_status, sent_at)"
        " VALUES (1, 1, '{\"task_id\": \"t1\", \"task_type\": \"backend\", \"context\": {\"requirement\": \"x\"}}',"
        " 'sent', '2026-11-25T11:59:00')"
    )
    c.commit()
    return c


def test_migration_idempotent_ve_sutunsuz_tabloda_guvenli():
    c = sqlite3.connect(":memory:")
    add_reassign_columns(c)  # tablo yokken hata vermez
    c.executescript(SCHEMA.read_text(encoding="utf-8"))
    add_reassign_columns(c)
    add_reassign_columns(c)  # ikinci çağrı sorunsuz
    cols = {r[1] for r in c.execute("PRAGMA table_info(task_routing)")}
    assert {"reassigned_from_agent_id", "attempt_kind"} <= cols


def test_can_reassign_integration_mismatch_haric_izin_verir():
    assert can_reassign(VALIDATION_FAILED) is True
    assert can_reassign(MODEL_MISSING) is True
    assert can_reassign(LLM_UNREACHABLE) is True
    assert can_reassign(INTEGRATION_MISMATCH) is False


def test_schedule_reassign_yeni_satir_ekler_ve_eskiyi_korur():
    c = kur()
    planned = schedule_reassign(
        c, 1, "agent_okan", VALIDATION_FAILED,
        context_patch={"reassigned_from": "agent_merve", "previous_error": "kod geçersiz"},
        now=T0,
    )
    assert planned["to_agent"] == "agent_okan"
    assert planned["from_agent_id"] == 1
    assert planned["to_agent_id"] == 2

    rows = c.execute(
        "SELECT agent_id, dispatch_status, failure_type, attempt_kind, reassigned_from_agent_id "
        "FROM task_routing ORDER BY id"
    ).fetchall()
    assert rows == [
        (1, "failed", VALIDATION_FAILED, "initial", None),
        (2, "pending", None, "reassign", 1),
    ]
    assert c.execute("SELECT status FROM tasks WHERE id = 1").fetchone()[0] == "in_progress"
    assert tried_agents(c, 1) == ["agent_merve", "agent_okan"]
    assert reassignments_used(c, 1) == 1

    due = due_retries(c, now=T0)
    assert len(due) == 1
    assert due[0]["agent_name"] == "agent_okan"
    assert due[0]["attempt_kind"] == "reassign"
    assert due[0]["payload"]["context"]["reassigned_from"] == "agent_merve"
    assert due[0]["payload"]["context"]["requirement"] == "x"

    mark_retry_sent(c, due[0]["routing_id"], now=T0)
    assert due_retries(c, now=T0) == []


def test_retries_used_ajan_bazli_sayilir():
    c = kur()
    schedule_retry(c, 1, LLM_UNREACHABLE, 10, now=T0)
    assert retries_used(c, 1, agent_id=1) == 1
    assert retries_used(c, 1) == 1

    schedule_reassign(c, 1, "agent_okan", LLM_UNREACHABLE, now=T0)
    assert retries_used(c, 1, agent_id=1) == 1
    assert retries_used(c, 1, agent_id=2) == 0
    assert reassignments_used(c, 1) == 1


def test_bilinmeyen_ajan_veya_rota_yoksa_none_doner():
    c = kur()
    assert schedule_reassign(c, 1, "olmayan_ajan", VALIDATION_FAILED, now=T0) is None
    assert schedule_reassign(c, 999, "agent_okan", VALIDATION_FAILED, now=T0) is None

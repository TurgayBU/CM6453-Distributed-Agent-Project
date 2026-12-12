"""Panel için yapım ilerlemesi: master-agent/progress.py ve /api/progress, /api/output."""
import copy
import json
import sqlite3
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests

from db_writer import save_run, save_task_result
from dispatcher import dispatch
from distribution import dispatch_ready
from progress import requirement_progress, task_output
from shared.protocol import make_task_result
from task_dependencies import add_dependencies

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = ROOT / "worker-agents" / "database-agent" / "db" / "schema.sql"
sys.path.insert(0, str(ROOT / "requirements-service"))

W = {"coding": 0.4, "reasoning": 0.4, "context": 0.2}
TASKS = [
    {"category": "frontend", "title": "Arayüz", "description": "x", "priority": 1, "weights": W},
    {"category": "backend", "title": "API", "description": "x", "priority": 2, "weights": W},
    {"category": "database", "title": "Şema", "description": "x", "priority": 3, "weights": W},
    {"category": "testing", "title": "Testler", "description": "x", "priority": 4, "weights": W},
]
SCHEMA_SQL = "CREATE TABLE books (\n    id INTEGER PRIMARY KEY\n);\n"


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.execute("PRAGMA foreign_keys = ON")
    c.executescript(SCHEMA.read_text(encoding="utf-8"))
    yield c
    c.close()


def baslat(conn, text="Kütüphane sistemi"):
    tasks = add_dependencies(copy.deepcopy(TASKS))
    routes = dispatch(tasks)
    save_run(conn, text, tasks, routes)
    return {r["task"].task_type: (r["task"].task_id, r["target_agent"]) for r in routes}


def sonuc(conn, ids, category, status="done", files=None, **extra):
    task_id, agent = ids[category]
    save_task_result(conn, make_task_result(task_id, agent, status, files=files or {}, **extra))
    dispatch_ready(conn, send=lambda agent, payload: True)


def test_gereksinim_yoksa_none(conn):
    assert requirement_progress(conn) is None


def test_baslangicta_sadece_database_calisiyor(conn):
    baslat(conn)
    p = requirement_progress(conn)
    assert p["requirement"]["text"] == "Kütüphane sistemi"
    assert [s["category"] for s in p["steps"]] == ["database", "backend", "frontend", "testing"]
    assert {s["category"]: s["status"] for s in p["steps"]} == {
        "database": "in_progress", "backend": "pending", "frontend": "pending", "testing": "pending"}
    assert (p["state"], p["running"], p["waiting"], p["percent"]) == ("running", 1, 3, 0)
    assert p["current"][0]["category"] == "database"
    backend = p["steps"][1]
    assert backend["depends_on"] == ["database"] and backend["waiting_for"] == ["database"]
    assert backend["agent"]  # ajanı seçildi, sırasını bekliyor


def test_sonuc_gelince_dosyalar_ve_sira_ilerler(conn):
    ids = baslat(conn)
    sonuc(conn, ids, "database", files={"database/schema.sql": SCHEMA_SQL},
          summary="1 tablo", attempts=2, duration_ms=1500)
    p = requirement_progress(conn)
    db = p["steps"][0]
    assert db["status"] == "done" and db["summary"] == "1 tablo" and db["attempts"] == 2
    assert db["files"] == [{"path": "database/schema.sql", "lines": 3, "bytes": len(SCHEMA_SQL)}]
    assert p["steps"][1]["status"] == "in_progress" and p["steps"][1]["waiting_for"] == []
    assert (p["done"], p["percent"]) == (1, 25)

    out = task_output(conn, ids["database"][0])
    assert out["files"] == {"database/schema.sql": SCHEMA_SQL} and out["summary"] == "1 tablo"


def test_hepsi_bitince_tamamlandi(conn):
    ids = baslat(conn)
    for c in ("database", "backend", "frontend", "testing"):
        sonuc(conn, ids, c, files={f"{c}/x.txt": "a"})
    p = requirement_progress(conn)
    assert (p["state"], p["finished"], p["percent"], p["done"]) == ("done", True, 100, 4)
    assert p["current"] == []


def test_database_basarisizsa_zincir_durur(conn):
    ids = baslat(conn)
    sonuc(conn, ids, "database", status="failed", error="3 denemede geçerli kod üretilemedi")
    p = requirement_progress(conn)
    assert (p["state"], p["failed"], p["done"], p["finished"]) == ("failed", 4, 0, True)
    assert "3 denemede" in p["steps"][0]["error"]
    assert "Bağımlı olduğu görev başarısız" in p["steps"][1]["error"]


def test_kismen_basarili(conn):
    ids = baslat(conn)
    sonuc(conn, ids, "database")
    sonuc(conn, ids, "backend")
    sonuc(conn, ids, "frontend", status="failed", error="rol yok")
    sonuc(conn, ids, "testing")
    assert requirement_progress(conn)["state"] == "partial"


def test_sure_saat_diliminden_bagimsiz(conn):
    """sent_at yerel saat, requirements.created_at UTC; ikisi de doğru yorumlanmalı."""
    baslat(conn)
    now = datetime.now(timezone.utc)
    sent_local = (now - timedelta(seconds=42)).astimezone().replace(tzinfo=None)
    conn.execute("UPDATE task_routing SET sent_at = ? WHERE dispatch_status = 'sent'",
                 (sent_local.isoformat(timespec="seconds"),))
    created_utc = (now - timedelta(seconds=60)).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("UPDATE requirements SET created_at = ?", (created_utc,))
    p = requirement_progress(conn, now=now)
    assert 41 <= p["steps"][0]["elapsed_seconds"] <= 43
    assert 59 <= p["elapsed_seconds"] <= 61


def test_belirli_gereksinim_secilebilir(conn):
    baslat(conn, "Birinci gereksinim")
    baslat(conn, "İkinci gereksinim")
    assert requirement_progress(conn)["requirement"]["text"] == "İkinci gereksinim"
    assert requirement_progress(conn, 1)["requirement"]["text"] == "Birinci gereksinim"
    assert requirement_progress(conn, 99) is None


def test_duz_metin_cikti(conn):
    ids = baslat(conn)
    task_id, agent = ids["database"]
    save_task_result(conn, make_task_result(task_id, agent, "done", output="sadece metin"))
    out = task_output(conn, task_id)
    assert out["files"] == {} and out["text"] == "sadece metin"
    assert task_output(conn, "yok") is None


def test_api_progress_ve_output(tmp_path):
    import server as panel

    db_path = tmp_path / "agents.db"
    with sqlite3.connect(db_path) as c:
        c.executescript(SCHEMA.read_text(encoding="utf-8"))
    srv = panel.make_server("127.0.0.1", 0, db_path=db_path)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    s = requests.Session()
    s.trust_env = False
    base = f"http://127.0.0.1:{srv.server_port}/api"
    try:
        assert s.get(f"{base}/progress", timeout=5).json() == {"requirement": None, "steps": []}
        with sqlite3.connect(db_path) as c:
            c.execute("PRAGMA foreign_keys = ON")
            ids = baslat(c)
            sonuc(c, ids, "database", files={"database/schema.sql": SCHEMA_SQL})
        p = s.get(f"{base}/progress", timeout=5).json()
        assert p["steps"][0]["files"][0]["path"] == "database/schema.sql"
        assert s.get(f"{base}/progress?requirement_id=1", timeout=5).json()["done"] == 1
        out = s.get(f"{base}/output/{ids['database'][0]}", timeout=5).json()
        assert out["files"]["database/schema.sql"] == SCHEMA_SQL
        assert s.get(f"{base}/output/yok", timeout=5).status_code == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_ajanin_gonderdigi_ms_suresi_kaydedilir(conn):
    """S3-05 ajanı duration_ms gönderir; S3-07 kaydı saniye tutar."""
    ids = baslat(conn)
    sonuc(conn, ids, "database", duration_ms=48500)
    assert requirement_progress(conn)["steps"][0]["elapsed_seconds"] == 48.5


def test_yeniden_atama_gecmisi_progress_cikisinda_gorunur(conn):
    from failure_tracking import schedule_reassign
    from failure_types import VALIDATION_FAILED
    from migrate_failure_type import add_failure_type
    from migrate_reassign import add_reassign_columns

    add_failure_type(conn)
    add_reassign_columns(conn)
    ids = baslat(conn)
    sonuc(conn, ids, "database")
    be_tid, be_ag = ids["backend"]
    be_row = conn.execute("SELECT id FROM tasks WHERE task_id = ?", (be_tid,)).fetchone()[0]
    fallback = conn.execute(
        "SELECT agent_name FROM agents WHERE category = 'testing' LIMIT 1"
    ).fetchone()[0]
    schedule_reassign(conn, be_row, fallback, VALIDATION_FAILED)
    conn.execute("UPDATE task_routing SET dispatch_status = 'sent' WHERE id = "
                 "(SELECT MAX(id) FROM task_routing WHERE task_id = ?)", (be_row,))
    conn.commit()

    p = requirement_progress(conn)
    be_step = next(s for s in p["steps"] if s["category"] == "backend")
    assert be_step["agent"] == fallback
    assert be_step["reassigned_from"] == be_ag
    assert be_step["reassigned_to"] == fallback
    assert [h["kind"] for h in be_step["history"]] == ["initial", "reassign"]

    # Son aktarma da failed olsa bile reassigned_to korunur (rozet kaybolmaz)
    conn.execute("UPDATE task_routing SET dispatch_status = 'failed' WHERE id = "
                 "(SELECT MAX(id) FROM task_routing WHERE task_id = ?)", (be_row,))
    conn.commit()
    p_failed = requirement_progress(conn)
    be_failed = next(s for s in p_failed["steps"] if s["category"] == "backend")
    assert be_failed["agent"] is None
    assert be_failed["reassigned_from"] == be_ag
    assert be_failed["reassigned_to"] == fallback


def test_eksik_parca_varsa_kismen_basarili(conn):
    """Tam deneme 20261202-125901: randevu oluşturma eklenemediği halde sonuç "done" görünüyordu."""
    ids = baslat(conn)
    sonuc(conn, ids, "database")
    sonuc(conn, ids, "backend", summary="4 endpoint · fonksiyon fonksiyon: 4/5 parça (eksik: 1)")
    sonuc(conn, ids, "frontend")
    sonuc(conn, ids, "testing")
    assert requirement_progress(conn)["state"] == "partial"

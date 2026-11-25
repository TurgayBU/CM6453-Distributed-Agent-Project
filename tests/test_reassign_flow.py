"""S4-06: Başarısız görevi en uygun ikinci ajana yeniden atama (ControlCenter, TeamPool, HTTP)."""
import copy
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from control_center import ControlCenter
from db_writer import save_run
from dispatcher import dispatch
from failure_types import INTEGRATION_MISMATCH, MODEL_MISSING, VALIDATION_FAILED
from llm_client import LLMError
from project_writer import write_project
from shared import protocol
from task_dependencies import add_dependencies
from team_pool import POOL_AGENT

from test_communication_flow import (CATEGORIES, _bos_port, bekle, db_path,  # noqa: F401
                                     gorev_durumlari, panel)

ROOT = Path(__file__).resolve().parent.parent
DB_DIR = ROOT / "worker-agents" / "database-agent" / "db"
W = {"coding": 0.5, "reasoning": 0.3, "context": 0.2}
TASKS = [
    {"category": c, "title": t, "description": "x", "priority": i + 1, "weights": W}
    for i, (c, t) in enumerate([
        ("database", "Şema"),
        ("backend", "API"),
        ("frontend", "Arayüz"),
        ("testing", "Testler"),
        ("integration", "Entegrasyon"),
    ])
]
REQ = "Online kütüphane sistemi geliştir"


def _setup_run(db_path, tasks=None):
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        # Puanları belirgin yap: merve (backend) ilk seçilir, okan (testing) 2. en yüksek
        conn.execute("UPDATE agents SET coding_score=90, reasoning_score=80, context_score=80 WHERE agent_name='agent_merve'")
        conn.execute("UPDATE agents SET coding_score=85, reasoning_score=80, context_score=75 WHERE agent_name='agent_okan'")
        conn.execute("UPDATE agents SET coding_score=70, reasoning_score=70, context_score=70 WHERE agent_name='agent_melisa'")
        conn.execute("UPDATE agents SET coding_score=75, reasoning_score=85, context_score=70 WHERE agent_name='agent_esra'")
        conn.execute("UPDATE agents SET coding_score=65, reasoning_score=80, context_score=70 WHERE agent_name='agent_ilayda'")
        conn.execute("UPDATE agents SET status='online'")
        tlist = add_dependencies(copy.deepcopy(tasks or TASKS))
        routes = dispatch(tlist, agents=[
            {"agent_id": "agent_esra", "category": "database", "status": "online", "skills": {"coding": 75, "reasoning": 85, "context": 70}},
            {"agent_id": "agent_merve", "category": "backend", "status": "online", "skills": {"coding": 90, "reasoning": 80, "context": 80}},
            {"agent_id": "agent_melisa", "category": "frontend", "status": "online", "skills": {"coding": 70, "reasoning": 70, "context": 70}},
            {"agent_id": "agent_okan", "category": "testing", "status": "online", "skills": {"coding": 85, "reasoning": 80, "context": 75}},
            {"agent_id": "agent_ilayda", "category": "integration", "status": "online", "skills": {"coding": 65, "reasoning": 80, "context": 70}},
        ])
        req_id = save_run(conn, REQ, tlist, routes)
        conn.commit()
    return req_id, {r["task"].task_type: (r["task"].task_id, r["target_agent"]) for r in routes}


def _routes(db_path, category="backend"):
    with sqlite3.connect(db_path) as conn:
        return conn.execute(
            """SELECT a.agent_name, tr.dispatch_status, tr.failure_type, tr.attempt_kind
               FROM task_routing tr
               JOIN tasks t ON t.id = tr.task_id
               JOIN agents a ON a.id = tr.agent_id
               WHERE t.category = ? ORDER BY tr.id""",
            (category,),
        ).fetchall()


# ---------------------------------------------------------------- ControlCenter (sahte istemci)

def test_validation_failed_hemen_ikinci_ajana_aktarilir(db_path, tmp_path):
    req_id, ids = _setup_run(db_path)
    sent = []
    cc = ControlCenter(db_path, projects_dir=tmp_path / "p", master_url="http://127.0.0.1:8000")
    cc._client_for = lambda rid: (lambda agent, payload: sent.append((agent, payload)) or True)
    cc.poll_once = lambda: {}

    # 1) database tamamlanır -> backend (agent_merve) gönderilir
    db_tid, db_ag = ids["database"]
    cc._record_result(protocol.make_task_result(
        db_tid, db_ag, "done", files={"database/schema.sql": "CREATE TABLE b(id INT);"}
    ))
    be_tid, be_ag = ids["backend"]
    assert be_ag == "agent_merve"

    # 2) agent_merve validation_failed verir -> bağımlılar failed OLMADAN agent_okan'a aktarılır
    res = cc._record_result(protocol.make_task_result(
        be_tid, "agent_merve", "failed",
        error="3 denemede geçerli kod üretilemedi; son sebep: syntax error",
    ))
    assert res["reassign"] is not None
    assert res["reassign"]["from_agent"] == "agent_merve"
    assert res["reassign"]["to_agent"] == "agent_okan"
    assert gorev_durumlari(db_path)["frontend"] == "pending"
    assert gorev_durumlari(db_path)["testing"] == "pending"

    reassigned_sends = [p for ag, p in sent if ag == "agent_okan" and p["task_id"] == be_tid]
    assert len(reassigned_sends) == 1
    assert reassigned_sends[0]["context"]["reassigned_from"] == "agent_merve"

    ev = [e for e in cc.events.since(0) if e["kind"] == "reassign"]
    assert any("agent_merve" in e["message"] and "agent_okan" in e["message"] and "aktarıldı" in e["message"] for e in ev)

    # 3) Eski ajandan geç gelen sonuç 409 ile reddedilir
    from result_receiver import ResultError
    with pytest.raises(ResultError) as exc:
        cc.handle_result(protocol.make_task_result(be_tid, "agent_merve", "done", files={"backend/app.py": "eski"}))
    assert exc.value.status == 409

    # 4) agent_okan backend görevini tamamlar -> frontend ve testing gönderilir, proje klasörü yazılır
    cc._record_result(protocol.make_task_result(
        be_tid, "agent_okan", "done", files={"backend/app.py": "print('yeni')\n"},
    ))
    assert gorev_durumlari(db_path)["backend"] == "done"
    assert gorev_durumlari(db_path)["frontend"] == "in_progress"
    assert (tmp_path / "p" / str(req_id) / "backend" / "app.py").read_text(encoding="utf-8") == "print('yeni')\n"
    assert _routes(db_path, "backend") == [
        ("agent_merve", "failed", VALIDATION_FAILED, "initial"),
        ("agent_okan", "sent", None, "reassign"),
    ]
    cc.shutdown()


def test_gecici_hata_once_ayni_ajanda_denenir_sonra_aktarilir(db_path):
    _, ids = _setup_run(db_path)
    sent = []
    cc = ControlCenter(db_path, master_url="http://127.0.0.1:8000")
    cc.max_retries = 1
    cc.retry_backoff = 0.0
    cc._client_for = lambda rid: (lambda agent, payload: sent.append((agent, payload)) or True)
    cc.poll_once = lambda: {}

    db_tid, db_ag = ids["database"]
    cc._record_result(protocol.make_task_result(db_tid, db_ag, "done"))
    be_tid, _ = ids["backend"]

    # 1. hata: geçici -> aynı ajanda (agent_merve) retry planlanır
    r1 = cc._record_result(protocol.make_task_result(
        be_tid, "agent_merve", "failed", error="Ollama'ya bağlanılamadı",
    ))
    assert r1["retry"] is not None and r1["reassign"] is None
    cc.process_retries()

    # 2. hata (retry hakkı doldu) -> artık ikinci ajana (agent_okan) aktarılır
    r2 = cc._record_result(protocol.make_task_result(
        be_tid, "agent_merve", "failed", error="Ollama'ya bağlanılamadı",
    ))
    assert r2["reassign"] is not None and r2["reassign"]["to_agent"] == "agent_okan"
    assert _routes(db_path, "backend") == [
        ("agent_merve", "failed", "llm_unreachable", "initial"),
        ("agent_merve", "failed", "llm_unreachable", "retry"),
        ("agent_okan", "sent", None, "reassign"),
    ]
    cc.shutdown()


def test_model_missing_hemen_aktarilir(db_path):
    _, ids = _setup_run(db_path)
    cc = ControlCenter(db_path, master_url="http://127.0.0.1:8000")
    cc._client_for = lambda rid: (lambda agent, payload: True)
    cc.poll_once = lambda: {}

    db_tid, db_ag = ids["database"]
    cc._record_result(protocol.make_task_result(db_tid, db_ag, "done"))
    be_tid, _ = ids["backend"]

    res = cc._record_result(protocol.make_task_result(
        be_tid, "agent_merve", "failed", error="model 'qwen' not found, try pulling it",
    ))
    assert res["retry"] is None
    assert res["reassign"]["to_agent"] == "agent_okan"
    assert _routes(db_path, "backend")[0][2] == MODEL_MISSING
    cc.shutdown()


def test_integration_mismatch_aktarilmaz(db_path):
    _, ids = _setup_run(db_path)
    cc = ControlCenter(db_path, master_url="http://127.0.0.1:8000")
    cc._client_for = lambda rid: (lambda agent, payload: True)
    cc.poll_once = lambda: {}

    for cat in ("database", "backend", "frontend", "testing"):
        tid, ag = ids[cat]
        cc._record_result(protocol.make_task_result(tid, ag, "done"))

    int_tid, int_ag = ids["integration"]
    res = cc._record_result(protocol.make_task_result(
        int_tid, int_ag, "failed", error="Frontend GET /api/books çağırıyor ama backend'de yok",
    ))
    assert res["retry"] is None and res["reassign"] is None
    assert gorev_durumlari(db_path)["integration"] == "failed"
    assert _routes(db_path, "integration")[0][2] == INTEGRATION_MISMATCH
    cc.shutdown()


def test_max_reassignments_bitince_gorev_ve_bagimlilar_failed_olur(db_path):
    _, ids = _setup_run(db_path)
    cc = ControlCenter(db_path, master_url="http://127.0.0.1:8000")
    cc.max_reassignments = 1
    cc._client_for = lambda rid: (lambda agent, payload: True)
    cc.poll_once = lambda: {}

    db_tid, db_ag = ids["database"]
    cc._record_result(protocol.make_task_result(db_tid, db_ag, "done"))
    be_tid, _ = ids["backend"]

    # 1. aktarma: agent_merve -> agent_okan
    r1 = cc._record_result(protocol.make_task_result(
        be_tid, "agent_merve", "failed", error="3 denemede geçerli kod üretilemedi",
    ))
    assert r1["reassign"]["to_agent"] == "agent_okan"

    # 2. hata (hak bitti) -> backend ve bağımlıları failed
    r2 = cc._record_result(protocol.make_task_result(
        be_tid, "agent_okan", "failed", error="3 denemede geçerli kod üretilemedi",
    ))
    assert r2["reassign"] is None
    dur = gorev_durumlari(db_path)
    assert dur["backend"] == "failed"
    assert dur["frontend"] == "failed"
    assert dur["testing"] == "failed"
    assert dur["integration"] == "failed"
    cc.shutdown()


def test_gonderim_hatasinda_siradaki_yedek_ajana_gecer(db_path):
    _, ids = _setup_run(db_path)
    cc = ControlCenter(db_path, master_url="http://127.0.0.1:8000")
    cc.max_reassignments = 2

    def send(agent, payload):
        if agent == "agent_okan":
            raise ConnectionError("agent_okan kapalı")
        return True

    cc._client_for = lambda rid: send
    cc.poll_once = lambda: {}

    db_tid, db_ag = ids["database"]
    cc._record_result(protocol.make_task_result(db_tid, db_ag, "done"))
    be_tid, _ = ids["backend"]

    # agent_merve başarısız -> agent_okan seçilir -> gönderimde hata -> hemen agent_esra'ya düşer
    cc._record_result(protocol.make_task_result(
        be_tid, "agent_merve", "failed", error="3 denemede geçerli kod üretilemedi",
    ))
    routes = _routes(db_path, "backend")
    assert [r[0] for r in routes] == ["agent_merve", "agent_okan", "agent_esra"]
    assert routes[-1][1] == "sent"
    cc.shutdown()


def test_bagimli_gorev_gonderilirken_ajan_kapaliysa_ikinci_ajana_aktarilir(db_path):
    """database biterken backend ajanı (agent_merve) ulaşılamazsa bağımlılar failed
    olmadan backend hemen agent_okan'a aktarılır ve zincir devam eder."""
    _, ids = _setup_run(db_path)
    sent = []

    def send(agent, payload):
        sent.append((agent, payload))
        if agent == "agent_merve":
            raise ConnectionError("agent_merve kapalı")
        return True

    cc = ControlCenter(db_path, master_url="http://127.0.0.1:8000")
    cc._client_for = lambda rid: send
    cc.poll_once = lambda: {}

    db_tid, db_ag = ids["database"]
    cc._record_result(protocol.make_task_result(
        db_tid, db_ag, "done", files={"database/schema.sql": "CREATE TABLE b(id INT);"},
    ))

    dur = gorev_durumlari(db_path)
    assert dur["backend"] == "in_progress"
    assert dur["frontend"] == "pending"
    assert dur["testing"] == "pending"
    routes = _routes(db_path, "backend")
    assert [(r[0], r[1], r[3]) for r in routes] == [
        ("agent_merve", "failed", "initial"),
        ("agent_okan", "sent", "reassign"),
    ]
    assert any(ag == "agent_okan" and p["context"].get("reassigned_from") == "agent_merve"
               for ag, p in sent)

    be_tid, _ = ids["backend"]
    cc._record_result(protocol.make_task_result(
        be_tid, "agent_okan", "done", files={"backend/app.py": "print('ok')\n"},
    ))
    assert gorev_durumlari(db_path)["backend"] == "done"
    assert gorev_durumlari(db_path)["frontend"] == "in_progress"
    cc.shutdown()


# ---------------------------------------------------------------- Ekip modu (TeamPool)

def test_ekip_modunda_basarisiz_bilgisayar_haric_tutulur(db_path):
    from test_team_pool import wait_for, worker
    cc = ControlCenter(db_path, master_url="http://127.0.0.1:8000", poll_interval=0.1)
    srv = panel.make_server("127.0.0.1", 0, db_path=db_path, control=cc)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cc.master_url = f"http://127.0.0.1:{srv.server_port}"
    cc.set_network("team")

    backend_attempts = []

    def rol(category):
        def run(t, ctx, llm):
            if category == "backend":
                backend_attempts.append(ctx.get("reassigned_from"))
                if not ctx.get("reassigned_from"):
                    return {"status": "failed", "error": "3 denemede geçerli kod üretilemedi"}
            return {"status": "done", "files": {f"{category}/x.txt": "ok"}}
        return SimpleNamespace(run=run)

    w1 = worker(cc.master_url, "esra", "qwen2.5-coder:7b")
    w2 = worker(cc.master_url, "merve", "gemma3:4b")
    for w in (w1, w2):
        w.runner.role_loader = rol
        w.start()
    try:
        assert wait_for(lambda: cc.pool.snapshot()["active"] == 2)
        info = cc.run("Online kütüphane sistemi geliştir", mode="ollama_yok")
        req_id = info["requirement_id"]

        def done():
            with sqlite3.connect(db_path) as conn:
                rows = conn.execute("SELECT category, status FROM tasks WHERE requirement_id = ?", (req_id,)).fetchall()
            return bool(rows) and all(st == "done" for _, st in rows)

        assert wait_for(done, 40)
        with sqlite3.connect(db_path) as conn:
            be_rows = conn.execute(
                """SELECT a.agent_name, tr.dispatch_status, tr.attempt_kind
                   FROM task_routing tr JOIN tasks t ON t.id = tr.task_id JOIN agents a ON a.id = tr.agent_id
                   WHERE t.requirement_id = ? AND t.category = 'backend' ORDER BY tr.id""",
                (req_id,),
            ).fetchall()
        assert len(be_rows) == 2
        assert be_rows[0][1:] == ("failed", "initial")
        assert be_rows[1][1:] == ("sent", "reassign")
        assert be_rows[0][0] != be_rows[1][0]  # başka bilgisayar aldı
        events = [e for e in cc.events.since(0) if e["kind"] == "reassign"]
        assert any(be_rows[0][0] in e["message"] and be_rows[1][0] in e["message"] and "aktarıldı" in e["message"]
                   for e in events)
    finally:
        w1.stop()
        w2.stop()
        cc.shutdown()
        srv.shutdown()
        srv.server_close()
        panel.RequirementHandler.control = None


# ---------------------------------------------------------------- Gerçek HTTP uçtan uca

def test_uctan_uca_basarisiz_gorev_ikinci_ajana_aktarilir(db_path, tmp_path):
    endpoints = {n: f"http://127.0.0.1:{_bos_port()}" for n in CATEGORIES}
    cc = ControlCenter(db_path, endpoints=endpoints, poll_interval=0.1, projects_dir=tmp_path / "projects")
    srv = panel.make_server("127.0.0.1", 0, db_path=db_path, control=cc)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cc.master_url = f"http://127.0.0.1:{srv.server_port}"

    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE agents SET coding_score=95, reasoning_score=80, context_score=80 WHERE agent_name='agent_merve'")
        conn.execute("UPDATE agents SET coding_score=88, reasoning_score=80, context_score=75 WHERE agent_name='agent_okan'")

    try:
        assert sorted(cc.start_local_agents()) == sorted(CATEGORIES)
        cc.poll_once()

        def rol(category):
            def run(t, ctx, llm):
                # agent_merve (ilk atanan) backend'i yapamasın; aktarılan ajan yapsın
                if category == "backend" and not ctx.get("reassigned_from"):
                    return {"status": "failed", "error": "3 denemede geçerli kod üretilemedi"}
                return {"status": "done", "files": {f"{category}/out.txt": f"ok:{category}"}}
            return SimpleNamespace(run=run)

        for local in cc.local.values():
            local.runner.role_loader = rol
            local.runner.llm_factory = lambda model: None

        cc.start_polling()
        cc.run(REQ, mode="ollama_yok")
        assert bekle(lambda: set(gorev_durumlari(db_path).values()) == {"done"}, sure=25), gorev_durumlari(db_path)

        routes = _routes(db_path, "backend")
        assert routes[0][0] == "agent_merve" and routes[0][1] == "failed"
        assert routes[1][0] == "agent_okan" and routes[1][1] == "sent" and routes[1][3] == "reassign"
        events = [e for e in cc.events.since(0) if e["kind"] == "reassign"]
        assert any("agent_merve" in e["message"] and "agent_okan" in e["message"] for e in events)
        assert (tmp_path / "projects" / "1" / "backend" / "out.txt").read_text(encoding="utf-8") == "ok:backend"
        from progress import requirement_progress
        with sqlite3.connect(db_path) as conn:
            prog = requirement_progress(conn)
        be_step = next(s for s in prog["steps"] if s["category"] == "backend")
        assert be_step["agent"] == "agent_okan"
        assert be_step["reassigned_from"] == "agent_merve"
        assert be_step["reassigned_to"] == "agent_okan"
        assert len(be_step["history"]) == 2
    finally:
        cc.shutdown()
        srv.shutdown()
        srv.server_close()
        panel.RequirementHandler.control = None


def test_uctan_uca_bagimli_gorev_sirasinda_kapanan_ajan_ikinci_ajana_aktarilir(db_path, tmp_path):
    """database sürerken agent_merve kapatılır; database bitince backend agent_okan'a aktarılır."""
    endpoints = {n: f"http://127.0.0.1:{_bos_port()}" for n in CATEGORIES}
    cc = ControlCenter(db_path, endpoints=endpoints, poll_interval=0.1, projects_dir=tmp_path / "projects")
    srv = panel.make_server("127.0.0.1", 0, db_path=db_path, control=cc)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cc.master_url = f"http://127.0.0.1:{srv.server_port}"

    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE agents SET coding_score=95, reasoning_score=80, context_score=80 WHERE agent_name='agent_merve'")
        conn.execute("UPDATE agents SET coding_score=88, reasoning_score=80, context_score=75 WHERE agent_name='agent_okan'")

    db_started = threading.Event()
    allow_db_finish = threading.Event()
    try:
        assert sorted(cc.start_local_agents()) == sorted(CATEGORIES)
        cc.poll_once()

        def rol(category):
            def run(t, ctx, llm):
                if category == "database":
                    db_started.set()
                    allow_db_finish.wait(10)
                return {"status": "done", "files": {f"{category}/out.txt": f"ok:{category}"}}
            return SimpleNamespace(run=run)

        for local in cc.local.values():
            local.runner.role_loader = rol
            local.runner.llm_factory = lambda model: None

        cc.start_polling()
        cc.run(REQ, mode="ollama_yok")
        assert db_started.wait(10)
        cc.set_power("agent_merve", False)  # database bitmeden backend ajanı kapandı
        allow_db_finish.set()

        assert bekle(lambda: set(gorev_durumlari(db_path).values()) == {"done"}, sure=25), gorev_durumlari(db_path)
        routes = _routes(db_path, "backend")
        assert [(r[0], r[1], r[3]) for r in routes] == [
            ("agent_merve", "failed", "initial"),
            ("agent_okan", "sent", "reassign"),
        ]
    finally:
        allow_db_finish.set()
        cc.shutdown()
        srv.shutdown()
        srv.server_close()
        panel.RequirementHandler.control = None

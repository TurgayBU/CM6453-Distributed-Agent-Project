"""S4-06 Loop Guard: sonsuz hata / yeniden üretim döngüsü tespiti ve engelleme testleri."""
import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
DB_DIR = ROOT / "worker-agents" / "database-agent" / "db"
if str(DB_DIR) not in sys.path:
    sys.path.insert(0, str(DB_DIR))

import code_review  # noqa: E402
from conflict_resolution import _requeue  # noqa: E402
from control_center import ControlCenter  # noqa: E402
from failure_types import AGENT_OFFLINE, LLM_UNREACHABLE, VALIDATION_FAILED  # noqa: E402
from loop_guard import check_recovery_allowed, consecutive_same_failures, normalize_error  # noqa: E402
from migrate_reassign import add_reassign_columns  # noqa: E402
from shared import protocol  # noqa: E402
from team_pool import TeamPool  # noqa: E402

from test_communication_flow import db_path, gorev_durumlari  # noqa: F401
from test_reassign_flow import _routes, _setup_run  # noqa: E401
from test_team_pool import Clock, SCORES, task as pool_task  # noqa: E401


def test_normalize_error_temizler():
    raw = "[llm_unreachable] agent_merve Ollama'ya bağlanılamadı — agent_merve bilgisayarında Ollama'yı başlatın."
    assert normalize_error(raw) == "<agent> ollama'ya bağlanılamadı"
    raw_pool = "ekip/esra-pc ajanına ulaşılamadı: timeout"
    assert normalize_error(raw_pool) == "<agent> ajanına ulaşılamadı: timeout"


def test_check_recovery_allowed_sinirlari_uygular():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE agents (id INTEGER PRIMARY KEY, agent_name TEXT)")
    conn.execute(
        "CREATE TABLE task_routing (id INTEGER PRIMARY KEY, task_id INTEGER, agent_id INTEGER, "
        "failure_type TEXT, error_message TEXT, attempt_kind TEXT DEFAULT 'initial')"
    )
    conn.executemany("INSERT INTO agents (id, agent_name) VALUES (?, ?)", [(1, "agent_merve"), (2, "agent_okan")])
    conn.executemany(
        "INSERT INTO task_routing (task_id, agent_id, failure_type, error_message) VALUES (?, ?, ?, ?)",
        [
            (1, 1, LLM_UNREACHABLE, "Ollama'ya bağlanılamadı"),
            (1, 1, LLM_UNREACHABLE, "Ollama'ya bağlanılamadı"),
            (1, 2, LLM_UNREACHABLE, "Ollama'ya bağlanılamadı"),
        ],
    )

    d_cycle = check_recovery_allowed(
        conn, 1, VALIDATION_FAILED, "x", target_agent="agent_merve", is_reassign=True
    )
    assert not d_cycle.allowed and d_cycle.code == "cycle_detected"

    d_streak = check_recovery_allowed(
        conn, 1, LLM_UNREACHABLE, "Ollama'ya bağlanılamadı", max_total_attempts=10, max_same_failure=3
    )
    assert not d_streak.allowed and d_streak.code == "repeated_failure"

    d_total = check_recovery_allowed(
        conn, 1, VALIDATION_FAILED, "yeni hata", max_total_attempts=3, max_same_failure=10
    )
    assert not d_total.allowed and d_total.code == "max_total_attempts"


def test_surekli_validation_failed_tum_ajanlarda_sonlanir(db_path):
    """Tüm aday ajanlar sürekli validation_failed döndürse bile görev max_reassignments
    içinde durur, hiçbir ajan iki kez denenmez ve bağımlılar failed olur."""
    _, ids = _setup_run(db_path)
    sent = []
    cc = ControlCenter(db_path, master_url="http://127.0.0.1:8000")
    cc.max_reassignments = 2
    cc._client_for = lambda rid: (lambda agent, payload: sent.append((agent, payload)) or True)
    cc.poll_once = lambda: {}

    db_tid, db_ag = ids["database"]
    cc._record_result(protocol.make_task_result(db_tid, db_ag, "done"))
    be_tid, first_ag = ids["backend"]

    used_agents = [first_ag]
    for idx in range(5):
        current = used_agents[-1]
        res = cc._record_result(protocol.make_task_result(
            be_tid, current, "failed",
            error=f"3 denemede geçerli kod üretilemedi; tur {idx}",
        ))
        if res.get("reassign"):
            used_agents.append(res["reassign"]["to_agent"])
        else:
            break

    assert len(used_agents) == 3  # 1 initial + 2 reassign
    assert len(set(used_agents)) == 3  # aynı ajana asla geri dönülmedi
    dur = gorev_durumlari(db_path)
    assert dur["backend"] == "failed"
    assert dur["frontend"] == "failed"
    assert dur["testing"] == "failed"
    assert dur["integration"] == "failed"
    cc.shutdown()


def test_gecici_hata_carpimsal_patlamasi_max_total_attempts_ile_kesilir(db_path):
    """Eski tasarımda 3 ajan × (1 + 3 retry) = 12 denemeye kadar çıkabilen geçici hata
    zinciri, Loop Guard max_total_attempts ile üst sınırda kesilir."""
    _, ids = _setup_run(db_path)
    cc = ControlCenter(db_path, master_url="http://127.0.0.1:8000")
    cc.max_retries = 3
    cc.retry_backoff = 0.0
    cc.max_reassignments = 2
    cc.max_total_attempts = 6
    cc.max_same_failure = 10  # yalnızca max_total_attempts sınırını test et
    cc._client_for = lambda rid: (lambda agent, payload: True)
    cc.poll_once = lambda: {}

    db_tid, db_ag = ids["database"]
    cc._record_result(protocol.make_task_result(db_tid, db_ag, "done"))
    be_tid, current = ids["backend"]

    steps = 0
    for idx in range(20):
        steps += 1
        res = cc._record_result(protocol.make_task_result(
            be_tid, current, "failed", error=f"Ollama'ya bağlanılamadı #{idx}",
        ))
        if res.get("retry"):
            cc.process_retries()
        elif res.get("reassign"):
            current = res["reassign"]["to_agent"]
            cc.process_retries()
        else:
            break

    assert steps == 6
    assert len(_routes(db_path, "backend")) == 6
    assert gorev_durumlari(db_path)["backend"] == "failed"
    assert any(e["kind"] == "loop_guard" and e["detail"].get("guard_code") == "max_total_attempts"
               for e in cc.events.since(0))
    cc.shutdown()


def test_ardisik_ayni_hata_loop_guard_tetikler(db_path):
    """Farklı ajanlarda bile aynı hata mesajı art arda `max_same_failure` kez
    tekrarlanırsa döngü koruması devreye girer ve üretimi keser."""
    _, ids = _setup_run(db_path)
    cc = ControlCenter(db_path, master_url="http://127.0.0.1:8000")
    cc.max_retries = 2
    cc.retry_backoff = 0.0
    cc.max_reassignments = 2
    cc.max_total_attempts = 10
    cc.max_same_failure = 3
    cc._client_for = lambda rid: (lambda agent, payload: True)
    cc.poll_once = lambda: {}

    db_tid, db_ag = ids["database"]
    cc._record_result(protocol.make_task_result(db_tid, db_ag, "done"))
    be_tid, current = ids["backend"]

    for _ in range(10):
        res = cc._record_result(protocol.make_task_result(
            be_tid, current, "failed", error="Ollama'ya bağlanılamadı",
        ))
        if res.get("retry"):
            cc.process_retries()
        elif res.get("reassign"):
            current = res["reassign"]["to_agent"]
            cc.process_retries()
        else:
            break

    assert len(_routes(db_path, "backend")) == 3
    assert gorev_durumlari(db_path)["backend"] == "failed"
    guard_events = [e for e in cc.events.since(0) if e["kind"] == "loop_guard"]
    assert guard_events and guard_events[0]["detail"]["guard_code"] == "repeated_failure"
    cc.shutdown()


def test_ekip_modunda_retry_sayaci_makine_degisince_sifirlanmaz(db_path):
    """Ekip modunda geçici hatalar farklı makinelere gitse bile task-bazlı
    max_retries içinde kalır; N × MAX_TASK_RETRIES patlaması yaşanmaz."""
    cc = ControlCenter(db_path, master_url="http://127.0.0.1:8000")
    cc.set_network("team")
    cc.max_retries = 2
    cc.retry_backoff = 0.0
    cc.max_reassignments = 0  # sadece retry sayacını izle
    cc.max_total_attempts = 10
    cc.max_same_failure = 10
    cc.poll_once = lambda: {}

    cc.pool.touch("esra", "iyi-model")
    cc.pool.touch("merve", "zayif-model")
    cc.pool.touch("okan", "zayif-model")

    with sqlite3.connect(db_path) as conn:
        cc._ensure_pool_agent(conn)
        conn.execute("INSERT INTO requirements (requirement_text) VALUES ('test')")
        req_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        pool_id = conn.execute("SELECT id FROM agents WHERE agent_name='ekip'").fetchone()[0]
        conn.execute(
            "INSERT INTO tasks (task_id, requirement_id, category, title, description, status) "
            "VALUES ('t-team', ?, 'backend', 'API', 'D', 'in_progress')",
            (req_id,),
        )
        t_row = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        payload = {"task_id": "t-team", "task_type": "backend", "title": "API", "description": "D", "context": {}}
        conn.execute(
            "INSERT INTO task_routing (task_id, agent_id, payload, dispatch_status, attempt_kind) "
            "VALUES (?, ?, ?, 'sent', 'initial')",
            (t_row, pool_id, json.dumps(payload)),
        )
        conn.commit()

    def send(target, pl):
        return True

    cc._client_for = lambda rid: send

    # Her adımda task_routing'deki agent farklı ekip makinesine güncellense bile toplam retry <= 2
    outcomes = []
    for idx, m_name in enumerate(("ekip/esra", "ekip/merve", "ekip/okan")):
        with sqlite3.connect(db_path) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO agents (agent_name, category, status) VALUES (?, 'backend', 'online')",
                (m_name,),
            )
            ag_id = conn.execute("SELECT id FROM agents WHERE agent_name=?", (m_name,)).fetchone()[0]
            conn.execute(
                "UPDATE task_routing SET agent_id = ? WHERE id = "
                "(SELECT MAX(id) FROM task_routing WHERE task_id = ?)",
                (ag_id, t_row),
            )
            conn.commit()
        res = cc._record_result(protocol.make_task_result(
            "t-team", m_name, "failed", error=f"Ollama'ya bağlanılamadı #{idx}",
        ))
        outcomes.append(bool(res.get("retry")))
        if res.get("retry"):
            cc.process_retries()

    assert outcomes == [True, True, False]
    assert gorev_durumlari(db_path)["backend"] == "failed"
    cc.shutdown()


def test_team_pool_reclaim_siniri_ve_cancel_sonsuz_donguyu_engeller(db_path):
    """Kopup tekrar bağlanan makine aynı görevi geri alamaz; max_reclaims aşılınca
    görev havuzdan düşer ve ControlCenter görevi + bağımlıları failed yapar."""
    clock = Clock()
    pool = TeamPool(model_scores=SCORES, offline_after=15, clock=clock, max_reclaims=2)
    pool.touch("esra", "iyi-model")
    pool.touch("okan", "zayif-model")
    assert pool.assign(pool_task("T-LOOP")) == "esra"
    assert pool.next_for("esra")[0]["task_id"] == "T-LOOP"

    # 1. kopuş: esra düşer; okan meşgulken görev havuza geri alınır, esra dönse bile alamaz
    clock.t += 20
    pool.touch("okan", "zayif-model")
    assert pool.next_for("okan", busy=True) == (None, False)
    pool.touch("esra", "iyi-model")
    assert pool.next_for("esra") == (None, False)
    assert pool.next_for("okan", busy=False)[0]["task_id"] == "T-LOOP"

    # 2. kopuş: okan da düşer, görev beklemeye döner
    clock.t += 20
    pool.touch("melisa", "zayif-model")
    assert pool.next_for("melisa")[0]["task_id"] == "T-LOOP"

    # 3. kopuş (> max_reclaims=2): görev artık kuyruğa geri konmaz
    clock.t += 20
    pool.touch("merve", "zayif-model")
    assert pool.next_for("merve") == (None, False)
    exhausted = pool.drain_exhausted_reclaims()
    assert len(exhausted) == 1 and exhausted[0]["task_id"] == "T-LOOP"

    # ControlCenter.check_exhausted_reclaims() görevi ve bağımlıları failed yapar, loop_guard yazar
    cc = ControlCenter(db_path, master_url="http://127.0.0.1:8000")
    cc.set_network("team")
    _, ids = _setup_run(db_path)
    be_tid, _ = ids["backend"]
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE tasks SET status = 'in_progress' WHERE task_id = ?", (be_tid,))
        conn.commit()
    cc.pool.exhausted_reclaims.append({
        "task_id": be_tid, "category": "backend", "agent_name": "ekip/esra",
        "reclaim_count": 3, "max_reclaims": 2, "payload": {"task_id": be_tid},
    })
    cc.pool.waiting.append({"task_id": be_tid, "category": "backend"})
    handled = cc.check_exhausted_reclaims()
    assert len(handled) == 1
    assert gorev_durumlari(db_path)["backend"] == "failed"
    assert gorev_durumlari(db_path)["frontend"] == "failed"
    assert cc.pool.snapshot()["waiting"] == 0
    assert any(e["kind"] == "loop_guard" and e["detail"].get("guard_code") == "max_pool_reclaims"
               for e in cc.events.since(0))
    cc.shutdown()


def test_rework_sirasinda_ajan_kaybolursa_reassign_dongusune_girmez(db_path, tmp_path):
    """Code review düzeltmesi sürerken ajan çevrimdışı kalırsa S4-06 aktarım döngüsü
    başlatılmaz; incelenmiş önceki sürüm accepted_with_issues olarak kabul edilir."""
    endpoints = {
        "agent_esra": "http://127.0.0.1:8103",
        "agent_merve": "http://127.0.0.1:8102",
        "agent_melisa": "http://127.0.0.1:8101",
        "agent_okan": "http://127.0.0.1:8104",
        "agent_ilayda": "http://127.0.0.1:8105",
    }
    cc = ControlCenter(db_path, endpoints=endpoints, projects_dir=tmp_path / "p", master_url="http://127.0.0.1:8000")
    cc._client_for = lambda rid: (lambda agent, payload: True)
    cc.poll_once = lambda: {}
    _, ids = _setup_run(db_path)
    be_tid, _ = ids["backend"]

    with sqlite3.connect(db_path) as conn:
        be_row = conn.execute("SELECT id FROM tasks WHERE task_id = ?", (be_tid,)).fetchone()[0]
        merve_id = conn.execute("SELECT id FROM agents WHERE agent_name = 'agent_merve'").fetchone()[0]
        conn.execute("UPDATE tasks SET status = 'in_progress' WHERE id = ?", (be_row,))
        conn.execute(
            "UPDATE task_routing SET dispatch_status = 'sent', sent_at = '2026-12-03T10:00:00' "
            "WHERE task_id = ?",
            (be_row,),
        )
        conn.execute(
            "INSERT INTO task_results (task_id, agent_id, output, result_status) VALUES (?, ?, ?, 'done')",
            (be_row, merve_id, json.dumps({"backend/app.py": "print('reviewed')\n"})),
        )
        review_id, _ = code_review.create_review(conn, be_row, "agent_melisa_review")
        code_review.finish_review(conn, review_id, "changes_requested", summary="sorun var")
        code_review.set_rework(conn, review_id, "sent")
        conn.commit()

    # check_lost_agents agent_merve'yi 3 kez offline görüp kayıp ilan etsin
    import control_center as cc_mod
    orig_check = cc_mod.check_agent
    cc_mod.check_agent = lambda url, timeout=1.5: "offline"
    try:
        cc.status = {n: "offline" if n == "agent_merve" else "online" for n in endpoints}
        cc.offline_tracker.missed["agent_merve"] = 2
        failed = cc.check_lost_agents()
    finally:
        cc_mod.check_agent = orig_check

    assert len(failed) == 1
    assert failed[0]["reassign"] is None
    assert gorev_durumlari(db_path)["backend"] == "done"
    assert gorev_durumlari(db_path)["frontend"] == "in_progress"
    assert len(_routes(db_path, "backend")) == 1  # başka ajana aktarılmadı
    with sqlite3.connect(db_path) as conn:
        rev_status, rework_status = conn.execute(
            "SELECT status, rework_status FROM code_reviews WHERE review_id = ?", (review_id,)
        ).fetchone()
    assert rev_status == "accepted_with_issues" and rework_status == "failed"
    cc.shutdown()


def test_s4_07_requeue_eski_reassign_metasini_temizler(db_path):
    _, ids = _setup_run(db_path)
    be_tid, _ = ids["backend"]
    with sqlite3.connect(db_path) as conn:
        add_reassign_columns(conn)
        row = conn.execute(
            """SELECT t.id, t.category, t.description, tr.id, tr.agent_id, tr.payload, a.agent_name
               FROM tasks t
               JOIN task_routing tr ON tr.task_id = t.id
               JOIN agents a ON a.id = tr.agent_id
               WHERE t.task_id = ?""",
            (be_tid,),
        ).fetchone()
        payload = json.loads(row[5])
        payload["context"] = {
            "requirement": "x",
            "reassigned_from": "agent_merve",
            "previous_error": "eski hata",
            "excluded_agents": ["agent_merve"],
            "reclaim_count": 2,
        }
        conn.execute(
            "UPDATE task_routing SET payload = ?, attempt_kind = 'reassign', reassigned_from_agent_id = 1 WHERE id = ?",
            (json.dumps(payload), row[3]),
        )
        conn.commit()
        refreshed = conn.execute(
            """SELECT t.id, t.category, t.description, tr.id, tr.agent_id, tr.payload, a.agent_name
               FROM tasks t
               JOIN task_routing tr ON tr.task_id = t.id
               JOIN agents a ON a.id = tr.agent_id
               WHERE t.id = ?""",
            (row[0],),
        ).fetchone()
        _requeue(conn, refreshed, ["GET /api/books missing"])
        conn.commit()
        new_payload_raw, attempt_kind, from_id = conn.execute(
            "SELECT payload, attempt_kind, reassigned_from_agent_id FROM task_routing WHERE id = ?",
            (row[3],),
        ).fetchone()

    ctx = json.loads(new_payload_raw)["context"]
    for key in ("reassigned_from", "previous_error", "excluded_agents", "reclaim_count"):
        assert key not in ctx
    assert ctx["requirement"] == "x"
    assert attempt_kind == "initial"
    assert from_id is None

"""S4-02: integration adımının sisteme bağlanması.

Bağımlılık sırası, görev bölme (5. görev), veritabanı migration'ı, proje klasörü ve
gerçek bir yapımda integration görevinin önceki dört adımın dosyalarıyla çalışması.
"""
import json
import socket
import sqlite3
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
DB_DIR = ROOT / "worker-agents" / "database-agent" / "db"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "master-agent"))
sys.path.insert(0, str(ROOT / "requirements-service"))
sys.path.insert(0, str(DB_DIR))

import task_dependencies as td  # noqa: E402
from control_center import ControlCenter  # noqa: E402
from migrate_integration import migrate_integration  # noqa: E402
from project_writer import collect_files, write_project  # noqa: E402
from seed_agents import AGENTS, seed_agents  # noqa: E402
from shared import config, protocol  # noqa: E402
from task_breakdown import INTEGRATION_TASK, break_down  # noqa: E402
import server as panel  # noqa: E402
from test_integration_role import APP, HTML, SCHEMA, TESTS  # noqa: E402

# "mock" dışındaki mod: Master görevleri sahte LLM ile böler (Ollama gerekmez), ajanlar
# görevi sahte modda geçiştirmez, rollerini gerçekten çalıştırır
REAL_ROLES = "ollama_yok"

LLM_TASKS = [
    {"category": c, "title": c, "description": "x", "priority": i,
     "weights": {"coding": 0.4, "reasoning": 0.4, "context": 0.2}}
    for i, c in enumerate(("frontend", "backend", "database", "testing"), start=1)
]


# ---------------------------------------------------------------- bağımlılık + görev bölme
def test_integration_runs_last_and_waits_for_everything():
    tasks = td.add_dependencies([dict(t) for t in LLM_TASKS] + [dict(INTEGRATION_TASK)])
    assert [t["category"] for t in td.order_tasks(tasks)][-1] == "integration"
    integ = next(t for t in tasks if t["category"] == "integration")
    # database da doğrudan bağımlılık: context'e schema.sql ancak böyle gelir
    assert integ["depends_on"] == ["database", "backend", "frontend", "testing"]
    for t in tasks:
        t["status"] = "done" if t["category"] in ("database", "backend", "frontend") else None
    assert [t["category"] for t in td.ready_tasks(tasks)] == ["testing"]  # integration bekliyor
    next(t for t in tasks if t["category"] == "testing")["status"] = "done"
    assert [t["category"] for t in td.ready_tasks(tasks)] == ["integration"]


def test_integration_without_testing_dependency_is_rejected():
    tasks = [dict(t) for t in LLM_TASKS] + [dict(INTEGRATION_TASK, depends_on=["backend"])]
    with pytest.raises(td.DependencyError, match="integration görevi database, frontend, testing"):
        td.add_dependencies(tasks)


class OneAnswerLLM:
    def __init__(self, tasks):
        self.answer = json.dumps({"tasks": tasks})

    def generate(self, prompt):
        return self.answer


def test_break_down_appends_integration_task():
    tasks = break_down(OneAnswerLLM(LLM_TASKS), "Kütüphane sistemi")
    assert [t["category"] for t in tasks] == ["frontend", "backend", "database", "testing", "integration"]
    assert tasks[-1]["weights"] == {"coding": 0.2, "reasoning": 0.6, "context": 0.2}
    assert tasks[-1]["weights"] is not INTEGRATION_TASK["weights"]  # şablon paylaşılmıyor


def test_break_down_keeps_integration_task_from_llm():
    llm_integ = dict(INTEGRATION_TASK, title="LLM'in entegrasyonu")
    tasks = break_down(OneAnswerLLM(LLM_TASKS + [llm_integ]), "Kütüphane sistemi")
    assert [t["title"] for t in tasks if t["category"] == "integration"] == ["LLM'in entegrasyonu"]


def test_integration_is_a_worker_category_everywhere():
    assert "integration" in protocol.WORKER_CATEGORIES
    assert AGENTS["agent_ilayda"] == "integration"
    assert config.AGENT_ENDPOINTS["agent_ilayda"] == "http://127.0.0.1:8105"
    assert config.TAILSCALE_ENDPOINTS["agent_ilayda"].endswith(":8105")
    msg = protocol.make_task_assign("t1", "integration", "Entegrasyon", "kontrol")
    assert msg["category"] == "integration"


# ---------------------------------------------------------------- migration
def _old_schema():
    """Bu sprintten önceki şema: category kısıtlarında 'integration' yok."""
    schema = (DB_DIR / "schema.sql").read_text(encoding="utf-8")
    old = schema.replace("        'integration',\n", "").replace(", 'integration')", ")")
    assert "'integration'" not in old
    return old


def _old_database(path):
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(_old_schema())
        for name, category in AGENTS.items():
            if category != "integration":
                conn.execute("INSERT INTO agents (agent_name, category) VALUES (?, ?)", (name, category))
        req = conn.execute("INSERT INTO requirements (requirement_text) VALUES ('Kütüphane')").lastrowid
        db_task = conn.execute("INSERT INTO tasks (task_id, requirement_id, category, title, description) "
                               "VALUES ('t-db', ?, 'database', 'Şema', 'x')", (req,)).lastrowid
        be_task = conn.execute("INSERT INTO tasks (task_id, requirement_id, category, title, description) "
                               "VALUES ('t-be', ?, 'backend', 'API', 'x')", (req,)).lastrowid
        conn.execute("INSERT INTO task_dependencies VALUES (?, ?)", (be_task, db_task))
        conn.execute("INSERT INTO task_routing (task_id, agent_id, payload) VALUES (?, 1, '{}')", (db_task,))
        conn.execute("INSERT INTO task_results (task_id, agent_id, result_status) VALUES (?, 1, 'done')",
                     (db_task,))
        with pytest.raises(sqlite3.IntegrityError):  # eski şema integration kabul etmez
            conn.execute("INSERT INTO agents (agent_name, category) VALUES ('x', 'integration')")


def test_migration_adds_integration_and_keeps_data(tmp_path):
    path = tmp_path / "old.db"
    _old_database(path)
    assert migrate_integration(path, verbose=False) == ["agents", "tasks"]
    assert migrate_integration(path, verbose=False) == []  # tekrar çalıştırmak güvenli
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        counts = [conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in ("agents", "tasks", "task_dependencies", "task_routing", "task_results")]
        assert counts == [len(AGENTS) - 1, 2, 1, 1, 1]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        req = conn.execute("SELECT id FROM requirements").fetchone()[0]
        conn.execute("INSERT INTO agents (agent_name, category) VALUES ('agent_ilayda', 'integration')")
        conn.execute("INSERT INTO tasks (task_id, requirement_id, category, title, description) "
                     "VALUES ('t-in', ?, 'integration', 'Entegrasyon', 'x')", (req,))
        # yabancı anahtarlar yeni tasks tablosunu gösteriyor: silme zinciri çalışıyor
        conn.execute("DELETE FROM requirements")
        assert conn.execute("SELECT COUNT(*) FROM task_results").fetchone()[0] == 0


def test_start_upgrades_existing_database(tmp_path, monkeypatch):
    import import_model_scores
    import start
    path = tmp_path / "agents.db"
    _old_database(path)
    monkeypatch.setattr(import_model_scores, "DATABASE_PATH", path)
    assert start.prepare_database(path, fresh=False) == "mevcut veritabanı kullanılıyor"
    with sqlite3.connect(path) as conn:
        row = conn.execute("SELECT category, model_name, coding_score FROM agents "
                           "WHERE agent_name = 'agent_ilayda'").fetchone()
    assert row == ("integration", "gemma3:4b", 76)


# ---------------------------------------------------------------- proje klasörü
def _db(tmp_path):
    path = tmp_path / "agents.db"
    with sqlite3.connect(path) as conn:
        conn.executescript((DB_DIR / "schema.sql").read_text(encoding="utf-8"))
        seed_agents(conn)
        conn.execute("UPDATE agents SET coding_score=75, reasoning_score=75, context_score=75")
    return path


def test_failed_integration_report_is_written_but_failed_code_is_not(tmp_path):
    with sqlite3.connect(_db(tmp_path)) as conn:
        req = conn.execute("INSERT INTO requirements (requirement_text) VALUES ('Kütüphane')").lastrowid
        for task_id, category, status, files in (
                ("t-be", "backend", "failed", {"backend/app.py": "bozuk"}),
                ("t-in", "integration", "failed", {"integration/report.md": "# Rapor"})):
            row = conn.execute("INSERT INTO tasks (task_id, requirement_id, category, title, description, "
                               "status) VALUES (?, ?, ?, 't', 'x', ?)", (task_id, req, category, status)).lastrowid
            conn.execute("INSERT INTO task_results (task_id, agent_id, result_status, output) "
                         "VALUES (?, 1, ?, ?)", (row, status, json.dumps(files)))
        assert collect_files(conn, req) == {"integration/report.md": "# Rapor"}
        written = write_project(conn, req, tmp_path / "projects")
    readme = (tmp_path / "projects" / str(req) / "README.md").read_text(encoding="utf-8")
    assert "integration/report.md" in written["files"] and "integration/report.md" in readme


# ---------------------------------------------------------------- uçtan uca (gerçek rol)
def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait(cond, timeout=30.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def build(tmp_path):
    """Panel + beş yerel ajan. Dört ajanın rolü sahte (hazır dosya döner); integration
    ajanı gerçek role.py'yi çalıştırır."""
    db_path = _db(tmp_path)
    # S4-04: review ajanı başlatılmaz (inceleme atlanır); inceleme akışı test_review_pipeline.py'de
    names = [n for n, c in AGENTS.items() if c in protocol.WORKER_CATEGORIES and c != "review"]
    cc = ControlCenter(db_path, endpoints={n: f"http://localhost:{_free_port()}" for n in names},
                       projects_dir=tmp_path / "projects")
    srv = panel.make_server("127.0.0.1", 0, db_path=db_path, control=cc)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cc.master_url = f"http://127.0.0.1:{srv.server_port}"
    files = {"database": {"database/schema.sql": SCHEMA}, "backend": {"backend/app.py": APP},
             "frontend": {"frontend/index.html": HTML}, "testing": {"testing/test_app.py": TESTS}}
    seen = {}

    def fake_roles(category):
        import task_runner
        if category == "integration":
            real = task_runner.load_role("integration")

            def run(task, ctx, llm):
                seen.update(ctx)
                return real.run(task, ctx, llm)
            return SimpleNamespace(run=run)
        def run(t, ctx, llm):
            if category == "frontend" and "S4-07 REVISION:" in t.get("description", ""):
                seen["revision_description"] = t["description"]
                if seen.get("fix_frontend"):
                    return {"status": "done", "files": {"frontend/index.html": HTML}}
            return {"status": "done", "files": dict(files[category])}
        return SimpleNamespace(run=run)

    try:
        assert sorted(cc.start_local_agents()) == sorted(names)
        for local in cc.local.values():
            local.runner.role_loader = fake_roles
            local.runner.llm_factory = lambda model: None  # integration modelsiz çalışır
        cc.poll_once()
        yield cc, db_path, files, seen, tmp_path / "projects"
    finally:
        cc.shutdown()
        srv.shutdown()
        srv.server_close()
        panel.RequirementHandler.control = None


def _statuses(db_path):
    with sqlite3.connect(db_path) as conn:
        return dict(conn.execute("SELECT category, status FROM tasks"))


def _wait_integration(db_path, projects, requirement_id):
    """Integration sonucu kaydedilip rapor proje klasörüne yazılana kadar bekler.
    (Görev "done" olduktan hemen sonra sonuç ve dosyalar yazılır.)"""
    report = projects / str(requirement_id) / "integration" / "report.md"
    assert _wait(lambda: _integration_result(db_path) is not None and report.exists())
    return report.read_text(encoding="utf-8")


def _integration_result(db_path):
    with sqlite3.connect(db_path) as conn:
        return conn.execute(
            """SELECT r.result_status, r.summary, r.error_message FROM task_results r
               JOIN tasks t ON t.id = r.task_id WHERE t.category = 'integration' ORDER BY r.id DESC""").fetchone()


def test_build_has_five_steps_and_integration_checks_all_files(build):
    cc, db_path, files, seen, projects = build
    result = cc.run("Online kütüphane sistemi geliştir", mode=REAL_ROLES)
    assert result["sent"] == 1 and result["waiting"] == 4
    report = _wait_integration(db_path, projects, result["requirement_id"])
    assert _statuses(db_path) == {c: "done" for c in
                                  ("database", "backend", "frontend", "testing", "integration")}
    # integration önceki dört adımın dosyalarını context ile aldı (schema.sql dahil)
    assert sorted(seen["files"]) == ["backend/app.py", "database/schema.sql",
                                     "frontend/index.html", "testing/test_app.py"]
    assert _integration_result(db_path)[:2] == ("done", "5/5 kontrol geçti")
    assert "Tüm kontroller geçti" in report


def test_build_reports_concrete_mismatch(build):
    cc, db_path, files, seen, projects = build
    files["frontend"]["frontend/index.html"] = HTML.replace(
        'api("GET", "/api/members");', 'fetch(API_BASE + "/api/authors");')
    result = cc.run("Online kütüphane sistemi geliştir", mode=REAL_ROLES)
    path = projects / str(result["requirement_id"]) / "integration" / "report.md"
    assert _wait(lambda: path.exists() and "**unresolved**" in path.read_text(encoding="utf-8"))
    report = path.read_text(encoding="utf-8")
    status, summary, error = _integration_result(db_path)
    assert status == "failed" and summary == "4/5 kontrol geçti, 1 uyumsuzluk"
    # S4-05: hata mesajı türü ve ipucuyla birlikte kaydedilir
    assert error.startswith("[integration_mismatch] frontend GET /api/authors çağırıyor, "
                            "backend'de böyle bir endpoint yok")
    assert "integration/report.md" in error
    assert "frontend GET /api/authors çağırıyor" in report
    events = [e["message"] for e in cc.events.since(0) if e["kind"] == "result"]
    assert any("integration başarısız [integration_mismatch]: frontend GET /api/authors" in m
               for m in events)



def test_s407_endpoint_revision_resolves(build):
    cc, db_path, files, seen, projects = build
    seen['fix_frontend'] = True
    files['frontend']['frontend/index.html'] = HTML.replace('"POST", "/api/books"', '"POST", "/api/book"')
    result = cc.run("Online kütüphane sistemi geliştir", mode=REAL_ROLES)
    path = projects / str(result['requirement_id']) / 'integration' / 'report.md'
    assert _wait(lambda: path.exists() and '**resolved**' in path.read_text(encoding='utf-8'))
    assert 'POST /api/book' in seen['revision_description']
    assert _statuses(db_path)['integration'] == 'done'
    assert 'detected → sent back → resolved' in path.read_text(encoding='utf-8')
    assert (path.parent.parent / 'frontend/index.html').read_text(encoding='utf-8') == HTML
    from conflict_resolution import conflict_records
    with sqlite3.connect(db_path) as conn:
        assert conflict_records(conn, result['requirement_id'])[0]['status'] == 'resolved'

def test_results_arriving_together_do_not_lose_files(build, monkeypatch):
    """Frontend ve testing aynı anda biterse iki TASK_RESULT paralel işlenir. Biri, diğerinin
    görevini "done" görüp sonucu henüz kaydedilmeden integration'ı eksik dosyalarla
    göndermemeli. Kaydetme yavaşlatılarak bu sıralama zorlanır."""
    import control_center
    cc, db_path, files, seen, projects = build
    real = control_center.save_and_dispatch_ready

    def slow_save(conn, message, send, **kwargs):  # kwargs: S4-05 fail_dependents
        time.sleep(0.3)
        return real(conn, message, send, **kwargs)

    monkeypatch.setattr(control_center, "save_and_dispatch_ready", slow_save)
    result = cc.run("Online kütüphane sistemi geliştir", mode=REAL_ROLES)
    _wait_integration(db_path, projects, result["requirement_id"])
    assert sorted(seen["files"]) == ["backend/app.py", "database/schema.sql",
                                     "frontend/index.html", "testing/test_app.py"]
    with sqlite3.connect(db_path) as conn:  # integration bir kez gönderildi
        assert conn.execute("""SELECT COUNT(*) FROM task_routing tr JOIN tasks t ON t.id = tr.task_id
                               WHERE t.category = 'integration'""").fetchone()[0] == 1


# ---------------------------------------------------------------- Windows: localhost gecikmesi
def test_local_addresses_use_ipv4_not_localhost():
    """Windows'ta "localhost" önce IPv6'yı (::1) dener; yalnızca IPv4'te dinleyen ajanlara ve
    Ollama'ya her istek ~2 sn gecikir. Panel ajanları sürekli yokladığı için sonuç işleme 10 sn'yi
    aşıyor, ajan sonucu tekrar gönderiyordu. Yerel adresler 127.0.0.1 olmalı."""
    from urllib.parse import urlparse
    from llm_client import OllamaClient
    urls = list(config.AGENT_ENDPOINTS.values()) + list(config.TAILSCALE_ENDPOINTS.values())
    assert all(urlparse(u).hostname != "localhost" for u in urls)
    assert urlparse(config.OLLAMA_HOST).hostname == "127.0.0.1"
    assert urlparse(OllamaClient("m").base_url).hostname == "127.0.0.1"


def test_server_ignores_client_that_hung_up():
    """Ajan zaman aşımına uğrayıp bağlantıyı kapattıysa cevap yazılamaz; bu hata dökümü basmamalı."""
    class HungUp:
        def write(self, data):
            raise ConnectionAbortedError(10053, "bağlantı iptal edildi")

    handler = object.__new__(panel.RequirementHandler)
    handler.send_response = lambda status: None
    handler.send_header = lambda *args: None
    handler.end_headers = lambda: None
    handler._cors = lambda: None
    handler.wfile = HungUp()
    handler._send_json(200, {"ok": True})  # istisna fırlatmamalı
    assert handler.close_connection is True


def test_s407_collision_preserves_both_and_reports(tmp_path):
    from conflict_resolution import conflict_records
    with sqlite3.connect(_db(tmp_path)) as conn:
        req = conn.execute("INSERT INTO requirements (requirement_text) VALUES ('Collision')").lastrowid
        for category, content in [('database', 'first'), ('backend', 'second')]:
            row = conn.execute("INSERT INTO tasks (task_id,requirement_id,category,title,description,status) VALUES (?,?,?,'t','x','done')", (category, req, category)).lastrowid
            conn.execute("INSERT INTO task_results (task_id,agent_id,result_status,output) VALUES (?,1,'done',?)", (row, json.dumps({'shared.txt': content})))
        files = collect_files(conn, req)
        assert files['shared.txt'] == 'first'
        assert files['shared.backend-collision.txt'] == 'second'
        assert 'File collision: shared.txt' in files['integration/report.md']
        assert conflict_records(conn, req)[0]['status'] == 'resolved'


def test_sozlesmedeki_eksik_uc_icin_duzeltme_backende_gider():
    """Yapım 22: backend POST /api/members'ı yazamadı; çakışma frontend'e gönderildi, çözülmedi."""
    import conflict_resolution as cr
    contract = {cr._route("GET", "/api/members"), cr._route("POST", "/api/members"),
                cr._route("DELETE", "/api/members/<id>")}
    findings = [("endpoints", "frontend",
                 "frontend POST /api/members çağırıyor, backend /api/members yolunda yalnızca GET kabul ediyor"),
                ("endpoints", "frontend", "frontend DELETE /api/members/* çağırıyor, backend'de böyle bir endpoint yok"),
                ("endpoints", "frontend", "frontend POST /api/member çağırıyor, backend'de böyle bir endpoint yok")]
    owners = [o for _, o, _ in cr._blame_backend_for_contract_endpoints(findings, contract)]
    assert owners == ["backend", "backend", "frontend"]   # sözleşmede olmayan adres frontend'in hatası

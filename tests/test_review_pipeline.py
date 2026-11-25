"""S4-04: Code Review Agent'ın yapıma bağlanması.

Gerçek HTTP üzerinden panel + altı yerel ajan çalışır. Kodu yazan dört ajanın rolü sahtedir
(sırayla verilen çıktıları döner); review ajanı gerçek role.py'yi sahte bir modelle,
integration ajanı gerçek role.py'yi modelsiz çalıştırır.
"""
import json
import sqlite3
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
DB_DIR = ROOT / "worker-agents" / "database-agent" / "db"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "master-agent"))
sys.path.insert(0, str(ROOT / "requirements-service"))
sys.path.insert(0, str(DB_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import code_review  # noqa: E402
from control_center import ControlCenter  # noqa: E402
from migrate_review import migrate_review  # noqa: E402
from progress import requirement_progress, task_output  # noqa: E402
from result_receiver import expire_overdue  # noqa: E402
from seed_agents import AGENTS, seed_agents  # noqa: E402
from shared import config, protocol  # noqa: E402
import server as panel  # noqa: E402
from test_integration_pipeline import REAL_ROLES, _free_port, _wait  # noqa: E402
from test_integration_role import APP, SCHEMA, TESTS  # noqa: E402
from test_review_role import APP_FIXED, HTML_FIXED, FakeLLM  # noqa: E402

CATEGORIES = ("database", "backend", "frontend", "testing", "integration")
CLEAN = {"database": {"database/schema.sql": SCHEMA}, "backend": {"backend/app.py": APP_FIXED},
         "frontend": {"frontend/index.html": HTML_FIXED}, "testing": {"testing/test_app.py": TESTS}}


def _db(tmp_path):
    path = tmp_path / "agents.db"
    with sqlite3.connect(path) as conn:
        conn.executescript((DB_DIR / "schema.sql").read_text(encoding="utf-8"))
        seed_agents(conn)
        conn.execute("UPDATE agents SET coding_score=75, reasoning_score=75, context_score=75")
    return path


class Build:
    """Panel + yerel ajanlar. outputs[kategori]: sırayla dönülecek sonuçlar (son eleman
    tekrarlanır); calls[kategori]: ajanın aldığı (açıklama, context) listesi."""

    def __init__(self, tmp_path, with_review=True, review_role=None):
        self.db_path = _db(tmp_path)
        self.projects = tmp_path / "projects"
        self.outputs = {c: [{"status": "done", "files": dict(f)}] for c, f in CLEAN.items()}
        self.calls = {c: [] for c in CLEAN}
        self.lock = threading.Lock()
        names = [n for n, c in AGENTS.items() if c in protocol.WORKER_CATEGORIES
                 and (with_review or c != "review")]
        self.cc = ControlCenter(self.db_path,
                                endpoints={n: f"http://127.0.0.1:{_free_port()}" for n in names},
                                projects_dir=self.projects)
        self.srv = panel.make_server("127.0.0.1", 0, db_path=self.db_path, control=self.cc)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.cc.master_url = f"http://127.0.0.1:{self.srv.server_port}"
        self.review_role = review_role
        assert sorted(self.cc.start_local_agents()) == sorted(names)
        for local in self.cc.local.values():
            local.runner.role_loader = self._role
            local.runner.llm_factory = (lambda model: FakeLLM()) if local.category == "review" \
                else (lambda model: None)
        self.cc.poll_once()

    def _role(self, category):
        import task_runner
        if category == "review" and self.review_role is not None:
            return self.review_role
        if category in ("integration", "review"):
            return task_runner.load_role(category)

        def run(task, ctx, llm):
            with self.lock:
                self.calls[category].append((task["description"], ctx))
                queue = self.outputs[category]
                out = queue.pop(0) if len(queue) > 1 else queue[0]
            return json.loads(json.dumps(out))
        return SimpleNamespace(run=run)

    def run(self):
        result = self.cc.run("Online kütüphane sistemi geliştir", mode=REAL_ROLES)
        self.requirement_id = result["requirement_id"]
        return result

    def wait_done(self, timeout=60):
        assert _wait(lambda: self.statuses().get("integration") in ("done", "failed")
                     and self.integration_written(), timeout), self.statuses()

    def integration_written(self):
        return (self.projects / str(self.requirement_id) / "integration" / "report.md").exists()

    def statuses(self):
        with sqlite3.connect(self.db_path) as conn:
            return dict(conn.execute("SELECT category, status FROM tasks"))

    def reviews(self, category):
        with sqlite3.connect(self.db_path) as conn:
            return conn.execute(
                """SELECT r.round, r.status, r.rework_status, r.serious_count, r.agent_name
                   FROM code_reviews r JOIN tasks t ON t.id = r.task_id
                   WHERE t.category = ? ORDER BY r.id""", (category,)).fetchall()

    def events(self, kind=None):
        return [e["message"] for e in self.cc.events.since(0) if kind is None or e["kind"] == kind]

    def close(self):
        self.cc.shutdown()
        self.srv.shutdown()
        self.srv.server_close()
        panel.RequirementHandler.control = None


@pytest.fixture
def make_build(tmp_path):
    builds = []

    def factory(**kwargs):
        b = Build(tmp_path, **kwargs)
        builds.append(b)
        return b
    yield factory
    for b in builds:
        b.close()


# ---------------------------------------------------------------- temiz kod
def test_every_code_step_is_reviewed_before_its_dependents(make_build):
    b = make_build()
    b.run()
    b.wait_done()
    assert b.statuses() == {c: "done" for c in CATEGORIES}
    for category in CLEAN:
        assert b.reviews(category) == [(1, "approved", None, 0, "agent_melisa_review")]
    # bağımlı görevler incelenen çıktıyla gönderildi, her biri bir kez
    assert [ctx["files"]["backend/app.py"] for _, ctx in b.calls["frontend"]] == [APP_FIXED]
    assert len(b.calls["backend"]) == 1
    events = b.events("review")
    assert sum("Kod incelemesi → agent_melisa_review" in m for m in events) == 4
    assert any("backend onaylandı" in m for m in events)
    # panel: adımın inceleme durumu ve rapor dosyası; proje klasöründe raporlar
    with sqlite3.connect(b.db_path) as conn:
        steps = {s["category"]: s for s in requirement_progress(conn)["steps"]}
        backend_output = task_output(conn, steps["backend"]["task_id"])
    assert steps["backend"]["review"]["status"] == "approved"
    assert steps["integration"]["review"] is None
    assert [f["path"] for f in steps["backend"]["files"]] == ["backend/app.py", "review/backend.md"]
    assert "✅ Onaylandı" in backend_output["files"]["review/backend.md"]
    project = b.projects / str(b.requirement_id)
    assert sorted(p.name for p in (project / "review").iterdir()) == \
        ["backend.md", "database.md", "frontend.md", "testing.md"]
    assert "review/backend.md" in (project / "README.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------- ciddi sorun -> geri gönderme
def test_serious_problem_sends_task_back_to_its_author(make_build):
    b = make_build()
    b.outputs["backend"] = [{"status": "done", "files": {"backend/app.py": APP}},
                            {"status": "done", "files": {"backend/app.py": APP_FIXED}}]
    b.run()
    b.wait_done()
    assert b.statuses() == {c: "done" for c in CATEGORIES}
    assert b.reviews("backend") == [(1, "changes_requested", "done", 2, "agent_melisa_review"),
                                    (2, "approved", None, 0, "agent_melisa_review")]
    # backend ajanı ikinci kez, inceleme yorumlarıyla çağrıldı
    (first_desc, _), (second_desc, second_ctx) = b.calls["backend"]
    assert "CODE REVIEW" not in first_desc
    assert second_desc.startswith(first_desc + "\n\nCODE REVIEW (round 1)")
    assert "line 78" in second_desc and "do_POST" in second_desc
    assert second_ctx["review"]["round"] == 1
    assert "database/schema.sql" in second_ctx["files"]  # önceki bağlam korunuyor
    # frontend ve testing yalnızca onaylanmış sürümle, bir kez çalıştı
    for category in ("frontend", "testing"):
        assert [ctx["files"]["backend/app.py"] for _, ctx in b.calls[category]] == [APP_FIXED]
    assert any("backend için 2 ciddi sorun" in m and "agent_merve ajanına düzeltmesi için geri "
               "gönderildi (1/2)" in m for m in b.events("review"))
    with sqlite3.connect(b.db_path) as conn:
        routings = conn.execute("""SELECT COUNT(*) FROM task_routing tr JOIN tasks t ON t.id = tr.task_id
                                   WHERE t.category = 'backend'""").fetchone()[0]
    assert routings == 1  # S4-05 yeniden deneme hakkı harcanmadı


def test_after_max_rounds_build_continues_with_issues_reported(make_build):
    b = make_build()
    b.outputs["backend"] = [{"status": "done", "files": {"backend/app.py": APP}}]
    b.run()
    b.wait_done()
    assert b.statuses() == {c: "done" for c in CATEGORIES}
    assert [r[:3] for r in b.reviews("backend")] == [
        (1, "changes_requested", "done"), (2, "changes_requested", "done"),
        (3, "accepted_with_issues", None)]
    assert len(b.calls["backend"]) == 1 + config.REVIEW_MAX_ROUNDS
    assert any("2 düzeltme turundan sonra hâlâ 2 ciddi sorun var" in m for m in b.events("error"))
    with sqlite3.connect(b.db_path) as conn:
        step = next(s for s in requirement_progress(conn)["steps"] if s["category"] == "backend")
    assert step["review"]["status"] == "accepted_with_issues" and step["review"]["sent_back"] == 2


def test_failed_fix_keeps_the_reviewed_version(make_build):
    b = make_build()
    b.outputs["backend"] = [{"status": "done", "files": {"backend/app.py": APP}},
                            {"status": "failed", "error": "3 denemede geçerli kod üretilemedi; son sebep: x"}]
    b.run()
    b.wait_done()
    assert b.statuses() == {c: "done" for c in CATEGORIES}
    with sqlite3.connect(b.db_path) as conn:
        rework = conn.execute("""SELECT r.status, r.rework_status, r.rework_error FROM code_reviews r
                                 JOIN tasks t ON t.id = r.task_id WHERE t.category = 'backend'""").fetchall()
    assert rework == [("accepted_with_issues", "failed",
                       "3 denemede geçerli kod üretilemedi; son sebep: x")]
    assert [ctx["files"]["backend/app.py"] for _, ctx in b.calls["frontend"]] == [APP]
    assert any("backend düzeltmesi başarısız" in m and "önceki sürüm kullanılıyor" in m
               for m in b.events("error"))


def test_result_without_verdict_counts_as_approved(make_build):
    """Panelde "Sahte LLM" seçilince ajan rolü çalıştırmaz, verdict göndermez."""
    b = make_build(review_role=SimpleNamespace(run=lambda t, ctx, llm: {"status": "done", "files": {}}))
    b.run()
    b.wait_done()
    assert b.statuses() == {c: "done" for c in CATEGORIES}
    assert [r[1] for r in b.reviews("frontend")] == ["approved"]


# ---------------------------------------------------------------- review ajanı yok / yavaş
def test_without_review_agent_build_runs_unreviewed(make_build):
    b = make_build(with_review=False)
    b.run()
    b.wait_done()
    assert b.statuses() == {c: "done" for c in CATEGORIES}
    assert b.reviews("backend") == [(1, "skipped", None, None, None)]
    assert any("review ajanı çalışmıyor, kod incelemesi atlandı" in m for m in b.events("review"))
    with sqlite3.connect(b.db_path) as conn:
        steps = requirement_progress(conn)["steps"]
    assert {s["review"]["status"] for s in steps if s["review"]} == {"skipped"}


def test_review_timeout_accepts_task_and_ignores_late_result(make_build):
    release = threading.Event()

    def slow_review(task, ctx, llm):
        release.wait(10)
        return {"status": "done", "files": {}, "verdict": "approved", "summary": "geç"}

    b = make_build(review_role=SimpleNamespace(run=slow_review))
    b.run()
    assert _wait(lambda: b.reviews("database") == [(1, "sent", None, None, "agent_melisa_review")])
    assert b.statuses()["backend"] == "pending"  # inceleme bitmeden backend gönderilmez
    # incelenen görevin ajanı işini bitirdi: görev zaman aşımına düşmez (S3-05 / S4-05)
    b.cc.task_timeout = 0
    assert b.cc.check_timeouts() == []
    assert b.statuses()["database"] == "in_progress"
    with sqlite3.connect(b.db_path) as conn:
        assert expire_overdue(conn, 0, skip=code_review.open_review_task_rows(conn)) == []
    b.cc.review_timeout = 0
    assert [r["category"] for r in b.cc.check_review_timeouts()] == ["database"]
    assert b.reviews("database")[0][1] == "error"
    assert _wait(lambda: b.statuses()["backend"] != "pending")
    release.set()
    assert _wait(lambda: any("geç gelen sonuç yok sayıldı" in m for m in b.events("system")))


# ---------------------------------------------------------------- veritabanı ve ayarlar
def test_review_is_a_worker_category_everywhere():
    assert "review" in protocol.WORKER_CATEGORIES
    assert AGENTS["agent_melisa_review"] == "review"
    assert config.AGENT_ENDPOINTS["agent_melisa_review"] == "http://127.0.0.1:8106"
    assert config.TAILSCALE_ENDPOINTS["agent_melisa_review"] == "http://100.99.166.16:8106"
    assert config.REVIEW_CATEGORIES == ("database", "backend", "frontend", "testing")
    assert protocol.make_task_assign("r1", "review", "İnceleme", "x")["category"] == "review"


def _old_database(path):
    schema = (DB_DIR / "schema.sql").read_text(encoding="utf-8")
    old = schema.replace("        'review',\n", "")
    old = old[:old.index("-- S4-04: Code reviews.")]
    with sqlite3.connect(path) as conn:
        conn.executescript(old)
        conn.execute("INSERT INTO agents (agent_name, category) VALUES ('agent_merve', 'backend')")
        req = conn.execute("INSERT INTO requirements (requirement_text) VALUES ('x')").lastrowid
        conn.execute("INSERT INTO tasks (task_id, requirement_id, category, title, description) "
                     "VALUES ('t1', ?, 'backend', 't', 'x')", (req,))
        conn.execute("INSERT INTO task_routing (task_id, agent_id, payload) VALUES (1, 1, '{}')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO agents (agent_name, category) VALUES ('r', 'review')")


def test_migration_adds_review_category_and_table(tmp_path):
    path = tmp_path / "old.db"
    _old_database(path)
    assert migrate_review(path, verbose=False) == ["agents"]
    assert migrate_review(path, verbose=False) == []  # tekrar çalıştırmak güvenli
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("INSERT INTO agents (agent_name, category) VALUES ('agent_melisa_review', 'review')")
        assert conn.execute("SELECT COUNT(*) FROM task_routing").fetchone()[0] == 1
        review_id, round_no = code_review.create_review(conn, 1, "agent_melisa_review")
        assert round_no == 1 and code_review.get_review(conn, review_id)["category"] == "backend"
        conn.execute("DELETE FROM requirements")  # görev silinince incelemeleri de silinir
        assert conn.execute("SELECT COUNT(*) FROM code_reviews").fetchone()[0] == 0


def test_start_upgrades_existing_database(tmp_path, monkeypatch):
    import import_model_scores
    import start
    path = tmp_path / "agents.db"
    _old_database(path)
    monkeypatch.setattr(import_model_scores, "DATABASE_PATH", path)
    start.prepare_database(path, fresh=False)
    with sqlite3.connect(path) as conn:
        row = conn.execute("SELECT category, model_name, coding_score FROM agents "
                           "WHERE agent_name = 'agent_melisa_review'").fetchone()
        assert code_review.table_exists(conn)
    assert row == ("review", "qwen2.5-coder:7b", 79)


def test_expired_reviews_and_open_tasks(tmp_path):
    with sqlite3.connect(_db(tmp_path)) as conn:
        req = conn.execute("INSERT INTO requirements (requirement_text) VALUES ('x')").lastrowid
        row = conn.execute("INSERT INTO tasks (task_id, requirement_id, category, title, description, "
                           "status) VALUES ('t1', ?, 'backend', 't', 'x', 'in_progress')", (req,)).lastrowid
        review_id, _ = code_review.create_review(conn, row, "agent_melisa_review")
        assert code_review.open_review_task_rows(conn) == {row}
        assert code_review.expired_reviews(conn, 60) == []
        later = datetime.now() + timedelta(seconds=61)
        assert [r["review_id"] for r in code_review.expired_reviews(conn, 60, now=later)] == [review_id]
        code_review.finish_review(conn, review_id, "approved", {"serious": 0, "warnings": 1})
        assert code_review.open_review_task_rows(conn) == set()
        assert code_review.review_view(conn, row)["warnings"] == 1

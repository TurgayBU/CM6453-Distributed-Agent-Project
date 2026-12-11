"""Sprint 5: parça parça yapım. Master gereksinimi parçalara bölüp her parçayı ayrı
detaylandırır (plan.md); ajanlar dosyalarını parça parça büyütür. Ollama gerekmez:
sahte modeller sırayla cevap verir, kodlar gerçekten derlenip çalıştırılır."""
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "worker-agents" / "common"))
sys.path.insert(0, str(ROOT / "master-agent"))

import build_plan  # noqa: E402
import spec_docs  # noqa: E402
import plan_parts  # noqa: E402


def _load(name, folder):
    spec = importlib.util.spec_from_file_location(name, ROOT / "worker-agents" / folder / "role.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


backend = _load("backend_role_parca", "backend-agent")
frontend = _load("frontend_role_parca", "frontend-agent")
testing = _load("testing_role_parca", "testing-agent")
database = _load("database_role_parca", "database-agent")


class ScriptLLM:
    """Sırayla verilen cevapları döndürür (son cevap tekrar eder); promptları saklar."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts = []

    def generate(self, prompt, json_mode=True):
        self.prompts.append(prompt)
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


def fenced(code, lang="python"):
    return f"```{lang}\n{code}\n```"


# ---------------------------------------------------------------- plan (Master)
PARTS = json.dumps({"parts": [{"name": "Not ekleme", "goal": "Kullanıcı not ekler"},
                              {"name": "Not silme", "goal": "Kullanıcı not siler"},
                              {"name": "Sayfa düzeni", "goal": "Üstte başlık çubuğu"}]})
PART1 = json.dumps({"resource": "Notes", "fields": [{"name": "title", "type": "text"}, "content"],
                    "endpoints": [{"method": "post", "path": "api/notes", "body": ["title", "content"]}],
                    "ui": "Başlık ve içerik kutusu, Ekle düğmesi",
                    "acceptance": ["POST /api/notes başlıkla 201 döner", "başlıksız 400 döner"]})
PART2 = json.dumps({"resource": "notes", "fields": [],
                    "endpoints": [{"method": "DELETE", "path": "/api/notes/{noteId}"},
                                  {"method": "POST", "path": "/api/notes"}],   # tekrar: atılır
                    "ui": "Her notun yanında Sil düğmesi"})
# katmanlı plan analizi çıkmazsa (iki deneme) parça listesi yoluna geçilir
NO_ANALYSIS = "{}"
PART3 = json.dumps({"resource": "", "endpoints": [], "ui": "Üstte uygulama adını gösteren bir çubuk"})


def make_test_plan():
    return build_plan.make_plan(ScriptLLM(NO_ANALYSIS, NO_ANALYSIS, PARTS, "bozuk cevap", PART1, PART2, PART3), "Basit not uygulaması")


def test_plan_parca_parca_detaylandirilir_ve_sadelesir():
    steps = []
    llm = ScriptLLM(NO_ANALYSIS, NO_ANALYSIS, PARTS, "bozuk cevap", PART1, PART2, PART3)
    plan = build_plan.make_plan(llm, "Basit not uygulaması", on_step=steps.append)
    assert [p["name"] for p in plan["parts"]] == ["Not ekleme", "Not silme", "Sayfa düzeni"]
    first, second, third = plan["parts"]
    # liste endpoint'i ilk parçaya eklenir (eklenen kayıt görülsün, backend her parçada denensin)
    assert [(e["method"], e["path"]) for e in first["endpoints"]] == [("GET", "/api/notes"), ("POST", "/api/notes")]
    assert second["endpoints"] == [{"method": "DELETE", "path": "/api/notes/<id>"}]  # {noteId} → <id>, tekrar atıldı
    assert third["endpoints"] == [] and "çubuk" in third["ui"]
    assert plan["resources"] == {"notes": [{"name": "title", "type": "TEXT"}, {"name": "content", "type": "TEXT"}]}
    # her parça ayrı istek; ikinci istek bozuk cevap verdi, tekrar sorundu
    assert len(llm.prompts) == 7
    assert "Feature 2 of 3" in llm.prompts[5] and "POST /api/notes" in llm.prompts[5]  # önceki parçalar verilir
    assert "table notes: title TEXT, content TEXT" in llm.prompts[5]
    assert steps[0].startswith("Plan: 3 parça") and len(steps) == 4
    md = build_plan.plan_markdown(plan)
    assert "### 2. Not silme" in md and "`DELETE /api/notes/<id>`" in md and "**notes**" in md


def test_plan_cikarilamazsa_tek_parca_yedek_plan():
    plan = build_plan.make_plan(ScriptLLM("anlamsız"), "Basit not uygulaması")
    assert plan["fallback"] and len(plan["parts"]) == 1
    assert not plan_parts.incremental({"build_mode": "parca", "plan": plan})  # tek seferde yapılır


def test_plan_veritabanina_yazilir_ve_okunur(tmp_path):
    with sqlite3.connect(tmp_path / "x.db") as conn:
        conn.execute("CREATE TABLE requirements (id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO requirements VALUES (7)")
        plan = make_test_plan()
        build_plan.save_plan(conn, 7, plan)
        assert build_plan.load_plan(conn, 7) == plan
        assert build_plan.load_plan(conn, 8) is None


def test_yol_ve_ad_sadelestirme():
    assert plan_parts.normalize_path("api/Notes/:id") == "/api/notes/<id>"
    assert plan_parts.normalize_path("/api/notes/{note_id}/") == "/api/notes/<id>"
    assert plan_parts.normalize_path("/notes") == "/api/notes"
    assert plan_parts.ident("Üyeler Listesi") == "uyeler_listesi"


def test_duzeltme_turlarinda_parca_parca_calisilmaz():
    ctx = {"build_mode": "parca", "plan": make_test_plan()}
    assert plan_parts.incremental(ctx)
    assert not plan_parts.incremental({**ctx, "review": {"round": 2}})
    assert not plan_parts.incremental({**ctx, "revision_files": {"backend/app.py": "x"}})
    assert not plan_parts.incremental({**ctx, "build_mode": "tek"})


# ---------------------------------------------------------------- uygulama parçaları
SCHEMA = ("CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY AUTOINCREMENT, "
          "title TEXT NOT NULL, content TEXT);")

APP_HEAD = '''import json
import sqlite3
from http.server import BaseHTTPRequestHandler, HTTPServer

DB = "app.db"
SCHEMA = """''' + SCHEMA + '''"""

ENDPOINTS = [
    {"method": "GET", "path": "/api/notes", "description": "List notes"},
    {"method": "POST", "path": "/api/notes", "description": "Create a note"},
__EXTRA__]


def db():
    conn = sqlite3.connect(DB)
    conn.executescript(SCHEMA)
    return conn


class Handler(BaseHTTPRequestHandler):
    def send_json(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        try:
            rows = db().execute("SELECT id, title, content FROM notes").fetchall()
        except sqlite3.Error as exc:
            return self.send_json(500, {"error": str(exc)})
        self.send_json(200, [{"id": r[0], "title": r[1], "content": r[2]} for r in rows])

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
            conn = db()
            cur = conn.execute("INSERT INTO notes (title, content) VALUES (?, ?)",
                               (data["title"], data.get("content", "")))
            conn.commit()
        except (ValueError, KeyError, TypeError) as exc:
            return self.send_json(400, {"error": str(exc)})
        except sqlite3.Error as exc:
            return self.send_json(500, {"error": str(exc)})
        self.send_json(201, {"id": cur.lastrowid, "title": data["title"]})
__METHODS__

if __name__ == "__main__":
    db()
    HTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
'''

DELETE_METHOD = '''
    def do_DELETE(self):
        parts = self.path.strip("/").split("/")
        if len(parts) != 3 or not parts[2].isdigit():
            return self.send_json(404, {"error": "not found"})
        try:
            conn = db()
            cur = conn.execute("DELETE FROM notes WHERE id = ?", (int(parts[2]),))
            conn.commit()
        except sqlite3.Error as exc:
            return self.send_json(500, {"error": str(exc)})
        if cur.rowcount == 0:
            return self.send_json(404, {"error": "not found"})
        self.send_json(200, {"deleted": int(parts[2])})
'''

APP_HEAD = backend.ensure_cors(APP_HEAD)  # do_OPTIONS (tarayıcının CORS ön kontrolü)
APP_V1 = APP_HEAD.replace("__EXTRA__", "").replace("__METHODS__", "")
APP_V2 = APP_HEAD.replace(
    "__EXTRA__", '    {"method": "DELETE", "path": "/api/notes/<id>", "description": "Delete a note"},\n'
).replace("__METHODS__", DELETE_METHOD)
# 2. parçayı eklerken önceki parçayı silen cevap (model dosyayı baştan yazdı)
APP_LOST = APP_V2.replace('    {"method": "POST", "path": "/api/notes", "description": "Create a note"},\n', "")


def plan_context(files=None):
    return {"requirement": "Basit not uygulaması", "build_mode": "parca", "plan": make_test_plan(),
            "files": {"database/schema.sql": SCHEMA, **(files or {})}}


TASK = {"title": "API", "description": "Not uygulaması için REST API"}


def test_backend_parca_parca_buyur_ve_onceki_parcayi_korur():
    llm = ScriptLLM(fenced(APP_V1), fenced(APP_LOST), fenced(APP_V2))
    result = backend.run(TASK, plan_context(), llm)
    assert result["status"] == "done", result
    assert result["build_mode"] == "parca"
    assert [(p["no"], p["status"], p["attempts"]) for p in result["parts"]] == [
        (1, "tamam", 1), (2, "tamam", 2), (3, "ekran", 0)]
    assert {(e["method"], e["path"]) for e in result["endpoints"]} == {
        ("GET", "/api/notes"), ("POST", "/api/notes"), ("DELETE", "/api/notes/<id>")}
    assert "parça parça: 2/2 parça" in result["summary"]
    # 1. parça: iskeletten, yalnızca o parçanın endpoint'leri istenir
    assert "Now build feature 1 of 3" in llm.prompts[0] and "Start from this skeleton" in llm.prompts[0]
    assert "DELETE" not in llm.prompts[0].split("Now build feature 1")[1].split("Start from")[0]
    # 2. parça: çalışan kod verilir, yalnızca yeni parça eklenir
    assert "Current code" in llm.prompts[1] and 'def do_POST' in llm.prompts[1]
    # önceki parçayı silen cevap reddedildi, sebebi söylendi
    assert "önceki parçaların endpoint'leri silinmiş: POST /api/notes" in llm.prompts[2]
    assert any("2. parça (Not silme), 1. deneme" in e for e in result["attempt_errors"])


def test_backend_eklenemeyen_parca_son_calisan_kodu_bozmaz():
    llm = ScriptLLM(fenced(APP_V1), fenced(APP_LOST))
    result = backend.run(TASK, plan_context(), llm)
    assert result["status"] == "done"
    assert result["files"]["backend/app.py"].strip() == APP_V1.strip()  # çalışan 1. parça korunur
    assert result["known_issues"] and "2. parça (Not silme) eklenemedi" in result["known_issues"][0]
    assert "(eksik: 1)" in result["summary"]


def test_backend_tek_seferde_modu_degismedi():
    ctx = {**plan_context(), "build_mode": "tek"}
    llm = ScriptLLM(fenced(APP_V2))
    result = backend.run(TASK, ctx, llm)
    assert result["status"] == "done" and "parts" not in result
    assert "feature" not in llm.prompts[0].lower()


# ---------------------------------------------------------------- frontend
PAGE = '''<!DOCTYPE html>
<html>
<head><title>Notlar</title></head>
<body>
<h1>Notlar</h1>
<div id="error"></div>
<form id="add"><input id="title"><button>Ekle</button></form>
<ul id="list"></ul>
<script>
const API_BASE = "http://localhost:9000";
async function load() {
  try {
    const res = await fetch(API_BASE + "/api/notes");
    const notes = await res.json();
    const list = document.getElementById("list");
    list.textContent = "";
    for (const n of notes) {
      const li = document.createElement("li");
      li.textContent = n.title;
      __DELETE__
      list.appendChild(li);
    }
  } catch (e) { document.getElementById("error").textContent = "Hata: " + e; }
}
document.getElementById("add").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  await fetch(API_BASE + "/api/notes", {method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({title: document.getElementById("title").value})});
  load();
});
load();
</script>
</body>
</html>'''
DELETE_JS = '''const b = document.createElement("button");
      b.textContent = "Sil";
      b.onclick = async () => { await fetch(API_BASE + "/api/notes/" + n.id, {method: "DELETE"}); load(); };
      li.appendChild(b);'''
PAGE_V1 = PAGE.replace("__DELETE__", "")
PAGE_V2 = PAGE.replace("__DELETE__", DELETE_JS)
PAGE_V3 = PAGE_V2.replace("<h1>Notlar</h1>", '<nav class="bar">Not Defteri</nav>\n<h1>Notlar</h1>')


def test_frontend_sayfa_parca_parca_buyur():
    ctx = plan_context({"backend/app.py": APP_V2})
    llm = ScriptLLM(fenced(PAGE_V1, "html"), fenced(PAGE_V1, "html"), fenced(PAGE_V2, "html"),
                    fenced(PAGE_V3, "html"))
    result = frontend.run({"title": "Arayüz"}, ctx, llm)
    assert result["status"] == "done", result
    assert [(p["no"], p["status"], p["attempts"]) for p in result["parts"]] == [
        (1, "tamam", 1), (2, "tamam", 2), (3, "tamam", 1)]
    assert "sayfa şu endpoint'leri kullanmıyor: DELETE /api/notes/<id>" in llm.prompts[2]
    assert "Current page" in llm.prompts[1] and "Current page" in llm.prompts[3]
    assert "Üstte uygulama adını gösteren bir çubuk" in llm.prompts[3]   # yalnızca ekran parçası
    assert 'class="bar"' in result["files"]["frontend/index.html"]


def test_frontend_backendde_olmayan_parcayi_istemez():
    ctx = plan_context({"backend/app.py": APP_V1})       # backend silme parçasını ekleyemedi
    result = frontend.run({"title": "Arayüz"}, ctx, ScriptLLM(fenced(PAGE_V1, "html")))
    assert result["status"] == "done" and not result.get("known_issues"), result


# ---------------------------------------------------------------- testing
TESTS_HEAD = '''import json
import sqlite3
import threading
import unittest
import urllib.error
import urllib.request
from http.server import HTTPServer

import app


class TestNotes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            with sqlite3.connect(getattr(app, "DB", "app.db")) as conn:
                conn.executescript(getattr(app, "SCHEMA", ""))
        except sqlite3.Error:
            pass
        cls.server = HTTPServer(("127.0.0.1", 0), app.Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def request(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read() or b"null")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"null")

    def create_note(self):
        return self.request("POST", "/api/notes", {"title": "a"})[1]

    def test_create_note(self):
        status, body = self.request("POST", "/api/notes", {"title": "a"})
        self.assertEqual(status, 201)
        self.assertIn("id", body)

    def test_create_without_title(self):
        status, _ = self.request("POST", "/api/notes", {})
        self.assertEqual(status, 400)
__MORE__

if __name__ == "__main__":
    unittest.main()
'''
DELETE_TEST = '''
    def test_delete_note(self):
        note = self.create_note()
        status, _ = self.request("DELETE", f"/api/notes/{note['id']}")
        self.assertEqual(status, 200)
'''
TESTS_V1 = TESTS_HEAD.replace("__MORE__", "")
TESTS_V2 = TESTS_HEAD.replace("__MORE__", DELETE_TEST)
TESTS_BROKEN = TESTS_V2.replace("note = self.create_note()", "_, note = self.test_create_note()")


def test_testler_parca_parca_eklenir_ve_hemen_calisir():
    ctx = plan_context({"backend/app.py": APP_V2})
    llm = ScriptLLM(fenced(TESTS_V1), fenced(TESTS_BROKEN), fenced(TESTS_V2))
    result = testing.run({"title": "Testler"}, ctx, llm)
    assert result["status"] == "done", result
    assert [(p["no"], p["status"], p["attempts"]) for p in result["parts"]] == [(1, "tamam", 1), (2, "tamam", 2)]
    assert result["passed"] == 3 and result["failed"] == 0
    assert "self.test_create_note()" in llm.prompts[2]           # bozuk ekleme düzeltildi
    assert "Current test file" in llm.prompts[1] and "def test_create_note" in llm.prompts[1]


def test_testler_onceki_parcanin_testini_silemez():
    ctx = plan_context({"backend/app.py": APP_V2})
    only_delete = TESTS_V2.replace("    def test_create_without_title", "    def _gone")
    llm = ScriptLLM(fenced(TESTS_V1), fenced(only_delete), fenced(TESTS_V2))
    result = testing.run({"title": "Testler"}, ctx, llm)
    assert "önceki parçaların testleri silinmiş: test_create_without_title" in llm.prompts[2]
    assert result["status"] == "done" and result["passed"] == 3


# ---------------------------------------------------------------- database
def test_veritabani_planin_tablolarini_kurar():
    ctx = plan_context()
    prompt = database.build_prompt({"title": "Şema"}, {**ctx, "files": {}})
    assert "- notes(title TEXT, content TEXT)" in prompt
    wrong = "CREATE TABLE IF NOT EXISTS note_items (id INTEGER PRIMARY KEY, title TEXT);"
    check = database.validate(wrong, {**ctx, "files": {}})
    assert not check.ok and "notes" in check.reason
    assert database.validate(SCHEMA, {**ctx, "files": {}}).ok


# ---------------------------------------------------------------- uçtan uca (ekip modu)
from test_team_pool import master, wait_for, worker  # noqa: E402,F401  (pytest fixture)

LLM_TASKS = json.dumps({"tasks": [
    {"category": c, "title": c, "description": "x", "priority": i,
     "weights": {"coding": 0.4, "reasoning": 0.4, "context": 0.2}}
    for i, c in enumerate(("frontend", "backend", "database", "testing"), start=1)]})


class MasterLLM:
    """Görev bölme ve plan istekleri (Master)."""
    def __init__(self):
        self.prompts = []

    def generate(self, prompt, json_mode=True):
        self.prompts.append(prompt)
        if "as a list of small features" in prompt:
            return PARTS
        if "Describe ONE feature" in prompt:
            return {1: PART1, 2: PART2, 3: PART3}[int(prompt.split("Feature ")[1].split(" of")[0])]
        return LLM_TASKS


class TeamLLM:
    """Ekip arkadaşının modeli: hangi ajan, hangi parça istendiyse onun cevabı."""
    def __init__(self, seen):
        self.seen = seen

    def generate(self, prompt, json_mode=True):
        feature = None
        for k in (1, 2, 3):
            if f"feature {k} of 3" in prompt:
                feature = k
        if "Database Agent" in prompt:
            self.seen.append("database")
            return fenced(SCHEMA, "sql")
        if "backend developer agent" in prompt:
            self.seen.append(f"backend {feature}")
            return fenced(APP_V1 if feature == 1 else APP_V2)
        if "frontend developer agent" in prompt:
            self.seen.append(f"frontend {feature}")
            return fenced({1: PAGE_V1, 2: PAGE_V2}.get(feature, PAGE_V3), "html")
        if "testing agent" in prompt:
            self.seen.append(f"testing {feature}")
            return fenced(TESTS_V1 if feature == 1 else TESTS_V2)
        raise AssertionError("beklenmeyen prompt: " + prompt[:200])


def test_ekipte_parca_parca_yapim_bastan_sona(master):
    from types import SimpleNamespace
    center, url, db_path = master
    center._llm_factory = lambda mode: MasterLLM()
    seen = []
    real = {"database": database, "backend": backend, "frontend": frontend, "testing": testing}

    def rol(category):
        if category in real:
            return real[category]
        if category == "review":
            return SimpleNamespace(run=lambda t, c, l: {
                "status": "done", "summary": "Onaylandı", "files": {"review/x.md": "ok"},
                "verdict": "approved", "serious": 0})
        return SimpleNamespace(run=lambda t, c, l: {          # integration
            "status": "done", "files": {"integration/report.md": "# Integration\nok"},
            "checks": [{"key": "endpoints", "status": "pass", "problems": []}]})

    workers = [worker(url, "esra", "qwen2.5-coder:7b")]
    for w in workers:
        w.runner.role_loader = rol
        w.runner.llm_factory = lambda model: TeamLLM(seen)
        w.start()
    try:
        assert wait_for(lambda: center.pool.snapshot()["active"] == 1)
        info = center.run("Basit not uygulaması", mode="ollama_yok", build_mode="parca")
        assert info["build_mode"] == "parca"
        assert info["plan_parts"] == ["Not ekleme", "Not silme", "Sayfa düzeni"]
        req_id = info["requirement_id"]

        def finished():
            with sqlite3.connect(db_path) as conn:
                rows = conn.execute("SELECT status FROM tasks WHERE requirement_id = ?", (req_id,)).fetchall()
            return rows and all(s == "done" for (s,) in rows)
        assert wait_for(finished, 90), seen
        # her ajan dosyasını parça parça yazdı; sıra: önce tablolar, sonra parça parça kod
        assert seen[0] == "database"
        assert [s for s in seen if s.startswith("backend")][:2] == ["backend 1", "backend 2"]
        assert [s for s in seen if s.startswith("frontend")] == ["frontend 1", "frontend 2", "frontend 3"]
        assert [s for s in seen if s.startswith("testing")] == ["testing 1", "testing 2"]
        project = center.projects_dir / str(req_id)
        assert "### 2. Not silme" in (project / "plan.md").read_text(encoding="utf-8")
        assert 'class="bar"' in (project / "frontend" / "index.html").read_text(encoding="utf-8")
        assert "do_DELETE" in (project / "backend" / "app.py").read_text(encoding="utf-8")
        with sqlite3.connect(db_path) as conn:
            details = dict(conn.execute(
                """SELECT t.category, r.details FROM task_results r JOIN tasks t ON t.id = r.task_id
                   WHERE t.requirement_id = ? AND t.category = 'testing'""", (req_id,)).fetchall())
        assert json.loads(details["testing"])["passed"] == 3
        messages = [e["message"] for e in center.events.since(0)]
        assert any(m.startswith("Plan: 3 parça") for m in messages)
    finally:
        for w in workers:
            w.stop()


def test_plan_cikmazsa_tek_seferde_yapilir(master):
    center, url, db_path = master
    center._llm_factory = lambda mode: ScriptLLM(LLM_TASKS)   # plan isteklerine de görev listesi döner
    w = worker(url, "esra", "qwen2.5-coder:7b")
    w.start()
    try:
        assert wait_for(lambda: center.pool.snapshot()["active"] == 1)
        info = center.run("Basit not uygulaması", mode="mock", build_mode="parca")
        assert info["build_mode"] == "tek" and info["plan_parts"] == []
        assert any("tek seferde" in e["message"] for e in center.events.since(0))
    finally:
        w.stop()
    with pytest.raises(ValueError, match="Bilinmeyen yapım biçimi"):
        center.run("Basit not uygulaması", mode="mock", build_mode="yanlis")


def test_butun_endpointleri_ilk_parcaya_yazan_plan_dagitilir():
    """Tam deneme (27 Kasım, parça parça 1. tur): 'Store note data' parçası 5 endpoint'in 5'ini
    aldı, ekle/listele/sil parçaları boş kaldı; backend ve testler fiilen tek seferde yazıldı."""
    parts = json.dumps({"parts": [{"name": "Store note data", "goal": "persistent storage"},
                                  {"name": "Display stored notes", "goal": "render the list"},
                                  {"name": "Add new entry", "goal": "write a new note"},
                                  {"name": "Remove existing entry", "goal": "delete a note"}]})
    everything = json.dumps({"resource": "notes", "fields": [{"name": "title"}],
                             "endpoints": [{"method": m, "path": p} for m, p in (
                                 ("GET", "/api/notes"), ("POST", "/api/notes"), ("GET", "/api/notes/<id>"),
                                 ("PUT", "/api/notes/<id>"), ("DELETE", "/api/notes/<id>"))],
                             "ui": "editor"})
    ui = json.dumps({"resource": "notes", "endpoints": [], "ui": "bir ekran"})
    steps = []
    plan = build_plan.make_plan(ScriptLLM(NO_ANALYSIS, NO_ANALYSIS, parts, everything, ui), "Not uygulaması", on_step=steps.append)
    got = [[f"{e['method']} {e['path']}" for e in p["endpoints"]] for p in plan["parts"]]
    assert got == [["GET /api/notes", "GET /api/notes/<id>", "PUT /api/notes/<id>"],  # liste ilk parçada kalır
                   [], ["POST /api/notes"], ["DELETE /api/notes/<id>"]]
    assert any("adına göre dağıtıldı" in s for s in steps)
    assert "Do NOT make a feature for storage" in build_plan.parts_prompt("x")
    # Türkçe adlar da tanınır; zaten doğru dağılmış plan değişmez
    tr = {"parts": [{"no": 1, "name": "Not ekle", "endpoints": [{"method": "GET", "path": "/api/notes"},
                                                                {"method": "POST", "path": "/api/notes"},
                                                                {"method": "DELETE", "path": "/api/notes/<id>"}]},
                    {"no": 2, "name": "Not sil", "endpoints": []}]}
    build_plan.rebalance(tr)
    assert [[e["method"] for e in p["endpoints"]] for p in tr["parts"]] == [["GET", "POST"], ["DELETE"]]
    plan = make_test_plan()
    assert [len(p["endpoints"]) for p in plan["parts"]] == [2, 1, 0]


# ---------------------------------------------------------------- katmanlı plan
ANALYSIS = json.dumps({
    "entities": [{"name": "Notes", "fields": [{"name": "title", "type": "TEXT"}, {"name": "content"}]}],
    "operations": [{"entity": "notes", "action": "delete", "title": "Not sil"},
                   {"entity": "notes", "action": "create", "title": "Not ekle"},
                   {"entity": "users", "action": "create", "title": "bilinmeyen tablo: atılır"},
                   {"entity": "notes", "action": "fly", "title": "bilinmeyen işlem: atılır"}]})
REVIEW = json.dumps({"missing": [{"entity": "notes", "action": "view", "title": "Not ayrıntısı"},
                                 {"entity": "notes", "action": "create", "title": "tekrar: atılır"},
                                 # gereksinim güncelleme istemiyor: atılır (tam deneme: model istenmeyen
                                 # ayrıntı + güncelleme ekledi, backend 16 dk sürdü)
                                 {"entity": "notes", "action": "update", "title": "Not düzenle"}]})


class LayeredLLM:
    def __init__(self, analysis=None, review=None):
        self.prompts = []
        self.analysis, self.review = analysis or ANALYSIS, review or REVIEW

    def generate(self, prompt, json_mode=True):
        self.prompts.append(prompt)
        if "Analyse ONLY the requirement" in prompt:
            return self.analysis
        if "Review the build plan" in prompt:
            return self.review
        raise AssertionError("beklenmeyen istek: " + prompt[:120])


def test_katmanli_plan_analiz_parcalar_gozden_gecirme_belgeler():
    steps, llm = [], LayeredLLM()
    plan = build_plan.make_plan(llm, "Basit not uygulaması: not ekle, sil, ayrıntısını gör",
                                on_step=steps.append)
    assert plan["layered"] and len(llm.prompts) == 2          # analiz + gözden geçirme; gerisi kodla
    got = [(p["name"], [f"{e['method']} {e['path']}" for e in p["endpoints"]]) for p in plan["parts"]]
    # liste her zaman eklenir ve önce gelir; endpoint'ler kodla belirlenir; gözden geçirme ayrıntıyı ekledi
    assert got == [("List notes", ["GET /api/notes"]), ("Not ekle", ["POST /api/notes"]),
                   ("Not ayrıntısı", ["GET /api/notes/<id>"]), ("Not sil", ["DELETE /api/notes/<id>"])]
    assert plan["parts"][1]["endpoints"][0]["body"] == ["title", "content"]
    assert plan["resources"] == {"notes": [{"name": "title", "type": "TEXT"}, {"name": "content", "type": "TEXT"}]}
    assert [s.split(":")[0] for s in steps] == ["Plan 1/4 analiz", "Plan 2/4 parçalar", "Plan 3/4 gözden geçirme",
                                                 "Plan 4/4 belgeler"]
    assert "eklendi: Not ayrıntısı" in steps[2]
    # belge seti: sözleşme + 4 ajan belgesi
    assert sorted(plan["spec"]) == ["00-contract.md", "01-database.md", "02-backend.md", "03-frontend.md",
                                    "04-testing.md"]
    # ajanlara giden parça metni sözleşmenin hata kimliklerini içerir
    text = plan_parts.part_text(plan["parts"][1])
    assert "Rules and error cases:" in text and "Title is required" in text
    assert plan_parts.incremental({"build_mode": "parca", "plan": plan})


def test_cok_parca_ayni_tablonun_parcalari_birlesir():
    analysis = {"entities": {e: [{"name": "name", "type": "TEXT"}] for e in ("books", "members")},
                "operations": [{"entity": e, "action": a, "title": f"{e} {a}"}
                               for e in ("books", "members") for a in build_plan.ACTIONS]}
    feats = build_plan.features_from(analysis, max_features=8)
    assert len(feats) == 8
    # önce ayrıntı, aynı tablonun liste parçasına katılır (ikisi aynı ekranda)
    assert [f["actions"] for f in feats] == [["list", "view"], ["create"], ["update"], ["delete"]] * 2
    assert sum(len(f["endpoints"]) for f in feats) == 10         # hiçbir endpoint kaybolmaz


def test_istenmeyen_islem_plana_girmez_ve_detay_sozlukleri_metne_cevrilir():
    assert build_plan.requested("Basit bir not uygulaması: not ekle, listele, sil", "delete")
    assert not build_plan.requested("Basit bir not uygulaması: not ekle, listele, sil", "update")
    assert not build_plan.requested("Basit bir not uygulaması: not ekle, listele, sil", "view")
    assert build_plan.requested("kütüphaneci iadeleri takip etsin", "update")
    assert build_plan._texts([{"endpoint": "GET /api/notes", "status": 500}]) == ["GET /api/notes 500"]


def test_parca_modunda_iskelet_planin_endpointlerini_gosterir():
    ctx = plan_context()
    prompt = backend.build_prompt(TASK, ctx, focus=backend.part_focus(ctx, ctx["plan"]["parts"][0], 3))
    skeleton = prompt.split("Start from this skeleton")[1]
    assert '"path": "/api/notes"' in skeleton and "books" not in skeleton
    assert "/api/books" in backend.build_prompt(TASK, ctx)       # tek seferde örnek aynı kaldı


# ---------------------------------------------------------------- Master'ın belge seti
LIBRARY = json.dumps({"app_name": "Library", "entities": [
    {"name": "books", "singular": "book", "fields": [
        {"name": "title", "type": "TEXT", "required": True, "max_length": 200},
        {"name": "author", "type": "TEXT", "required": True}]},
    {"name": "members", "singular": "member", "fields": [{"name": "name", "type": "TEXT", "required": True}]},
    {"name": "loans", "singular": "loan", "fields": [
        {"name": "book_id", "type": "INTEGER", "required": True},
        {"name": "member_id", "type": "INTEGER", "required": True},
        {"name": "returned", "type": "BOOLEAN", "required": False}]}],
    "operations": [{"entity": "books", "action": "list", "title": "Search books", "ui": "Book list"},
                   {"entity": "loans", "action": "create", "title": "Borrow a book"},
                   {"entity": "loans", "action": "update", "title": "Return a book"},
                   {"entity": "loans", "action": "list", "title": "Track loans"},
                   {"entity": "loans", "action": "delete", "title": "istenmedi: atılır"}],
    "rules": [{"entity": "loans", "action": "create", "rule": "A book that is on loan cannot be borrowed again",
               "source": "ödünçteki kitap tekrar ödünç alınamaz", "error": "Book is already on loan"},
              {"entity": "books", "action": "delete", "rule": "işlem yok: atılır"}]})
LIB_REQ = ("Online kütüphane sistemi: üyeler kitap arayıp ödünç alabilsin, kütüphaneci iadeleri takip etsin; "
           "ödünçteki kitap tekrar ödünç alınamaz")


def library_plan():
    return build_plan.make_plan(LayeredLLM(LIBRARY, '{"missing": []}'), LIB_REQ)


def test_belgeler_birbiriyle_tutarli():
    import re
    import sqlite3 as sq
    plan = library_plan()
    docs = plan["spec"]
    contract = docs["00-contract.md"]
    # kitap ve üye eklenebilmeli (ödünç bunlara bağlı); istenmeyen silme ve kural atıldı
    names = [p["name"] for p in plan["parts"]]
    assert names == ["Search books", "Add books", "List members", "Add members", "Track loans",
                     "Borrow a book", "Return a book"]
    assert "`DELETE /api" not in contract and "işlem yok" not in contract
    # her belgede geçen E/H/U/P kimliği sözleşmede tanımlı
    defined = set(re.findall(r"\*\*([EUPR]\d+)\*\*", contract)) | set(re.findall(r"^\| (H\d+) \|", contract, re.M))
    for name, text in docs.items():
        used = set(re.findall(r"\b([EHUPR]\d+)\b", text))
        assert used <= defined, (name, used - defined)
    # hata metinleri tek ve sözleşmeyle aynı
    messages = re.findall(r"^\| H\d+ \| \d+ \| .* \| `([^`]+)` \|$", contract, re.M)
    assert len(messages) == len(set(messages)) and "Book is already on loan" in messages
    assert '`error == "Book does not exist"`' in docs["04-testing.md"]
    # şema gerçekten çalışır, iki kez de çalışır; ödünç tablosu kitaba ve üyeye bağlı
    sql = docs["01-database.md"].split("```sql")[1].split("```")[0]
    with sq.connect(":memory:") as conn:
        conn.executescript(sql)
        conn.executescript(sql)
        fks = {r[2] for r in conn.execute("PRAGMA foreign_key_list(loans)")}
        assert fks == {"books", "members"}
    # arama gereksinimde var: yalnızca kitap listesinde; kapsam dışı listesinde arama yok
    assert "?q=" in contract and "#books-search" in docs["03-frontend.md"]
    assert "search and filtering" not in contract and "pagination" in contract
    # frontend ve testing aynı kimlikleri kullanır
    assert "#loan-form" in docs["03-frontend.md"] and 'id="loan-book-id"' in docs["03-frontend.md"]
    assert "test_E6_search" not in docs["04-testing.md"] and "test_E1_search" in docs["04-testing.md"]


def test_ajanlar_kendi_belgelerini_alir(tmp_path):
    plan = library_plan()
    ctx = {"requirement": LIB_REQ, "build_mode": "parca", "plan": plan,
           "files": {"database/schema.sql": SCHEMA}}
    back = backend.build_prompt(TASK, ctx)
    assert "<specification>" in back and "# 00 · Shared contract" in back and "# 02 · Backend agent" in back
    assert "# 03 · Frontend agent" not in back
    front = frontend.build_prompt({"title": "UI"}, ctx)
    assert "# 03 · Frontend agent" in front and "# 02 · Backend agent" not in front
    assert "# 04 · Testing agent" in testing.build_prompt({"title": "T"}, ctx)
    assert "# 01 · Database agent" in database.build_prompt({"title": "DB"}, {**ctx, "files": {}})
    # belge yoksa prompt değişmez
    assert "<specification>" not in backend.build_prompt(TASK, {"files": {"database/schema.sql": SCHEMA}})
    # belgeler projeye docs/ olarak yazılır
    with sqlite3.connect(tmp_path / "x.db") as conn:
        conn.executescript((ROOT / "worker-agents" / "database-agent" / "db" / "schema.sql").read_text())
        conn.execute("INSERT INTO requirements (requirement_text) VALUES ('x')")
        build_plan.save_plan(conn, 1, plan)
        from project_writer import collect_files
        files = collect_files(conn, 1)
    assert "docs/00-contract.md" in files and "docs/04-testing.md" in files and "plan.md" in files


def test_ollama_baglam_uzunlugu_gonderilir(monkeypatch):
    import llm_client
    sent = {}

    class Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"response": "ok"}

    monkeypatch.setattr(llm_client.requests, "post", lambda url, json, timeout: sent.update(json) or Resp())
    llm_client.OllamaClient("m").generate("x")
    assert sent["options"]["num_ctx"] >= 8192   # varsayılan 2048-4096 uzun prompt'un başını keser
    llm_client.OllamaClient("m", num_ctx=4096).generate("x")
    assert sent["options"]["num_ctx"] == 4096


def test_gereksinimde_olmayan_tablo_ve_kural_atilir():
    """Master ölçümü (27 Kasım): qwen3.5 not uygulamasına books/members ekledi (prompt'taki
    örneği kopyaladı), qwen2.5-coder yapılacaklar listesine notes yazdı."""
    req = "Basit bir not uygulaması: not ekle, listele, sil"
    raw = json.dumps({"entities": [{"name": "notes", "source": "not", "fields": [{"name": "title"}]},
                                   {"name": "books", "source": "kitap", "fields": [{"name": "title"}]}],
                      "operations": [{"entity": "notes", "action": "create"}, {"entity": "books", "action": "create"}],
                      "rules": [{"entity": "notes", "action": "create", "rule": "x", "source": "aynı saate"}]})
    got = build_plan.parse_analysis(raw, req)
    assert list(got["entities"]) == ["notes"] and got["rules"] == []
    assert build_plan.from_requirement("randevusunu", "randevu alabilsin") is True     # Türkçe ek
    assert build_plan.from_requirement(None, req) is None                             # yazılmamış: tutulur
    prompt = build_plan.analysis_prompt(req)
    assert '"name": "<plural table>"' in prompt and "notes" not in prompt and "books" not in prompt
    assert build_plan.requested("müşteri randevu alabilsin", "create")
    assert not build_plan.requested("Search books", "create")


# ---------------------------------------------------------------- backend: fonksiyon fonksiyon
NOTES_ANALYSIS = json.dumps({"app_name": "Notes", "entities": [
    {"name": "notes", "singular": "note", "source": "not",
     "fields": [{"name": "content", "type": "TEXT", "required": True, "max_length": 1000}]}],
    "operations": [{"entity": "notes", "action": a, "title": a} for a in ("list", "create", "delete")],
    "rules": []})
NOTE_FUNCS = {
    "list_notes": '''def list_notes(conn, query):
    rows = conn.execute("SELECT id, content, created_at FROM notes ORDER BY id DESC").fetchall()
    return 200, [row_to_dict(r) for r in rows]''',
    "create_note": '''def create_note(conn, data):
    content = data.get("content")
    if not isinstance(content, str) or not content.strip():
        return fail(400, "Content is required")
    content = content.strip()
    if len(content) > 1000:
        return fail(400, "Content must be at most 1000 characters")
    cur = conn.execute("INSERT INTO notes (content) VALUES (?)", (content,))
    row = conn.execute("SELECT id, content, created_at FROM notes WHERE id = ?", (cur.lastrowid,)).fetchone()
    return 201, row_to_dict(row)''',
    "delete_note": '''def delete_note(conn, id):
    cur = conn.execute("DELETE FROM notes WHERE id = ?", (id,))
    if cur.rowcount == 0:
        return fail(404, "Note not found")
    return 200, {"deleted": id}'''}


def notes_plan():
    return build_plan.make_plan(LayeredLLM(NOTES_ANALYSIS, '{"missing": []}'),
                                "Basit bir not uygulaması: not ekle, listele, sil")


class FuncLLM:
    """İstenen fonksiyonları yazar; bad: ilk cevaplarda yanlış yazılacak fonksiyonlar."""
    def __init__(self, bad=None):
        self.prompts, self.bad = [], dict(bad or {})

    def generate(self, prompt, json_mode=True):
        self.prompts.append(prompt)
        wanted = prompt.split("Functions that already exist")[0]
        names = [n for n in NOTE_FUNCS if f"def {n}(" in wanted]
        out = [self.bad.pop(n) if n in self.bad else NOTE_FUNCS[n] for n in names]
        # modeller alışkanlıkla iskeleti de yazar: ayıklanıp atılmalı
        return "Here:\n```python\nimport json\n\ndef db():\n    return None\n\n" + "\n\n".join(out) + "\n```"


def test_backend_fonksiyon_fonksiyon_yazilir():
    plan = notes_plan()
    ctx = {"requirement": "x", "build_mode": "parca", "plan": plan,
           "files": {"database/schema.sql": plan["contract"]["schema_sql"]}}
    llm = FuncLLM()
    result = backend.run(TASK, ctx, llm)
    assert result["status"] == "done", result
    assert result["backend_style"] == "fonksiyon"
    assert [(p["no"], p["status"], p["attempts"]) for p in result["parts"]] == [(1, "tamam", 1), (2, "tamam", 1),
                                                                                 (3, "tamam", 1)]
    code = result["files"]["backend/app.py"]
    # model kısa fonksiyon yazdı, dosyanın gerisi iskelet; prompt'lar kısa
    assert sum(p["lines"] for p in result["parts"]) < 30 < len(code.splitlines())
    assert max(len(p) for p in llm.prompts) < 3000
    # önceki fonksiyonlar yalnızca imza olarak gider (.h gibi), gövdesi gitmez
    assert "def list_notes(conn, query):  # E1 GET /api/notes" in llm.prompts[1]
    assert "SELECT id, content, created_at FROM notes ORDER BY" not in llm.prompts[1].split("already exist")[1]
    # modelin yazdığı db() atıldı; iskeletinki duruyor ve sunucu bütün kontrollerden geçiyor
    assert code.count("def db(") == 1
    assert backend.smoke_test(code, backend.parse_endpoints(code)) is None
    assert backend.self_review(code) == []


def test_fonksiyon_kurallari_kodla_denetlenir_ve_duzeltilir():
    specs = backend.scaffold.function_specs(notes_plan()["contract"])
    ex = backend.scaffold.extract_functions
    assert "imzası yanlış" in ex("def create_note(data):\n    return 201, {}", ["create_note"], specs)[1]
    assert "(status, body)" in ex("def delete_note(conn, id):\n    return {'deleted': id}", ["delete_note"], specs)[1]
    assert "yeni veritabanı bağlantısı" in ex(
        "def delete_note(conn, id):\n    c = db()\n    return 200, {}", ["delete_note"], specs)[1]
    assert "istenen fonksiyon yok: create_note()" in ex("def other(conn):\n    return 1, 2", ["create_note"], specs)[1]
    # yanlış cevap sebebiyle geri döner, ikinci denemede düzelir; önceki parçalar korunur
    plan = notes_plan()
    ctx = {"requirement": "x", "build_mode": "parca", "plan": plan,
           "files": {"database/schema.sql": plan["contract"]["schema_sql"]}}
    lost_commit = NOTE_FUNCS["create_note"].replace("cur = conn.execute", "cur = db().execute")
    llm = FuncLLM(bad={"create_note": lost_commit})
    result = backend.run(TASK, ctx, llm)
    assert result["status"] == "done" and result["parts"][1]["attempts"] == 2
    assert "yeni veritabanı bağlantısı" in llm.prompts[2] and "Your previous answer" in llm.prompts[2]


def test_ollama_olcumu_kaydedilir_ve_sonuca_eklenir(monkeypatch):
    import llm_client

    class Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"response": "ok", "prompt_eval_count": 1200, "eval_count": 300,
                                "prompt_eval_duration": 4e9, "eval_duration": 25e9, "total_duration": 30e9}

    monkeypatch.setattr(llm_client.requests, "post", lambda url, json, timeout: Resp())
    client = llm_client.OllamaClient("m")
    client.generate("a")
    client.generate("b")
    u = client.usage()
    assert u["calls"] == 2 and u["output_tokens"] == 600 and u["output_seconds"] == 50 and u["tokens_per_second"] == 12
    # TaskRunner sonucu ölçümle gönderir
    sys.path.insert(0, str(ROOT / "worker-agents" / "common"))
    from task_runner import TaskRunner
    from types import SimpleNamespace
    agent = SimpleNamespace(name="a", category="database", model_name="m", list_tasks=lambda: [])
    runner = TaskRunner(agent, llm_factory=lambda m: client,
                        role_loader=lambda c: SimpleNamespace(run=lambda t, ctx, l: (l.generate("x"), {
                            "status": "done", "files": {"x.txt": "1"}, "summary": "s"})[1]))
    msg = runner.execute({"task_id": "t1", "category": "database", "title": "x", "description": "",
                          "context": {}}) if hasattr(runner, "execute") else None
    if msg is not None:
        assert msg["details"]["llm_usage"]["calls"] == 3


def test_uydurma_sutun_ve_turkce_reddi_yakalanir():
    """Fonksiyon fonksiyon ilk gerçek tur: model create_note'a tabloda olmayan title/description
    sütunlarını ekledi (POST 500) ve content.isascii() ile Türkçe notu reddetti. Kontrol 500'ü
    'karar veremem' diye geçiyordu; integration yakaladı, backend gereksiz yere yeniden yazıldı."""
    plan = notes_plan()
    ctx = {"requirement": "x", "build_mode": "parca", "plan": plan,
           "files": {"database/schema.sql": plan["contract"]["schema_sql"]}}
    ghost = NOTE_FUNCS["create_note"].replace("INSERT INTO notes (content) VALUES (?)\", (content,)",
                                              "INSERT INTO notes (content, title) VALUES (?, ?)\", (content, '')")
    ascii_only = NOTE_FUNCS["create_note"].replace("if not isinstance(content, str) or not content.strip():",
                                                   "if not isinstance(content, str) or not content.isascii():")
    for bad, reason in ((ghost, "SQL şemaya uymuyor"), (ascii_only, "Türkçe harfli")):
        llm = FuncLLM(bad={"create_note": bad})
        result = backend.run(TASK, ctx, llm)
        assert result["status"] == "done" and result["parts"][1]["attempts"] == 2, result
        assert reason in llm.prompts[2]
    # prompt'taki örnek sütun gerçek tablodan (önceki örnek row['title'] kopyalandı)
    prompt = backend.scaffold.prompt_part(plan["contract"], "P2", ["list_notes"])
    assert "row['content']" in prompt and "title" not in prompt


def test_duzeltme_turu_da_fonksiyon_fonksiyon():
    """Kod incelemesi ya da S4-07 düzeltmesi bütün dosyayı yeniden yazdırmaz: fonksiyonlar
    sorun söylenerek yeniden yazılır, iskelet korunur (tam denemede eski yol 26 sn'lik işi
    249 sn'ye çıkardı ve ilk denemede iskeleti kaybedip çöktü)."""
    plan = notes_plan()
    base = {"requirement": "x", "build_mode": "parca", "plan": plan,
            "files": {"database/schema.sql": plan["contract"]["schema_sql"]}}
    first = backend.run(TASK, base, FuncLLM())["files"]["backend/app.py"]
    task = {"title": "API", "description": "REST API\nS4-07 REVISION: fix the following conflicts without "
            "changing upstream contracts:\nbackend SQL/schema.sql column mismatch: no such column: title"}
    llm = FuncLLM()
    result = backend.run(task, {**base, "revision_files": {"backend/app.py": first}}, llm)
    assert result["status"] == "done" and result["backend_style"] == "fonksiyon"
    assert "no such column: title" in llm.prompts[1] and "Earlier version of these functions" in llm.prompts[1]
    assert "def create_note(conn, data):" in llm.prompts[1].split("Earlier version")[1]
    assert "# ==== FEATURES" in result["files"]["backend/app.py"]
    # kod incelemesi geri gönderdiyse de aynı yol
    llm = FuncLLM()
    result = backend.run(TASK, {**base, "review": {"round": 2, "feedback": "SQL injection riski"}}, llm)
    assert result["backend_style"] == "fonksiyon" and "SQL injection riski" in llm.prompts[0]


def test_iskelette_bos_govde_gecersiz_json():
    import http.client
    plan = notes_plan()
    code = backend.scaffold.assemble(plan["contract"], None, "\n\n\n".join(NOTE_FUNCS.values()))
    port = backend.free_port() if hasattr(backend, "free_port") else None
    assert backend.smoke_test(code, backend.parse_endpoints(code)) is None
    assert "json.loads(self.raw_body)" in code   # b"" -> ValueError -> 400 Invalid JSON
    assert "test_OPTIONS_preflight" in plan["spec"]["04-testing.md"] and "http.client" in plan["spec"]["04-testing.md"]
    assert 'b\\"not json\\"' in plan["spec"]["04-testing.md"] or 'b"not json"' in plan["spec"]["04-testing.md"]


def test_eklenemeyen_parca_sonrakileri_bozmaz_ve_hata_ayrintisi_modele_gider():
    """backend_deneme (28 Kasım): 2. parça (ekleme) 3 denemede de 500 aldı; 3. parça da 'POST
    eksik alanlı istekte 500' diye düştü, çünkü iskelet yazılmamış create_note'a yönlendiriyordu.
    Modele de yalnızca '500 döndü' deniyordu, asıl hata söylenmiyordu."""
    plan = notes_plan()
    ctx = {"requirement": "x", "build_mode": "parca", "plan": plan,
           "files": {"database/schema.sql": plan["contract"]["schema_sql"]}}
    broken = NOTE_FUNCS["create_note"].replace("cur = conn.execute(", "cur = conn.execute('SELECT nope FROM notes') or conn.execute(")
    llm = FuncLLM(bad={"create_note": broken})
    llm.bad_forever = True

    class Always(FuncLLM):
        def generate(self, prompt, json_mode=True):
            self.bad = {"create_note": broken}
            return super().generate(prompt, json_mode)

    llm = Always()
    result = backend.run(TASK, ctx, llm)
    statuses = [(p["no"], p["status"]) for p in result["parts"]]
    assert statuses == [(1, "tamam"), (2, "eksik"), (3, "tamam")], result["parts"]
    assert "no such column: nope" in llm.prompts[2]             # gerçek hata modele söylendi
    code = result["files"]["backend/app.py"]
    assert '"POST"' not in code.split("ROUTES = [")[1].split("]")[0]   # yazılmamış fonksiyona yol yok
    assert backend.smoke_test(code, backend.parse_endpoints(code)) is None
    nested = backend.scaffold.extract_functions(
        "def list_notes(conn, query):\n    return 500, fail(500, 'x')", ["list_notes"],
        backend.scaffold.function_specs(plan["contract"]))[1]
    assert "iç içe" in nested


# ---------------------------------------------------------------- testler: metot metot
NOTE_TESTS = {
    "test_E1_returns_array": '''def test_E1_returns_array(self):
    status, body = self.request("GET", "/api/notes")
    self.assertEqual(status, 200)
    self.assertIsInstance(body, list)''',
    "test_E1_newest_first": '''def test_E1_newest_first(self):
    a = self.create_note()
    b = self.create_note()
    ids = [n["id"] for n in self.request("GET", "/api/notes")[1]]
    self.assertLess(ids.index(b["id"]), ids.index(a["id"]))''',
    "test_H5_unknown_address": '''def test_H5_unknown_address(self):
    self.assertEqual(self.request("GET", "/")[0], 404)''',
    "test_OPTIONS_preflight": '''def test_OPTIONS_preflight(self):
    status, headers = self.options("/api/notes")
    self.assertEqual(status, 204)
    self.assertEqual(headers.get("Access-Control-Allow-Origin"), "*")''',
    "test_E2_creates": '''def test_E2_creates(self):
    note = self.create_note(content="süt al")
    self.assertEqual(note["content"], "süt al")
    self.assertIn("created_at", note)''',
    "test_H1_post_notes": '''def test_H1_post_notes(self):
    status, body = self.request_raw("POST", "/api/notes", b"not json")
    self.assertEqual((status, body), (400, {"error": "Invalid JSON"}))''',
    "test_H2_post_notes": '''def test_H2_post_notes(self):
    status, body = self.request("POST", "/api/notes", {"content": "  "})
    self.assertEqual((status, body["error"]), (400, "Content is required"))''',
    "test_H3_post_notes": '''def test_H3_post_notes(self):
    status, body = self.request("POST", "/api/notes", {"content": "x" * 1001})
    self.assertEqual((status, body["error"]), (400, "Content must be at most 1000 characters"))''',
    "test_E3_deletes": '''def test_E3_deletes(self):
    note = self.create_note()
    self.assertEqual(self.request("DELETE", f"/api/notes/{note['id']}"), (200, {"deleted": note["id"]}))
    ids = [n["id"] for n in self.request("GET", "/api/notes")[1]]
    self.assertNotIn(note["id"], ids)''',
    "test_H4_delete_notes": '''def test_H4_delete_notes(self):
    status, body = self.request("DELETE", "/api/notes/999999")
    self.assertEqual((status, body), (404, {"error": "Note not found"}))''',
}


class MethodLLM:
    """İstenen test metotlarını yazar; bazen bir sınıfın içinde (modeller böyle yazar)."""
    def __init__(self, bad=None):
        self.prompts, self.bad = [], dict(bad or {})

    def generate(self, prompt, json_mode=True):
        self.prompts.append(prompt)
        wanted = prompt.split("Tests that already exist")[0].split("Helpers you can use")[0]
        names = [n for n in NOTE_TESTS if f"- {n}  (" in wanted]
        out = [self.bad.pop(n) if n in self.bad else NOTE_TESTS[n] for n in names]
        import textwrap
        body = textwrap.indent("\n\n".join(out), "    ")
        return "```python\nclass TestAPI(unittest.TestCase):\n    def setUp(self):\n        pass\n\n" + body + "\n```"


def notes_app_and_plan():
    plan = notes_plan()
    app = backend.scaffold.assemble(plan["contract"], None, "\n\n\n".join(NOTE_FUNCS.values()))
    return plan, {"requirement": "x", "build_mode": "parca", "plan": plan, "testing_generated": False,
                  "files": {"database/schema.sql": plan["contract"]["schema_sql"], "backend/app.py": app}}


def test_testler_metot_metot_yazilir():
    plan, ctx = notes_app_and_plan()
    llm = MethodLLM()
    result = testing.run({"title": "Tests"}, ctx, llm)
    assert result["status"] == "done", result
    assert result["testing_style"] == "fonksiyon"
    assert [(p["no"], p["status"], p["attempts"]) for p in result["parts"]] == [(1, "tamam", 1), (2, "tamam", 1),
                                                                                 (3, "tamam", 1)]
    assert result["passed"] == 10 and result["failed"] == 0, result
    code = result["files"]["testing/test_app.py"]
    assert "def setUp(self)" not in code and code.count("def create_note(") == 1   # çerçeve kodun
    assert max(len(p) for p in llm.prompts) < 3500
    assert "self.options(path)" in llm.prompts[0] and "self.create_note(**fields)" in llm.prompts[0]
    assert "test_E1_returns_array" in llm.prompts[1].split("already exist")[1]


def test_bozuk_test_metodu_yalniz_kendisi_duzeltilir():
    plan, ctx = notes_app_and_plan()
    bad = NOTE_TESTS["test_E3_deletes"].replace("note = self.create_note()", "note = self.test_E2_creates()")
    llm = MethodLLM(bad={"test_E3_deletes": bad})
    result = testing.run({"title": "Tests"}, ctx, llm)
    assert result["parts"][2]["attempts"] == 2 and result["passed"] == 10
    assert "başka bir testi çağırıyor" in llm.prompts[3]
    # backend'in geçemediği test bulgudur: yeniden denenmez
    plan, ctx = notes_app_and_plan()
    wrong_backend = ctx["files"]["backend/app.py"].replace('return fail(404, "Note not found")',
                                                            'return fail(404, "Bulunamadı")')
    ctx["files"]["backend/app.py"] = wrong_backend
    result = testing.run({"title": "Tests"}, ctx, MethodLLM())
    # backend canlı kontrollerden geçtiği için model önce testini düzeltmeye çağrılır; test doğruysa
    # düzelmez ve son denemede bulgu olarak kalır (backend hatası gizlenmez)
    assert result["status"] == "done" and result["failed"] == 1 and result["parts"][2]["attempts"] == 3


def test_testler_arasi_bilgi_tasima_reddedilir():
    """Tam deneme 20261128-102737: model ilk turda self.last_created_id kullandı; 5 test düştü,
    integration testleri geri gönderdi. Artık testing adımında yakalanır."""
    plan, ctx = notes_app_and_plan()
    bad = NOTE_TESTS["test_E2_creates"].replace('note = self.create_note(content="süt al")',
                                                'note = self.request("GET", f"/api/notes/{self.last_created_id}")[1]')
    llm = MethodLLM(bad={"test_E2_creates": bad})
    result = testing.run({"title": "Tests"}, ctx, llm)
    assert result["parts"][1]["attempts"] == 2 and result["passed"] == 10, result
    assert "self.last_created_id kullanıyor" in llm.prompts[2]
    ok, problem = testing.test_scaffold.extract_methods(
        "def test_x(self):\n    self.note = self.create_note()\n    self.assertTrue(self.note)", ["test_x"],
        {"create_note"})
    assert problem is None   # kendi içinde atanan özellik serbest


# ---------------------------------------------------------------- frontend: iskelet + fonksiyon
NOTE_JS = {
    "renderNote": '''function renderNote(note) {
  return el("div", {}, el("p", {text: note.content}), el("span", {class: "meta", text: formatDate(note.created_at)}));
}''',
    "readNoteForm": '''function readNoteForm() {
  const content = document.getElementById("note-content").value.trim();
  if (!content) throw new Error("Content is required");
  return {content};
}'''}


class JsLLM:
    def __init__(self, bad=None):
        self.prompts, self.bad = [], dict(bad or {})

    def generate(self, prompt, json_mode=True):
        self.prompts.append(prompt)
        wanted = prompt.split("already exist")[0]
        names = [n for n in NOTE_JS if f"function {n}(" in wanted or f"{n}(" in wanted]
        out = [self.bad.pop(n) if n in self.bad else NOTE_JS[n] for n in names]
        return "```javascript\n" + "\n\n".join(out) + "\n```"


def test_frontend_iskelet_ve_fonksiyon():
    plan, ctx = notes_app_and_plan()
    llm = JsLLM()
    result = frontend.run({"title": "UI"}, ctx, llm)
    assert result["status"] == "done", result
    assert result["frontend_style"] == "fonksiyon"
    page = result["files"]["frontend/index.html"]
    assert "function renderNote(" in page and "function readNoteForm(" in page
    assert sum(p.get("lines", 0) for p in result["parts"]) < 15 < len(page.splitlines())
    assert "iskelet" in [p["status"] for p in result["parts"]]     # silme parçası model çağırmaz
    assert len(llm.prompts) == len([p for p in result["parts"] if p["status"] != "iskelet"])


def test_frontend_yasak_kod_geri_cevrilir_ve_duzeltilir():
    plan, ctx = notes_app_and_plan()
    bad = NOTE_JS["renderNote"].replace('return el(', 'const d = el("div"); d.innerHTML = note.content; return el(')
    llm = JsLLM(bad={"renderNote": bad})
    result = frontend.run({"title": "UI"}, ctx, llm)
    assert result["status"] == "done", result
    assert "innerHTML" not in result["files"]["frontend/index.html"].split("// ==== FEATURES")[1]
    assert any("innerHTML" in e for e in result["attempt_errors"])


def test_frontend_model_hep_bozuksa_varsayilan_gorunum_kalir():
    plan, ctx = notes_app_and_plan()

    class Broken:
        def generate(self, prompt, json_mode=True):
            return "sorry"
    result = frontend.run({"title": "UI"}, ctx, Broken())
    assert result["status"] == "done", result
    assert result.get("known_issues")
    assert "notes-list" in result["files"]["frontend/index.html"]


def test_cerceve_testlerini_kod_yazar():
    plan, ctx = notes_app_and_plan()
    c = plan["contract"]
    fixed = testing.test_scaffold.fixed_names(c)
    assert {"test_H5_unknown_address", "test_OPTIONS_preflight", "test_H1_post_notes"} <= fixed
    asked = [t["name"] for ts in testing.test_scaffold.tests_by_part(c).values() for t in ts]
    assert not fixed & set(asked)          # modelden istenmez
    llm = MethodLLM()
    result = testing.run({"title": "Tests"}, ctx, llm)
    assert result["status"] == "done" and result["failed"] == 0, result
    assert "test_OPTIONS_preflight" not in "".join(llm.prompts).split("already exist")[0]
    assert "def test_OPTIONS_preflight(self):" in result["files"]["testing/test_app.py"]


def test_sabit_id_ve_yanlis_varsayim_geri_cevrilir():
    ex = testing.test_scaffold.extract_methods
    _m, problem = ex("def test_x(self):\n    n = self.create_note()\n    self.assertEqual(n['id'], 1)",
                     ["test_x"], {"create_note"})
    assert "sabit" in problem
    # backend sağlam, model yanlış varsayımla test yazdı: hata satırıyla geri gönderilir, düzeltir
    plan, ctx = notes_app_and_plan()
    bad = NOTE_TESTS["test_E2_creates"].replace('self.assertIn("created_at", note)',
                                                 'self.assertIn("updated_at", note)')
    assert bad != NOTE_TESTS["test_E2_creates"]
    llm = MethodLLM(bad={"test_E2_creates": bad})
    result = testing.run({"title": "Tests"}, ctx, llm)
    assert result["failed"] == 0, result
    assert any("backend'e karşı geçmedi" in p and "test_E2_creates" in p for p in llm.prompts)


def test_duzeltmede_yalniz_gecmeyen_test_istenir():
    plan, ctx = notes_app_and_plan()
    bad = NOTE_TESTS["test_E2_creates"].replace('self.assertIn("created_at", note)',
                                                 'self.assertEqual(note["status"], 201)')

    class OnlyFailing(MethodLLM):
        def generate(self, prompt, json_mode=True):
            if "Yalnızca şu metotları yeniden yaz" in prompt:   # model yalnızca geçmeyeni yazar
                self.prompts.append(prompt)
                return "```python\n" + NOTE_TESTS["test_E2_creates"] + "\n```"
            return super().generate(prompt, json_mode)
    llm = OnlyFailing(bad={"test_E2_creates": bad})
    result = testing.run({"title": "Tests"}, ctx, llm)
    assert result["failed"] == 0, result
    part2 = [p for p in result["parts"] if p["no"] == 2][0]
    assert part2["attempts"] == 2


def test_model_importlari_fonksiyonun_icinde_kalir():
    ex = backend.scaffold.extract_functions
    a, _ = ex("```python\nimport datetime\ndef list_notes(conn, query):\n    datetime.datetime.now()\n"
              "    return 200, []\n```", ["list_notes"])
    b, _ = ex("```python\nfrom datetime import datetime\ndef delete_note(conn, id):\n    datetime.now()\n"
              "    return 200, {'deleted': id}\n```", ["delete_note"])
    ns = {}
    exec(a + "\n\n" + b, ns)          # sonraki import öncekinin adını ezmez
    assert ns["list_notes"](None, {}) == (200, [])
    assert ns["delete_note"](None, 3) == (200, {"deleted": 3})


def _without_delete():
    plan = notes_plan()
    funcs = {k: v for k, v in NOTE_FUNCS.items() if k != "delete_note"}
    app = backend.scaffold.assemble(plan["contract"], None, "\n\n\n".join(funcs.values()))
    return plan, {"requirement": "x", "build_mode": "parca", "plan": plan,
                  "files": {"database/schema.sql": plan["contract"]["schema_sql"], "backend/app.py": app}}


def test_backendde_olmayan_parca_frontend_ve_testte_yok():
    plan, ctx = _without_delete()
    page = frontend.run({"title": "UI"}, ctx, JsLLM())
    assert page["status"] == "done", page
    assert "DELETE" not in page["files"]["frontend/index.html"]
    assert any("backend'de olmadığı" in k for k in page.get("known_issues", []))
    tests = testing.run({"title": "Tests"}, ctx, MethodLLM())
    code = tests["files"]["testing/test_app.py"]
    assert "DELETE" not in code and tests["failed"] == 0, tests


def test_uye_eklenemediyse_odunc_testleri_istenmez():
    c = library_plan()["contract"]
    ts = testing.test_scaffold
    assert {e["name"] for e in ts.creatable(c)} == {"books", "members", "loans"}
    assert ts.unwritable_tests(c) == []
    without = {**c, "endpoints": [e for e in c["endpoints"]
                                  if not (e["entity"] == "members" and e["action"] == "create")]}
    assert {e["name"] for e in ts.creatable(without)} == {"books"}          # loan üyeye bağlı
    skip = ts.unwritable_tests(without)
    loans_create = next(e for e in c["endpoints"] if e["entity"] == "loans" and e["action"] == "create")
    assert f"test_{loans_create['id']}_creates" in skip
    assert not any(n.endswith("_returns_array") for n in skip)
    asked = [t["name"] for v in ts.tests_by_part(without).values() for t in v]
    assert not set(skip) & set(asked)
    assert "def create_loan(" not in ts.assemble(without, [])


def test_sql_sema_uyumu_ve_500_onerisi():
    c = notes_plan()["contract"]
    sc = backend.scaffold
    assert sc.sql_problems("\n\n".join(NOTE_FUNCS.values()), c["schema_sql"]) == []
    bad = 'def delete_note(conn, id):\n    conn.execute("UPDATE notes SET updated_at = 1 WHERE id = ?", (id,))\n    return 200, {}'
    assert "updated_at" in sc.sql_problems(bad, c["schema_sql"])[0]
    assert "cur = conn.execute" in backend._advice(" (hata: AttributeError(\"'sqlite3.Connection' object has no attribute 'fetchone'\"))")
    assert "import" in backend._advice(" (hata: NameError(\"name 'datetime' is not defined\"))")


def test_cikti_siniri_ollamaya_gider_ve_kesilme_soylenir(monkeypatch):
    import llm_client

    sent = {}

    class Resp:
        status_code = 200
        def raise_for_status(self):
            pass
        def json(self):
            return {"response": "x", "done_reason": "length", "eval_count": 1200}

    def post(url, json=None, timeout=None):
        sent.update(json)
        return Resp()
    monkeypatch.setattr(llm_client.requests, "post", post)
    c = llm_client.OllamaClient("m", num_ctx=1000)
    c.generate("p", json_mode=False, max_tokens=900)
    assert sent["options"] == {"num_ctx": 1000, "num_predict": 900} and c.last_truncated is True
    c.generate("p", json_mode=False)
    assert sent["options"]["num_predict"] > 3000        # tek seferde dosya yazımına yetecek kadar

    class Looping(MethodLLM):
        def generate(self, prompt, json_mode=True, max_tokens=None):
            self.prompts.append(prompt)
            self.limits = getattr(self, "limits", []) + [max_tokens]
            self.last_truncated = True
            return "```python\ndef test_E1_returns_array(self):\n    self.assertTrue(" + "1 and " * 50
    plan, ctx = notes_app_and_plan()
    llm = Looping()
    testing.run({"title": "Tests"}, ctx, llm)
    assert set(llm.limits) == {testing.PART_MAX_TOKENS}
    assert any("uzunluk sınırında kesildi" in p for p in llm.prompts)


def test_canli_deneme_bos_201_govdesini_yakalar():
    c = notes_plan()["contract"]
    empty = NOTE_FUNCS["create_note"].replace('row = conn.execute("SELECT id, content, created_at FROM notes WHERE id = ?", (cur.lastrowid,)).fetchone()',
                                              "row = cur.fetchone()")
    assert empty != NOTE_FUNCS["create_note"]
    funcs = {**NOTE_FUNCS, "create_note": empty}
    code = backend.scaffold.assemble(c, None, "\n\n\n".join(funcs.values()))
    problem = backend.smoke_test(code, backend.parse_endpoints(code))
    assert problem and "oluşturulan kaydı döndürmüyor" in problem and "lastrowid" in problem


LIB_FUNCS = r'''
def _text(data, name, label, limit):
    v = data.get(name)
    if not isinstance(v, str) or not v.strip():
        return None, fail(400, f"{label} is required")
    if len(v.strip()) > limit:
        return None, fail(400, f"{label} must be at most {limit} characters")
    return v.strip(), None


def list_books(conn, query):
    q = (query.get("q") or [""])[0] if isinstance(query.get("q"), list) else (query.get("q") or "")
    if q:
        rows = conn.execute("SELECT * FROM books WHERE lower(title) LIKE ? OR lower(author) LIKE ? ORDER BY id DESC",
                            (f"%{q.lower()}%", f"%{q.lower()}%")).fetchall()
    else:
        rows = conn.execute("SELECT * FROM books ORDER BY id DESC").fetchall()
    return 200, [row_to_dict(r) for r in rows]


def create_book(conn, data):
    title, err = _text(data, "title", "Title", 200)
    if err:
        return err
    author, err = _text(data, "author", "Author", 200)
    if err:
        return err
    cur = conn.execute("INSERT INTO books (title, author) VALUES (?, ?)", (title, author))
    return 201, row_to_dict(conn.execute("SELECT * FROM books WHERE id = ?", (cur.lastrowid,)).fetchone())


def list_members(conn, query):
    return 200, [row_to_dict(r) for r in conn.execute("SELECT * FROM members ORDER BY id DESC").fetchall()]


def create_member(conn, data):
    name, err = _text(data, "name", "Name", 200)
    if err:
        return err
    cur = conn.execute("INSERT INTO members (name) VALUES (?)", (name,))
    return 201, row_to_dict(conn.execute("SELECT * FROM members WHERE id = ?", (cur.lastrowid,)).fetchone())


def list_loans(conn, query):
    return 200, [row_to_dict(r) for r in conn.execute("SELECT * FROM loans ORDER BY id DESC").fetchall()]


def _loan_body(conn, data):
    for f, label, table, what in (("book_id", "Book id", "books", "Book"), ("member_id", "Member id", "members", "Member")):
        v = data.get(f)
        if not isinstance(v, int) or isinstance(v, bool):
            return fail(400, f"{label} must be an integer")
        if not conn.execute(f"SELECT 1 FROM {table} WHERE id = ?", (v,)).fetchone():
            return fail(400, f"{what} does not exist")
    if "returned" in data and not isinstance(data["returned"], bool):
        return fail(400, "Returned must be true or false")
    return None


def create_loan(conn, data):
    err = _loan_body(conn, data)
    if err:
        return err
    if conn.execute("SELECT 1 FROM loans WHERE book_id = ? AND returned = 0", (data["book_id"],)).fetchone():
        return fail(409, "Book is already on loan")
    cur = conn.execute("INSERT INTO loans (book_id, member_id, returned) VALUES (?, ?, ?)",
                       (data["book_id"], data["member_id"], int(bool(data.get("returned")))))
    return 201, row_to_dict(conn.execute("SELECT * FROM loans WHERE id = ?", (cur.lastrowid,)).fetchone())


def update_loan(conn, id, data):
    if not conn.execute("SELECT 1 FROM loans WHERE id = ?", (id,)).fetchone():
        return fail(404, "Loan not found")
    err = _loan_body(conn, data)
    if err:
        return err
    conn.execute("UPDATE loans SET book_id = ?, member_id = ?, returned = ? WHERE id = ?",
                 (data["book_id"], data["member_id"], int(bool(data.get("returned", True))), id))
    return 200, row_to_dict(conn.execute("SELECT * FROM loans WHERE id = ?", (id,)).fetchone())
'''


def test_sozlesme_testlerini_kod_yazar_model_yalniz_kural_testini():
    plan = library_plan()
    c = plan["contract"]
    app = backend.scaffold.assemble(c, None, LIB_FUNCS)
    assert backend.smoke_test(app, backend.parse_endpoints(app)) is None
    ctx = {"requirement": "x", "build_mode": "parca", "plan": plan,
           "files": {"database/schema.sql": c["schema_sql"], "backend/app.py": app}}

    class RuleOnly:
        def __init__(self):
            self.prompts = []

        def generate(self, prompt, json_mode=True, max_tokens=None):
            self.prompts.append(prompt)
            return '''```python
def test_H14_post_loans(self):
    loan = self.create_loan()
    body = self.valid_loan(book_id=loan["book_id"])
    status, data = self.request("POST", "/api/loans", body)
    self.assertEqual(status, 409)
    self.assertEqual(data["error"], "Book is already on loan")
```'''
    llm = RuleOnly()
    result = testing.run({"title": "Tests"}, ctx, llm)
    assert result["status"] == "done", result
    assert result["failed"] == 0 and result["passed"] == len(c["tests"]), result
    assert len(llm.prompts) == 1 and "test_H14_post_loans" in llm.prompts[0]   # yalnızca kural testi
    assert result["generated_tests"] == len(c["tests"]) - 1
    # Bağlı kayıt denetimi artık iskelette (check_body): modelin yanlış yazdığı denetime hiç
    # ulaşılmaz, cevap sözleşmedeki gibi kalır (tam deneme 20261204-152631: mesajı model yazınca
    # 'Name cannot be empty' gibi farklı metinler çıkıyordu)
    wrong = LIB_FUNCS.replace('return fail(400, "Book does not exist")', 'return fail(404, "Book does not exist")') \
        if 'return fail(400, "Book does not exist")' in LIB_FUNCS else LIB_FUNCS.replace(
            'return fail(400, f"{what} does not exist")', 'return fail(404, f"{what} does not exist")')
    ctx["files"]["backend/app.py"] = backend.scaffold.assemble(c, None, wrong)
    bad = testing.run({"title": "Tests"}, ctx, RuleOnly())
    assert bad["failed"] == 0, bad


def test_not_uygulamasinda_testing_modeli_hic_cagirmaz():
    plan, ctx = notes_app_and_plan()
    ctx.pop("testing_generated")

    class Never:
        def generate(self, *a, **k):
            raise AssertionError("model çağrılmamalı")
    result = testing.run({"title": "Tests"}, ctx, Never())
    assert result["status"] == "done" and result["failed"] == 0, result
    assert result["passed"] == len(plan["contract"]["tests"])


def test_model_cagrilmayan_is_deneme_sayisi_1_kaydedilir():
    plan, ctx = notes_app_and_plan()
    ctx.pop("testing_generated")

    class Never:
        def generate(self, *a, **k):
            raise AssertionError("model çağrılmamalı")
    assert testing.run({"title": "Tests"}, ctx, Never())["attempts"] == 1


def test_gereksinimdeki_varlik_plandan_dusmez():
    analysis = json.dumps({"app_name": "Library", "entities": [
        {"name": "books", "singular": "book", "source": "kitap kaydı", "fields": [{"name": "title", "type": "TEXT"}]},
        {"name": "members", "singular": "member", "source": "üye kaydı", "fields": [{"name": "name", "type": "TEXT"}]},
        {"name": "loans", "singular": "loan", "source": "kitap ödünç",
         "fields": [{"name": "book_id", "type": "INTEGER"}, {"name": "member_id", "type": "INTEGER"}]}],
        "operations": [{"entity": e, "action": a, "title": f"{e} {a}"} for e, a in (
            ("books", "list"), ("books", "create"), ("books", "delete"), ("members", "list"),
            ("members", "create"), ("loans", "list"), ("loans", "create"), ("loans", "update"))],
        "rules": []})
    r = "Kütüphane uygulaması: kitap ekle, listele, sil; üye ekle, listele; kitap ödünç ver, iade al"
    a = build_plan.parse_analysis(analysis, r)
    ops = {(o["entity"], o["action"]) for o in a["operations"]}
    assert {("books", "create"), ("members", "create"), ("loans", "create"), ("loans", "update")} <= ops, ops


def test_islem_modelin_alintisiyla_denetlenir():
    r = "Kütüphane uygulaması: kitap ekle, listele, sil; üye ekle, listele; kitap ödünç ver, iade al"
    analysis = json.dumps({"app_name": "Library", "entities": [
        {"name": "books", "singular": "book", "source": "kitap", "fields": [{"name": "title", "type": "TEXT"}]},
        {"name": "members", "singular": "member", "source": "üye", "fields": [{"name": "name", "type": "TEXT"}]},
        {"name": "loans", "singular": "loan", "source": "ödünç",
         "fields": [{"name": "book_id", "type": "INTEGER"}, {"name": "member_id", "type": "INTEGER"}]}],
        "operations": [
            {"entity": "books", "action": "create", "source": "kitap ekle"},
            {"entity": "books", "action": "delete", "source": "kitap ekle, listele, sil"},
            {"entity": "books", "action": "update", "source": "iade al"},          # iade kitaba ait değil
            {"entity": "members", "action": "create", "source": "üye ekle"},
            {"entity": "members", "action": "delete", "source": "üye sil"},        # gereksinimde yazmıyor
            {"entity": "loans", "action": "create", "source": "kitap ödünç ver"},
            {"entity": "loans", "action": "update", "source": "iade al"}],
        "rules": []})
    ops = {(o["entity"], o["action"]) for o in build_plan.parse_analysis(analysis, r)["operations"]}
    assert ("members", "delete") not in ops
    assert {("books", "create"), ("books", "delete"), ("members", "create"), ("loans", "create"),
            ("loans", "update")} <= ops
    # "iade al" gereksinimde geçiyor ve bir güncelleme sözcüğü: hangi tabloya ait olduğunu model söyler;
    # kod yalnızca alıntının gerçek olduğunu denetler
    assert build_plan.quoted("kitap ekle, listele, sil", r) and not build_plan.quoted("üye sil", r)
    assert not build_plan.requested(r, "update", "kitap ekle")   # alıntıda güncelleme sözcüğü yok


def test_canli_deneme_silme_500_ve_tarih_saat():
    c = notes_plan()["contract"]
    broken = NOTE_FUNCS["delete_note"].replace('cur = conn.execute("DELETE FROM notes WHERE id = ?", (id,))\n    if cur.rowcount == 0:',
                                               'conn.execute("DELETE FROM notes WHERE id = ?", (id,))\n    if conn.rowcount == 0:')
    assert broken != NOTE_FUNCS["delete_note"]
    code = backend.scaffold.assemble(c, None, "\n\n\n".join({**NOTE_FUNCS, "delete_note": broken}.values()))
    problem = backend.smoke_test(code, backend.parse_endpoints(code))
    assert problem is None   # yapım 22'den beri iskeletin bağlantısı conn.rowcount'u destekler
    schema = "CREATE TABLE IF NOT EXISTS loans (id INTEGER PRIMARY KEY, due_at DATETIME, day DATE);"
    assert backend._sample_body(schema, "loans") == {"due_at": "2026-01-31 10:00:00", "day": "2026-01-31"}


def test_ekleme_yoksa_form_yalniz_duzenlemede_gorunur():
    c = library_plan()["contract"]
    c2 = {**c, "endpoints": [e for e in c["endpoints"] if not (e["entity"] == "loans" and e["action"] == "create")]}
    page = frontend.frontend_scaffold.assemble(c2, "")
    assert '<form id="loan-form" class="card" novalidate hidden>' in page
    assert 'id="loan-submit" class="primary" type="submit">Save' in page
    assert '<form id="book-form" class="card" novalidate>' in page and "[hidden] { display: none !important; }" in page


def test_sayfa_bagli_kaydin_adini_ve_duz_tarihi_gosterir():
    c = {**library_plan()["contract"], "app_name": "library_manager"}
    page = frontend.frontend_scaffold.assemble(c, "")
    assert "<h1>Library Manager</h1>" in page
    assert "function refName(table, id)" in page and '"loans": {"book_id": "books", "member_id": "members"}' in page
    assert r"/^(\d{4})-(\d{2})-(\d{2})$/" in page                  # yalnızca tarih saat dilimiyle kaymaz
    # ödünç kartı, kitap ve üye yüklendikten sonra çizilir (refName adları bulsun)
    assert page.index("await Promise.all([loadBooks(), loadMembers()]);") < page.index("await Promise.all([loadLoans()]);")
    prompt = frontend.frontend_scaffold.prompt_part(c, next(p["id"] for p in c["parts"]
                                                            if any(e["entity"] == "loans" and e["action"] == "list"
                                                                   for e in c["endpoints"] if e["part"] == p["id"])), [])
    assert "refName('books', loan.book_id)" in prompt


def test_kaynak_adi_ortak_kelimeyle_baslasa_da_tablo_dusmez():
    """Tam deneme 20261129-122423: kaynaklar "Kütüphane kitapları/üyeleri" gibi yazılınca #87'deki
    "başka tablonun alıntısı" denetimi kitap ve üye işlemlerini düşürdü. Denetim kaldırıldı:
    ara sıra fazladan bir işlem (zararsız) tabloların düşmesinden (uygulama kullanılamaz) iyidir."""
    r = "Kütüphane uygulaması: kitap ekle, listele, sil; üye ekle, listele; kitap ödünç ver, iade al"
    analysis = json.dumps({"app_name": "Library", "entities": [
        {"name": "books", "singular": "book", "source": "Kütüphane kitapları", "fields": [{"name": "title", "type": "TEXT"}]},
        {"name": "members", "singular": "member", "source": "Kütüphane üyeleri", "fields": [{"name": "name", "type": "TEXT"}]},
        {"name": "loans", "singular": "loan", "source": "kitap ödünç",
         "fields": [{"name": "book_id", "type": "INTEGER"}, {"name": "member_id", "type": "INTEGER"}]}],
        "operations": [
            {"entity": "books", "action": "create", "source": "kitap ekle"},
            {"entity": "books", "action": "delete", "source": "kitap ekle, listele, sil"},
            {"entity": "members", "action": "create", "source": "üye ekle"},
            {"entity": "loans", "action": "create", "source": "kitap ödünç ver"},
            {"entity": "loans", "action": "update", "source": "iade al"}],
        "rules": []})
    ops = {(o["entity"], o["action"]) for o in build_plan.parse_analysis(analysis, r)["operations"]}
    assert {("books", "create"), ("books", "delete"), ("members", "create"), ("loans", "create"),
            ("loans", "update")} <= ops, ops


def test_canli_deneme_sozlesme_turu_ve_var_olani_silerken_404():
    c = notes_plan()["contract"]
    code = backend.scaffold.assemble(c, None, "\n\n\n".join(NOTE_FUNCS.values()))
    assert "FIELD_TYPES = {" in code
    wrong = NOTE_FUNCS["delete_note"].replace('cur = conn.execute("DELETE FROM notes WHERE id = ?", (id,))\n    if cur.rowcount == 0:',
                                              'conn.execute("DELETE FROM notes WHERE id = ?", (id,))\n    if not conn.execute("SELECT 1 FROM notes WHERE id = ?", (id,)).fetchone():')
    assert wrong != NOTE_FUNCS["delete_note"]
    code = backend.scaffold.assemble(c, None, "\n\n\n".join({**NOTE_FUNCS, "delete_note": wrong}.values()))
    assert "VAR OLAN" in backend.smoke_test(code, backend.parse_endpoints(code))


def test_backend_parcasi_sozlesme_testleriyle_duzeltilir():
    """Kaydı yanlış değerle saklayan ekleme: canlı deneme geçer, sözleşme testi (gönderilen değer
    kayıtta) geçmez; model test adıyla ve hata satırıyla geri çağrılır, ikinci cevapta düzeltir.
    (Önceden örnek unutulan uzunluk denetimiydi; alan denetimleri artık iskelette.)"""
    plan = notes_plan()
    ctx = {"requirement": "x", "build_mode": "parca", "plan": plan,
           "files": {"database/schema.sql": plan["contract"]["schema_sql"]}}
    wrong = NOTE_FUNCS["create_note"].replace("(content,))", "(content.upper(),))")
    assert wrong != NOTE_FUNCS["create_note"]
    llm = FuncLLM(bad={"create_note": wrong})
    result = backend.run(TASK, ctx, llm)
    assert result["status"] == "done", result
    assert any("sözleşme testleri geçmedi" in p and "test_E2_creates" in p for p in llm.prompts), llm.prompts[-1][-600:]
    assert "content.upper()" not in result["files"]["backend/app.py"]
    # model düzeltmezse parça düşmez, bulgu olarak kalır

    class Stubborn(FuncLLM):
        def generate(self, prompt, json_mode=True):
            self.bad = {"create_note": wrong}
            return super().generate(prompt, json_mode)
    result = backend.run(TASK, ctx, Stubborn())
    assert result["status"] == "done" and any("sözleşme testi geçmiyor" in k for k in result.get("known_issues", []))


def test_alinti_ayni_cumle_parcasinda_sirayla():
    r = "Kütüphane uygulaması: kitap ekle, listele, sil; üye ekle, listele; kitap ödünç ver, iade al"
    assert build_plan.quoted("kitap sil", r)          # tam deneme 125321: model kısalttı, doğru
    assert not build_plan.quoted("üye sil", r)        # üye cümlesinde "sil" yok
    assert not build_plan.quoted("sil kitap", r)
    assert "MUST have one <singular>_id field for each table it connects" in build_plan.analysis_prompt(r)


def test_tam_deneme_140615_analizi_odunc_vermeyi_kaybetmez():
    """Modelin gerçek cevabı: işlemler doğru, ama kanıtlar parçalı ("kitap ödünç ver ... üye ekle")."""
    r = "Kütüphane uygulaması: kitap ekle, listele, sil; üye ekle, listele; kitap ödünç ver, iade al"
    analysis = json.dumps({"app_name": "Library", "entities": [
        {"name": "books", "singular": "book", "source": "kitap ekle, listele, sil; kitap ödünç ver, iade al",
         "fields": [{"name": "title", "type": "TEXT", "required": True}]},
        {"name": "users", "singular": "user", "source": "üye ekle, listele", "fields": [{"name": "name", "type": "TEXT"}]},
        {"name": "loans", "singular": "loan", "source": "kitap ödünç ver, iade al",
         "fields": [{"name": "book_id", "type": "INTEGER"}, {"name": "user_id", "type": "INTEGER"}]}],
        "operations": [
            {"entity": "books", "action": "list", "source": "kitap ekle, listele"},
            {"entity": "books", "action": "create", "source": "kitap ekle"},
            {"entity": "books", "action": "delete", "source": "kitap ... sil"},
            {"entity": "users", "action": "list", "source": "üye ekle, listele"},
            {"entity": "users", "action": "create", "source": "üye ekle"},
            {"entity": "loans", "action": "create", "source": "kitap ödünç ver ... üye ekle"},
            {"entity": "loans", "action": "update", "source": "kitap ... iade al"}],
        "rules": []})
    ops = {(o["entity"], o["action"]) for o in build_plan.parse_analysis(analysis, r)["operations"]}
    assert {("books", "create"), ("books", "delete"), ("users", "create"), ("loans", "create"),
            ("loans", "update")} <= ops, ops
    assert not build_plan.requested(r, "delete", "üye sil")


def test_kayit_kurulamayan_tablonun_put_404_testi_yazilmaz():
    c = library_plan()["contract"]
    c2 = {**c, "endpoints": [e for e in c["endpoints"] if not (e["entity"] == "loans" and e["action"] == "create")]}
    ts = testing.test_scaffold
    put404 = [n for n, _p, cid, _e in c2["tests"] if any(
        x["id"] == cid and x.get("check") == "not_found" for x in c2["errors"]) and "_put_" in n]
    assert put404 and not set(put404) & set(ts.fixed_names(c2))
    assert set(put404) <= set(ts.unwritable_tests(c2))


def test_buyuk_i_ile_yazilan_alinti_eslesir():
    r = "Kütüphane uygulaması: kitap ekle, listele, sil; üye ekle, listele; kitap ödünç ver, iade al"
    assert build_plan.tr_lower("İade") == "iade"
    assert build_plan.requested(r, "update", "İade al")              # 20261202-113330
    assert build_plan.requested(r, "delete", "Kitap sil")
    assert not build_plan.requested(r, "delete", "Üye sil")


def test_sozlesme_hatasi_icin_somut_oneri():
    h = backend._failure_hints(["AssertionError: 500 != 400 : create_loan: IntegrityError('FOREIGN KEY constraint failed')"])
    assert "fetchone()" in h and "does not exist" in h



# Tam deneme 20261202-115533'te modelin gerçek (geçersiz) cevabı: üye ve ödünç tabloları
# "operations" listelerinin içine yazılmış, "name" yerine "entity" anahtarıyla.
RAW_115533 = '{"app_name": "LibraryApp", "entities": [{"name": "books", "singular": "book", "source": "kitap ekle, listele, sil", "fields": [{"name": "title", "type": "TEXT", "required": true, "max_length": 200}, {"name": "author", "type": "TEXT", "required": false, "max_length": 100}, {"name": "status", "type": "TEXT", "required": false, "max_length": 20}], "operations": [], "rules": []}] , "operations": [{"entity": "books", "action": "list", "title": "Library List", "ui": "List all books", "source": "kitap listele"}, {"entity": "books", "action": "create", "title": "Add Book", "ui": "Form to add a new book", "source": "kitap ekle"}, {"entity": "books", "action": "delete", "title": "Delete Book", "ui": "Confirm deletion of a book", "source": "kitap sil"}, {"entity": "members", "singular": "member", "source": "üye ekle, listele", "fields": [{"name": "name", "type": "TEXT", "required": true, "max_length": 100}, {"name": "email", "type": "TEXT", "required": false, "max_length": 50}], "operations": [], "rules": []}], "operations": [{"entity": "members", "action": "list", "title": "Member List", "ui": "List all members", "source": "üye listele"}, {"entity": "members", "action": "create", "title": "Add Member", "ui": "Form to add a new member", "source": "üye ekle"}, {"entity": "loans", "singular": "loan_record", "source": "kitap ödünç ver, iade al", "fields": [{"name": "book_id", "type": "INTEGER", "required": true}, {"name": "member_id", "type": "INTEGER", "required": true}], "operations": [], "rules": []}], "operations": [{"entity": "loans", "action": "create", "title": "Borrow Book", "ui": "Form to lend a book to a member", "source": "kitap ödünç ver"}, {"entity": "loans", "action": "update", "title": "Return Book", "ui": "Action to return a book to the library", "source": "iade al"}, {"entity": "books", "action": "delete", "title": "Remove Book", "ui": "Confirm removal of a book from the catalog", "source": "kitap sil"}]\n}'


def test_bozuk_analizden_butun_tablolar_kurtarilir():
    r = "Kütüphane uygulaması: kitap ekle, listele, sil; üye ekle, listele; kitap ödünç ver, iade al"
    a = build_plan.parse_analysis(RAW_115533, r)
    assert set(a["entities"]) == {"books", "members", "loans"}
    assert {("members", "create"), ("loans", "create"), ("loans", "update"), ("books", "delete")} <= \
        {(o["entity"], o["action"]) for o in a["operations"]}
    # düzgün cevapta hiçbir şey değişmez
    good = json.dumps({"app_name": "X", "entities": [{"name": "notes", "singular": "note", "source": "not",
                       "fields": [{"name": "content", "type": "TEXT"}]}],
                       "operations": [{"entity": "notes", "action": "create", "source": "not ekle"}], "rules": []})
    assert set(build_plan.parse_analysis(good, "not ekle, listele")["entities"]) == {"notes"}


def test_canli_deneme_ornegi_uzunluk_sinirina_uyar():
    schema = ('CREATE TABLE IF NOT EXISTS appointments (id INTEGER PRIMARY KEY, customer_id INTEGER, '
              'date TEXT, time TEXT, note TEXT);\nFIELD_TYPES = {"appointments": {"date": "DATE", "time": "TEXT", '
              '"note": "TEXT"}}\nFIELD_LIMITS = {"appointments": {"time": 10, "note": 5}}\n')
    body = backend._sample_body(schema, "appointments", {"customer_id": 1})
    assert body["time"] == "10:00" and len(body["note"]) <= 5 and body["date"] == "2026-01-31"



# Tam deneme 20261202-134114'te modelin gerçek cevabı: randevu tablosu "operations" içinde ve işlemsiz.
RAW_134114 = '{"app_name": "RandevuApp", "entities": [{"name": "customers", "singular": "customer", "source": "müşteri ekle, listele; randevu oluştur, listele, iptal et", "fields": [{"name": "name", "type": "TEXT", "required": true, "max_length": 100}, {"name": "phone", "type": "TEXT", "required": false, "max_length": 20}]}], "operations": [{"entity": "customers", "action": "list", "title": "Customer list", "ui": "List customers", "source": "müşteri ekle, listele; randevu oluştur, listele, iptal et"}, {"entity": "appointments", "singular": "appointment", "source": "randevu oluştur, listele, iptal et", "fields": [{"name": "customer_id", "type": "INTEGER", "required": true}, {"name": "date", "type": "DATE", "required": true}, {"name": "time", "type": "TIME", "required": true}]}], "rules": []}'


def test_islemsiz_tablonun_islemleri_kendi_kanitindan_cikarilir():
    r = "Randevu sistemi: müşteri ekle, listele; randevu oluştur, listele, iptal et"
    a = build_plan.parse_analysis(RAW_134114, r)
    assert set(a["entities"]) == {"customers", "appointments"}
    assert {("appointments", "create"), ("appointments", "delete"), ("appointments", "list")} <= \
        {(o["entity"], o["action"]) for o in a["operations"]}


def test_serbest_yazilmis_gereksinimde_her_tablo_eklenip_listelenebilir():
    """Panelden girilen serbest cümlede "kitap ekle" gibi bir fiil yok; kanıt denetimi kitap ve üye
    eklemeyi düşürüyordu, geriye kitap eklenemeyen bir kütüphane kalıyordu."""
    r = "Online kütüphane sistemi: üyeler kitap arayıp ödünç alabilsin, kütüphaneci iadeleri takip etsin"
    analysis = json.dumps({"app_name": "Library", "entities": [
        {"name": "books", "singular": "book", "source": "kitap", "fields": [{"name": "title", "type": "TEXT"}]},
        {"name": "members", "singular": "member", "source": "üye", "fields": [{"name": "name", "type": "TEXT"}]},
        {"name": "loans", "singular": "loan", "source": "ödünç", "fields": [
            {"name": "book_id", "type": "INTEGER", "references": "books"},
            {"name": "member_id", "type": "INTEGER", "references": "members"}]}],
        "operations": [
            {"entity": "books", "action": "list", "source": "kitap arayıp"},
            {"entity": "loans", "action": "create", "source": "ödünç alabilsin"},
            {"entity": "loans", "action": "update", "source": "iadeleri takip etsin"}],
        "rules": []})
    ops = {(o["entity"], o["action"]) for o in build_plan.parse_analysis(analysis, r)["operations"]}
    for table in ("books", "members", "loans"):
        assert (table, "create") in ops and (table, "list") in ops, (table, ops)
    assert ("loans", "update") in ops
    assert not any(a == "delete" for _t, a in ops)   # silme istenmedi, eklenmez


def test_alansiz_tablo_tanimlayici_alan_alir():
    """Panel denemesi 20261203: members ve books yalnızca id ile geldi; üye adı ve kitap başlığı
    olmadığı için backend ekleme fonksiyonunu yazamadı (11 deneme) ve sayfada form çıkmadı."""
    r = "Online kütüphane sistemi: üyeler kitap arayıp ödünç alabilsin, kütüphaneci iadeleri takip etsin"
    analysis = json.dumps({"app_name": "Library", "entities": [
        {"name": "members", "singular": "member", "source": "üye", "fields": []},
        {"name": "books", "singular": "book", "source": "kitap", "fields": []},
        {"name": "loans", "singular": "loan", "source": "ödünç", "fields": [
            {"name": "member_id", "type": "INTEGER", "references": "members"},
            {"name": "book_id", "type": "INTEGER", "references": "books"}]}],
        "operations": [{"entity": "loans", "action": "create", "source": "ödünç alabilsin"},
                       {"entity": "loans", "action": "update", "source": "iadeleri takip etsin"}],
        "rules": []})
    a = build_plan.parse_analysis(analysis, r)
    for table in ("members", "books"):
        own = a["entities"][table]
        assert own and own[0]["type"] == "TEXT" and own[0].get("required"), (table, own)
    # yalnızca bağlantı alanı olan tabloya ad eklenmez: bağlı kayıtların adıyla gösterilir
    assert [f["name"] for f in a["entities"]["loans"]] == ["member_id", "book_id"]
    assert "at least one field that says which record it is" in build_plan.analysis_prompt(r)


def test_alan_denetimini_iskelet_yapar_mesaj_belgedeki_gibi():
    """Tam deneme 20261204-152631: model üye eklemede 'Name cannot be empty' yazdı, belge 'Name is
    required' diyordu; 3 denemede de düzeltemedi. Alan denetimi artık iskelette, model yazmaz."""
    plan = library_plan()
    c = plan["contract"]
    # modelin kendi (yanlış mesajlı) denetimi: iskelet önce cevap verdiği için hiç çalışmaz
    funcs = LIB_FUNCS.replace("def create_member(conn, data):",
                              "def create_member(conn, data):\n"
                              "    if not str(data.get('name') or '').strip():\n"
                              "        return fail(400, 'Name cannot be empty')", 1)
    app = backend.scaffold.assemble(c, None, funcs)
    assert "def check_body(" in app and "VALIDATION = " in app
    spec = next(s for s in backend.scaffold.function_specs(c) if s["name"] == "create_member")
    assert "ALREADY checked" in "\n".join(spec["doc"])
    assert not any("is required" in d for d in spec["doc"])   # mesajlar modele ezberletilmez
    ctx = {"requirement": "x", "build_mode": "parca", "plan": plan,
           "files": {"database/schema.sql": c["schema_sql"], "backend/app.py": app}}

    class Yok:
        def generate(self, prompt, json_mode=True, max_tokens=None):
            return "```python\n```"
    result = testing.run({"title": "Tests"}, ctx, Yok())
    failing = [n for n in result.get("failing_tests", []) if "member" in n]
    assert not failing, result.get("failing_tests")


@pytest.mark.parametrize("text,expected", [
    ("Spor salonu uygulaması: üye ekle, listele, sil. Arayüz modern ve kullanışlı olsun.", False),
    ("Araba kiralama: araç ekle, listele", False),
    ("Not uygulaması: bulut yedeği olsun", False),
    ("Online kütüphane sistemi: üyeler kitap arayıp ödünç alabilsin", True),
    ("Kitap ekle, listele, ara", True),
    ("Kitaplar başlığa göre aranabilsin", True),
    ("Search books by title", True),
])
def test_arama_kelimesi_fiil_olarak_aranir(text, expected):
    """Proje 9: 'Arayüz' kelimesi 'ara' (search) sayıldı, istenmeyen arama SQL'i bozuk yazıldı."""
    assert spec_docs.mentions(text, spec_docs.SEARCH_WORDS) is expected


def test_canli_deneme_bozuk_arama_sorgusunu_liste_parcasinda_yakalar():
    """Proje 9: '... ORDER BY id DESC WHERE name LIKE ?' -> 500. Arama testi kayıt eklemeyi
    beklediği için hata integration'a kadar görünmedi; canlı deneme listeyi ?q= ile de çağırır."""
    plan = notes_plan()
    c = plan["contract"]
    bad = dict(NOTE_FUNCS)
    bad["list_notes"] = (
        "def list_notes(conn, query):\n"
        "    sql = \"SELECT id, content, created_at FROM notes ORDER BY id DESC\"\n"
        "    params = []\n"
        "    if query.get('q'):\n"
        "        sql += \" WHERE content LIKE ?\"\n"
        "        params.append('%' + query['q'] + '%')\n"
        "    return 200, [row_to_dict(r) for r in conn.execute(sql, params).fetchall()]\n")
    app = backend.scaffold.assemble(c, None, "\n\n".join(bad.values()))
    problem = backend.smoke_test(app, backend.parse_endpoints(app))
    assert problem and "?q=zq" in problem and "ORDER BY id DESC" in problem, problem
    good = backend.scaffold.assemble(c, None, "\n\n".join(NOTE_FUNCS.values()))
    assert backend.smoke_test(good, backend.parse_endpoints(good)) is None   # aramasız liste q'yu yok sayar


@pytest.mark.parametrize("insert", [
    # proje 10'daki gerçek denemeler (Add Class / Add Member)
    'created_at = datetime.now().isoformat()\n    cur = conn.execute("INSERT INTO notes (content, created_at) VALUES (?, ?)", (content, created_at))',
    'created_at = datetime.datetime.now().isoformat()\n    cur = conn.execute("INSERT INTO notes (content, created_at) VALUES (?, ?)", (content, created_at))',
    'created_at = data.get("created_at")\n    cur = conn.execute("INSERT INTO notes (content, created_at) VALUES (?, ?)", (content, created_at))',
    'cur = conn.execute("INSERT INTO notes (content, created_at) VALUES (?, ?)", (content, now()))',
])
def test_modelin_created_at_denemeleri_artik_cokmez(insert):
    """Proje 10: ders ekleme 3 denemede de created_at yüzünden düştü (datetime import edilmemiş,
    'import datetime' + datetime.now(), NOT NULL created_at = NULL). İskelet datetime ve now()
    verir, şema boş created_at'i doldurur."""
    plan = notes_plan()
    c = plan["contract"]
    funcs = dict(NOTE_FUNCS)
    funcs["create_note"] = funcs["create_note"].replace(
        'cur = conn.execute("INSERT INTO notes (content) VALUES (?)", (content,))', insert)
    assert funcs["create_note"] != NOTE_FUNCS["create_note"]
    app = backend.scaffold.assemble(c, None, "\n\n".join(funcs.values()))
    assert backend.smoke_test(app, backend.parse_endpoints(app)) is None


def test_datetime_hatasinda_dogru_satir_onerilir():
    for detail in ("create_class: NameError(\"name 'datetime' is not defined\")",
                   "create_class: AttributeError(\"module 'datetime' has no attribute 'now'\")"):
        advice = backend._advice(detail)
        assert "from datetime import datetime" in advice and "created_at" in advice, advice


def test_iskeletin_bagli_kayit_sorgusu_incelemeye_takilmaz():
    """Proje 10: kod incelemesi iskeletin check_body'sindeki birleştirilmiş SQL'i 'dinamik tablo adı'
    diye uyardı; sorgu artık sözleşmeden hazır yazılıyor."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("review_role", ROOT / "worker-agents" / "review-agent" / "role.py")
    review = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(review)
    c = library_plan()["contract"]
    app = backend.scaffold.assemble(c, None, "")
    assert not [f for f in review.review_python("backend/app.py", app) if f.rule == "dynamic-sql"]
    assert "SELECT 1 FROM books WHERE id = ?" in app


def test_backend_beklenmeden_yazilan_frontend_kullandigi_endpointleri_sozlesmeden_sayar():
    """Yapım 13: frontend backend'i beklemeden yazıldı; özette 'kullanılan endpoint'ler: -'."""
    plan = notes_plan()
    ctx = {"requirement": "x", "build_mode": "parca", "plan": plan,
           "files": {"database/schema.sql": plan["contract"]["schema_sql"]}}

    class Empty:
        def generate(self, prompt, json_mode=True, max_tokens=None):
            return "```js\n```"
    result = frontend.run({"title": "UI"}, ctx, Empty())
    assert result["status"] == "done", result
    assert set(result["endpoints_used"]) == {f"{e['method']} {e['path']}" for e in plan["contract"]["endpoints"]}
    assert "kullanılan endpoint'ler: -" not in result["summary"]


def test_ayrilmis_kelime_parametre_adi_node_olmadan_yakalanir(monkeypatch):
    """Proje 13 (Gym, Mac'te node yok): model 'function renderClass(class)' yazdı, fonksiyonların
    script'i tarayıcıda 'Unexpected token class' ile düştü; kontrol yapılamadığı için kabul edilmişti."""
    import shutil as _shutil
    fs = frontend.frontend_scaffold
    monkeypatch.setattr(_shutil, "which", lambda name: None)   # Mac'teki gibi: node yok
    bad = ("```javascript\nfunction renderClass(class) {\n  return el('div', {class: 'card'}, "
           "el('h3', {text: class.name}));\n}\n```")
    code, problem = fs.extract_functions(bad, ["renderClass"])
    assert code == "" and "'class'" in problem and "item" in problem
    good = bad.replace("(class)", "(item)").replace("class.name", "item.name")
    code, problem = fs.extract_functions(good, ["renderClass"])
    assert problem is None and "{class: 'card'}" in code   # nesne anahtarı olarak 'class' serbest
    for js in ("const delete = 1;", "let new = 2;", "items.map(class => class.name)",
               "function f(a, default) {}", "const f = (x, class) => x;"):
        assert fs.reserved_word_problem(js), js
    for js in ("item.class", "const klass = 1;", "el('p', {class: 'meta'})", "function f(item, index) {}"):
        assert fs.reserved_word_problem(js) is None, js


def test_iskelet_tasarimi_sekmeler_filtre_siralama_silme_onayi(tmp_path):
    """Tasarım turu: tablolar arası sekmeler (sayılarla), her listede filtre + sıralama, bağlı kayıt
    sayısı, iki adımlı silme, düzenlemede İptal, başarı/hata bildirimi, tema düğmesi; tek tablolu
    uygulamada sekme yok. Modelin fonksiyon sözleşmesi ve öğe kimlikleri aynı."""
    import shutil
    import subprocess
    fs = frontend.frontend_scaffold
    lib = fs.assemble(library_plan()["contract"], "")
    for needle in ['role="tablist"', 'id="books-tab"', 'id="books-count"', 'id="loans-search"', 'id="members-sort"',
                   'const BACKLINKS = {"books": [{"table": "loans"', 'const BOOL_FIELDS = ', 'id="loan-cancel"',
                   'id="theme-toggle"', 'id="notice"', 'id="error-message"', "function confirmThen(",
                   "function markEmpty(", 'showNotice(editing ? "Loan saved" : "Loan added")',
                   "@media (prefers-reduced-motion: reduce)", '<form id="book-form" class="card" novalidate>']:
        assert needle in lib, needle
    assert "DELETE" not in lib   # kütüphanede silme yok: silme kodu üretilmez
    notes = fs.assemble(notes_plan()["contract"], "")
    assert '<nav class="tabs" role="tablist" aria-label="Sections" hidden>' in notes
    assert notes.count('id="notes-count"') == 1
    assert 'confirmThen(event.currentTarget, () => deleteNote(item.id))' in notes
    assert 'showNotice("Note deleted")' in notes
    if shutil.which("node"):
        for page in (lib, notes):
            js = tmp_path / "page.js"
            js.write_text(page.split("<script>")[2].split("</script>")[0], encoding="utf-8")
            assert subprocess.run(["node", "--check", str(js)], capture_output=True).returncode == 0


def test_kanitsiz_kural_atilir_kisitlama_ifadesi_gerekir():
    """Yapım 14: DGX'e ulaşılamadı, planı yerel 7B yaptı; gereksinimde olmayan 'unique email' ve
    'aynı anda tek ders' kurallarını, kanıt olarak 'a member' yazarak ekledi (3 test 409 ile düştü)."""
    req = ("Gym app: add, list and delete members; add, list and update classes; "
           "enroll a member in a class and cancel an enrollment.")
    invented = [{"entity": "members", "action": "create", "rule": "A member must have a unique email address",
                 "source": "a member", "error": "Email address must be unique"},
                {"entity": "enrollments", "action": "create", "rule": "only one class at a time",
                 "source": "enroll a member in a class", "error": "Already enrolled"}]
    assert not any(build_plan.restriction_quote(r["source"], req) for r in invented)
    stated = req[:-1] + ". A member cannot enroll in the same class twice."
    assert build_plan.restriction_quote("cannot enroll in the same class twice", stated)
    assert build_plan.restriction_quote("ödünçteki kitap silinemez", "Kütüphane: kitap ekle, sil; ödünçteki kitap silinemez")
    assert not build_plan.restriction_quote("kitap ekle", "Kütüphane: kitap ekle, sil; ödünçteki kitap silinemez")
    assert not build_plan.restriction_quote("cannot delete", req)   # gereksinimde geçmiyor


def test_iskelet_erken_cevapta_bile_govdeyi_okur_baglanti_sifirlanmaz(tmp_path):
    """Yapım 15 (Mac): PUT /api/classes/abc gövde okunmadan 404 döndü; okunmamış baytlarla kapanan
    bağlantıyı macOS sıfırladı (ConnectionResetError). İskelet artık önce gövdeyi okur."""
    import socket
    import subprocess
    import time
    plan = library_plan()
    c = plan["contract"]
    app = backend.scaffold.assemble(c, None, LIB_FUNCS)
    (tmp_path / "app.py").write_text(app, encoding="utf-8")
    port = backend._free_port()
    proc = subprocess.Popen([sys.executable, "-I", "-c", backend._LAUNCHER, str(tmp_path / "app.py"), str(port)],
                            cwd=tmp_path, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.05)
        body = json.dumps({"title": "x" * 2_000_000, "author": "a"}).encode()
        with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
            s.sendall(b"PUT /api/loans/abc HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                      b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n")
            time.sleep(0.2)        # eski iskelet bu sırada 404 verip kapatırdı
            s.sendall(body)        # eski iskelette: BrokenPipe/ConnectionReset
            reply = b""
            while chunk := s.recv(4096):
                reply += chunk
        assert b" 404 " in reply.split(b"\r\n")[0] and b"Loan not found" in reply, reply[:200]
    finally:
        proc.terminate()
        proc.wait(5)


def test_metin_ornekleri_sinirda_kirpilir_ve_alan_adina_uyar():
    """Yapım 16: time TEXT(5) için "Test " gönderildi, backend kırptı, test_E9_creates düştü."""
    import testing_scaffold as ts
    for field, ok in ((("time", 5), lambda v: len(v) == 5 and v[2] == ":"),
                      (("phone", 20), lambda v: v.isdigit()),
                      (("email", 50), lambda v: "@" in v),
                      (("title", 5), lambda v: v == v.strip() and len(v) <= 5)):
        expr = ts.text_sample({"name": field[0], "max_length": field[1]})
        for n in (1, 7, 123):
            v = eval(expr, {"n": n})
            assert ok(v), (field, v)


def test_model_testi_sozlesmede_olmayan_alani_ve_farkli_mesaji_kullanamaz():
    """Yapım 17: kural testlerinde 'date'+'time' yerine 'date_time' uyduruldu (KeyError) ve hata
    mesajı sözleşmedekinden farklı yazıldı; iki test backend doğruyken düştü."""
    import testing_scaffold as ts
    c = library_plan()["contract"]
    helpers = {f"{k}_{e['singular']}" for e in ts.creatable(c) for k in ("create", "valid")}
    ok = '''```python
def test_H14_post_loans(self):
    body = self.valid_loan()
    status, _ = self.request("POST", "/api/loans", body)
    self.assertEqual(status, 201)
    status, data = self.request("POST", "/api/loans", self.valid_loan(book_id=body["book_id"]))
    self.assertEqual((status, data["error"]), (409, "Book is already on loan"))
```'''
    names = ["test_H14_post_loans"]
    assert ts.extract_methods(ok, names, helpers, c)[1] is None
    invented = ok.replace('self.valid_loan(book_id=body["book_id"])',
                          '{"book_id": body["book_id"], "loan_date_time": "x"}')
    problem = ts.extract_methods(invented, names, helpers, c)[1]
    assert "loan_date_time" in problem and "book_id" in problem
    assert "KeyError" not in problem and "Book is already on loan" not in problem
    reworded = ok.replace('"Book is already on loan"', '"Book already loaned"')
    assert '"Book is already on loan"' in ts.extract_methods(reworded, names, helpers, c)[1]
    prompt = ts.prompt_part(c, "P6", [])
    assert "- loans: book_id (INTEGER), member_id (INTEGER), returned (BOOLEAN)" in prompt


SAMPLE_OK = '''```sql
INSERT INTO books (id, title, author) VALUES (1, 'Sefiller', 'Victor Hugo');
INSERT INTO books (id, title, author) VALUES (2, 'Suç ve Ceza', 'Fyodor Dostoyevski');
INSERT INTO members (id, name) VALUES (1, 'Ayşe Demir');
INSERT INTO members (id, name) VALUES (2, 'Mehmet Kaya');
INSERT INTO loans (id, book_id, member_id, returned) VALUES (1, 1, 2, 0);
```'''


def test_database_gercekci_ornek_veri_yazar_hatalisini_sebebiyle_geri_gonderir():
    """Kullanıcı: 'kütüphane yaptıracaksak niye boş kitap olsun'. Şemadan sonra model örnek kayıt
    yazar; kod bunları şemaya ve sözleşmeye karşı çalıştırır, hatalıysa sebebiyle geri gönderir."""
    plan = library_plan()
    ctx = {"requirement": LIB_REQ, "build_mode": "parca", "plan": plan, "files": {}}
    bad = SAMPLE_OK.replace("VALUES (1, 1, 2, 0)", "VALUES (1, 7, 2, 0)")   # olmayan kitap

    class Llm:
        def __init__(self):
            self.prompts = []
            self.answers = ["```sql\n" + plan["contract"]["schema_sql"] + "\n```", bad, SAMPLE_OK]

        def generate(self, prompt, json_mode=True):
            self.prompts.append(prompt)
            return self.answers.pop(0)
    llm = Llm()
    result = database.run({"title": "DB"}, ctx, llm)
    assert result["status"] == "done", result
    seed = result["files"]["database/seed.sql"]
    assert "Sefiller" in seed and seed.count("INSERT INTO") == 5
    assert "5 örnek kayıt" in result["summary"]
    assert "loans.book_id (id 1) refers to a missing books row 7" in llm.prompts[2]
    assert "A book that is on loan cannot be borrowed again" in llm.prompts[1]   # kurallar da istemde
    # örnek veri yazılamazsa yapım sürer, yalnızca boş başlar
    llm2 = Llm()
    llm2.answers = [llm2.answers[0], "```sql\nDELETE FROM books;\n```", "nope"]
    result = database.run({"title": "DB"}, ctx, llm2)
    assert result["status"] == "done" and "database/seed.sql" not in result["files"]
    assert "örnek veri eklenmedi" in result["summary"]


def test_ornek_veri_alan_kurallari():
    plan = library_plan()
    ctx = {"plan": plan}
    schema = plan["contract"]["schema_sql"]
    check = database.check_samples
    assert check(SAMPLE_OK.strip("`sql\n"), schema, ctx).ok
    assert "CHECK constraint" in check("INSERT INTO books (id, title, author) VALUES (1, '  ', 'X');\n"
                               "INSERT INTO members (id, name) VALUES (1, 'A');\n"
                               "INSERT INTO loans (id, book_id, member_id) VALUES (1, 1, 1);", schema, ctx).reason
    assert "CHECK constraint" in check("INSERT INTO books (id, title, author) VALUES (1, '" + "x" * 201 + "', 'X');",
                                      schema, ctx).reason
    assert "has no rows" in check("INSERT INTO books (id, title, author) VALUES (1, 'T', 'X');", schema, ctx).reason


def test_run_py_ilk_acilista_ornek_verileri_yukler(tmp_path):
    import runpy
    import project_writer
    plan = library_plan()
    (tmp_path / "database").mkdir()
    (tmp_path / "backend").mkdir()
    (tmp_path / "database" / "schema.sql").write_text(plan["contract"]["schema_sql"], encoding="utf-8")
    (tmp_path / "database" / "seed.sql").write_text(SAMPLE_OK.strip("`sql\n"), encoding="utf-8")
    (tmp_path / "run.py").write_text(project_writer.RUN_PY, encoding="utf-8")
    mod = runpy.run_path(str(tmp_path / "run.py"), run_name="run_test")
    assert mod["load_samples"]() == 5
    with sqlite3.connect(tmp_path / "backend" / "app.db") as conn:
        assert conn.execute("SELECT title FROM books WHERE id = 1").fetchone()[0] == "Sefiller"
    assert mod["load_samples"]() == 0     # veritabanı varsa dokunmaz (kullanıcının kayıtları silinmez)


def test_analiz_dgxten_gelince_yerel_model_hic_cagrilmaz(monkeypatch):
    """5 Ara: analiz DGX'te yapıldığı halde gözden geçirme adımı Master'ın yerel modelini
    (qwen3.5:9b, ~10 GB) yükledi; ekip üyesinin 7B'si de bellekteyken Mac takasa girip dondu."""
    monkeypatch.setattr(build_plan, "_raif_analysis", lambda req, say, info=None: LIBRARY)

    class NoLocal:
        def generate(self, prompt, json_mode=True):
            raise AssertionError("yerel Master modeli çağrıldı: " + prompt[:80])
    notes = []
    plan = build_plan.plan_from_analysis(NoLocal(), LIB_REQ, notes.append, planner := {})
    assert plan and planner["where"] == "raif"
    assert any("yerel model yüklenmedi" in n for n in notes)


def test_dgx_ayarliysa_master_yerel_modeli_7b(tmp_path):
    """5 Ara: Master varsayılan 9B ile başladı, ekip üyesinin 7B'siyle birlikte Mac takasa girdi."""
    import os
    import subprocess
    conf = tmp_path / "raif_local.json"
    conf.write_text("{}", encoding="utf-8")
    code = "import sys; sys.path.insert(0, 'shared'); import config; print(config.MASTER_MODEL)"

    def model(**env):
        e = {k: v for k, v in os.environ.items() if k not in ("OLLAMA_MASTER_MODEL", "CM_RAIF", "CM_RAIF_CONFIG")}
        e.update(env)
        return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=e, capture_output=True,
                              text=True).stdout.strip()
    assert model(CM_RAIF_CONFIG=str(conf)) == "qwen2.5-coder:7b"
    assert model(CM_RAIF_CONFIG=str(tmp_path / "yok.json")) == "qwen3.5:9b-q8_0"
    assert model(CM_RAIF_CONFIG=str(conf), CM_RAIF="0") == "qwen3.5:9b-q8_0"
    assert model(CM_RAIF_CONFIG=str(conf), OLLAMA_MASTER_MODEL="gemma3:4b") == "gemma3:4b"


def test_analizde_tanimsiz_tablo_varsa_yeniden_istenir(monkeypatch):
    """İş 60 (kütüphane): DGX işlemleri ve kuralları dört tablo için yazdı, entities'e yalnızca
    books'u koydu; plan tek tablo çıktı. Artık eksik tablolar söylenerek yeniden istenir."""
    req = ("Library loan app: add, list and delete books (title); add, list and delete members (name); "
           "create and list loans (book, member). A member cannot have more than 3 loans.")
    partial = json.dumps({
        "entities": [{"name": "books", "source": "books", "fields": [{"name": "title", "type": "TEXT"}]}],
        "operations": [{"entity": e, "action": a, "title": f"{a} {e}", "source": s}
                       for e, s in (("books", "add, list and delete books"), ("members", "add, list and delete members"))
                       for a in ("create", "list", "delete")]
                      + [{"entity": "loans", "action": a, "title": f"{a} loans", "source": "create and list loans"}
                         for a in ("create", "list")],
        "rules": [{"entity": "loans", "action": "create", "rule": "max 3", "error": "Too many loans",
                   "source": "A member cannot have more than 3 loans"}]})
    assert build_plan.undefined_entities(partial, req) == ["loans", "members"]
    full = json.loads(partial)
    full["entities"] += [{"name": "members", "source": "members", "fields": [{"name": "name", "type": "TEXT"}]},
                         {"name": "loans", "source": "loans", "fields": [
                             {"name": "book_id", "type": "INTEGER"}, {"name": "member_id", "type": "INTEGER"}]}]
    monkeypatch.setattr(build_plan, "_raif_analysis", lambda r, say, info=None: partial)

    class Local:
        prompts = []

        def generate(self, prompt, json_mode=True):
            self.prompts.append(prompt)
            return json.dumps(full) if "It is incomplete: loans, members" in prompt else "{}"
    notes, llm = [], Local()
    plan = build_plan.plan_from_analysis(llm, req, notes.append, {})
    assert set(plan["resources"]) == {"books", "members", "loans"}
    assert any("tanımlanmamış" in n for n in notes) and llm.prompts
    assert any(r["status"] == 409 for r in plan["contract"]["errors"])


def test_iskelet_baglantisi_lastrowid_ve_rowcount_destekler(tmp_path):
    """Yapım 22: model create_member ve delete_enrollment'ta conn.lastrowid / conn.rowcount yazdı;
    sqlite3.Connection'da bunlar yok, üç denemede de 500 döndü ve iki uç eksik kaldı."""
    plan = library_plan()
    app = backend.scaffold.assemble(plan["contract"], None, LIB_FUNCS)
    ns = {"__name__": "generated_app"}
    exec(compile(app, "app.py", "exec"), ns)
    ns["DB"] = str(tmp_path / "t.db")
    conn = ns["db"]()
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, x TEXT)")
    conn.execute("INSERT INTO t (x) VALUES (?)", ("a",))
    assert conn.lastrowid == 1
    conn.execute("DELETE FROM t WHERE id = ?", (5,))
    assert conn.rowcount == 0
    conn.execute("DELETE FROM t WHERE id = ?", (1,))
    assert conn.rowcount == 1
    conn.close()


SLMS_SPEC = (ROOT / "tests" / "data" / "slms_spec.md").read_text(encoding="utf-8")
SLMS = json.dumps({"app_name": "Simple Library", "entities": [
    {"name": "books", "singular": "book", "source": "books", "fields": [
        {"name": "title", "type": "TEXT", "required": True, "max_length": 200,
         "messages": {"required": "Book name cannot be empty", "too_long": "Book name must be 200 characters or fewer.",
                      "invalid": "Book name is wrong"}}]}],      # son mesaj belgede yok: atılmalı
    "operations": [
        {"entity": "books", "action": "create", "title": "Add Book", "ui": "Add a book",
         "source": "the system shall save the book name"},
        {"entity": "books", "action": "list", "title": "Search Books", "ui": "Search books",
         "source": "The search shall return every book whose name contains the search text"}],
    "rules": [{"entity": "books", "action": "create", "rule": "Titles are unique (case-insensitive)",
               "source": "If a book with the same name already exists (case-insensitive comparison), it shall not be saved",
               "error": "This book already exists"}]})

SLMS_WITH_LIST = json.dumps({**json.loads(SLMS), "operations": [
    json.loads(SLMS)["operations"][0],
    {**json.loads(SLMS)["operations"][1], "query_param": "search", "sort_by": "title", "count_key": "count",
     "items_key": "books", "extra_lists": [{"path": "recent", "limit": 3}, {"path": "popular", "limit": 9}]}]})


def test_belgedeki_mesajlar_birebir_sozlesmeye_ve_backende_gecer(tmp_path):
    """Hocanın örnek belgesi (SLMS): kabul testleri "Book name cannot be empty." gibi mesajları
    birebir arıyor; sistem önceden "Title is required" üretiyordu."""
    plan = build_plan.make_plan(LayeredLLM(SLMS, '{"missing": []}'), SLMS_SPEC)
    c = plan["contract"]
    msgs = {e["message"] for e in c["errors"]}
    assert {"Book name cannot be empty.", "Book name must be 200 characters or fewer.",
            "This book already exists."} <= msgs
    assert "Book name is wrong" not in msgs and "Title is required" not in msgs
    app = backend.scaffold.assemble(c, None, r'''
def list_books(conn, query):
    rows = conn.execute("SELECT * FROM books ORDER BY id DESC").fetchall()
    return 200, [dict(r) for r in rows]


def create_book(conn, data):
    title = data["title"].strip()
    if conn.execute("SELECT 1 FROM books WHERE lower(title) = lower(?)", (title,)).fetchone():
        return fail(409, "This book already exists.")
    cur = conn.execute("INSERT INTO books (title) VALUES (?)", (title,))
    return 201, dict(conn.execute("SELECT * FROM books WHERE id = ?", (cur.lastrowid,)).fetchone())
''')
    ns = {"__name__": "slms_app"}
    exec(compile(app, "app.py", "exec"), ns)
    ns["DB"] = str(tmp_path / "t.db")
    conn = ns["db"]()
    conn.executescript(ns["SCHEMA"])
    assert ns["check_body"](conn, "POST", "books", {"title": "   "}) == (400, {"error": "Book name cannot be empty."})
    assert ns["check_body"](conn, "POST", "books", {"title": "x" * 201}) == \
        (400, {"error": "Book name must be 200 characters or fewer."})
    conn.close()
    # sözleşme testleri (kodla yazılan) aynı mesajları bekler
    import testing_scaffold as ts
    tests = ts.assemble(c, [])
    assert "Book name cannot be empty." in tests and "Title is required" not in tests


SLMS_FUNCS = r'''
def list_books(conn, query):
    rows = conn.execute("SELECT id, title, created_at FROM books ORDER BY id DESC").fetchall()
    return 200, [row_to_dict(r) for r in rows]


def create_book(conn, data):
    title = data["title"]
    if conn.execute("SELECT 1 FROM books WHERE lower(title) = lower(?)", (title,)).fetchone():
        return fail(409, "This book already exists.")
    conn.execute("INSERT INTO books (title) VALUES (?)", (title,))
    row = conn.execute("SELECT id, title, created_at FROM books WHERE id = ?", (conn.lastrowid,)).fetchone()
    return 201, row_to_dict(row)
'''


def test_belgedeki_liste_ucu_arama_siralama_sarmalayici_ve_son_kayitlar(tmp_path):
    """Örnek belge (SLMS) 5.2–5.3: GET /api/books?search= alfabetik ve {"count", "books"} döner;
    GET /api/books/recent son 3 kitabı döner. Önceden düz dizi, en yeni önce, /recent yoktu."""
    import socket
    import subprocess
    import time
    import urllib.request
    plan = build_plan.make_plan(LayeredLLM(SLMS_WITH_LIST, '{"missing": []}'), SLMS_SPEC)
    c = plan["contract"]
    lists = [e for e in c["endpoints"] if e["action"] == "list"]
    assert [e["path"] for e in lists] == ["/api/books", "/api/books/recent"]
    assert lists[0]["shape"] == {"param": "search", "fields": ["title"], "order": ["title", "asc"],
                                 "limit": None, "wrap": ["count", "books"]}
    assert lists[1]["reuse"] == lists[0]["id"] and lists[1]["shape"]["limit"] == 3
    assert '"count"' in lists[0]["ok"] and "?search=" in lists[0]["ok"]
    code = backend.scaffold.assemble(c, None, SLMS_FUNCS)
    assert backend.validate(code, {"plan": plan, "build_mode": "parca"}).ok
    for part in c["parts"]:
        assert backend._contract_test_failures(c, part["id"], code) == {}, part["id"]
    (tmp_path / "app.py").write_text(code, encoding="utf-8")
    port = backend._free_port()
    proc = subprocess.Popen([sys.executable, "-I", "-c", backend._LAUNCHER, str(tmp_path / "app.py"), str(port)],
                            cwd=tmp_path, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def call(method, path, body=None):
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.05)
        for t in ("Clean Code", "Dune", "Clean Architecture", "Zebra Stripes"):
            assert call("POST", "/api/books", {"title": "  " + t + "  "})[0] == 201
        assert call("POST", "/api/books", {"title": "clean code"}) == (409, {"error": "This book already exists."})
        assert call("POST", "/api/books", {"title": ""}) == (400, {"error": "Book name cannot be empty."})
        status, data = call("GET", "/api/books?search=%20CLEAN%20")
        assert status == 200 and data["count"] == 2
        assert [b["title"] for b in data["books"]] == ["Clean Architecture", "Clean Code"]   # AC-6/AC-7
        assert call("GET", "/api/books?search=xyz123")[1] == {"count": 0, "books": []}        # AC-8
        assert call("GET", "/api/books")[1]["count"] == 4                                      # 5.2 boş arama
        status, data = call("GET", "/api/books/recent")
        assert status == 200 and [b["title"] for b in data["books"]] == ["Zebra Stripes", "Clean Architecture", "Dune"]
        assert call("GET", "/api/books/1")[0] == 404     # tek kitap adresi yok
    finally:
        proc.terminate()
        proc.wait(5)
    page = frontend.frontend_scaffold.assemble({**c, "pages": []}, "")   # sekmeli (sayfasız) düzen
    assert '(await api("GET", "/api/books" + (' in page and '?search=' in page and '["books"]' in page


def _slms_contract():
    return build_plan.make_plan(LayeredLLM(SLMS_WITH_LIST, '{"missing": []}'), SLMS_SPEC)["contract"]


def test_belgedeki_sayfalar_metinler_ve_kabul_testleri_okunur():
    """SLMS §3, §6, §7: iki sayfa ve menü, belgedeki metinler, AC tablosu (kod okur, model değil)."""
    import page_spec
    c = _slms_contract()
    assert [(p["id"], p["heading"]) for p in c["pages"]] == [("add-book", "Add a Book"), ("search-books", "Search Books")]
    form, recent = c["pages"][0]["blocks"]
    assert form["labels"] == {"title": "Book name"} and form["button"] == "Save" and form["saved"] == "Book saved."
    assert recent["kind"] == "recent" and recent["limit"] == 10
    search = c["pages"][1]["blocks"][0]
    assert (search["found"], search["none"], search["empty_none"]) == ("{n} books found", "No books found.", True)
    assert c["texts"]["server_error"] == "Server error, please try again."
    assert [a["id"] for a in c["acceptance"]] == [f"AC-{i}" for i in range(1, 13)]
    assert '"  Dune  "' in c["acceptance"][4]["steps"]          # tırnak içi boşluk korunur
    # sayfa tarif etmeyen belge: eski tek sayfa
    assert page_spec.pages_from("Basit bir not uygulaması: not ekle, listele, sil") == []


def test_sayfa_duzeni_menu_ve_belgedeki_metinlerle_kurulur():
    c = _slms_contract()
    fs = frontend.frontend_scaffold
    page = fs.assemble(c, "")
    for text in ('class="page-link" href="#add-book"', '>Search Books</a>', '>Book name</label>', '>Save</button>',
                 '"Book saved."', '"{n} books found"', '"No books found."', '"Server error, please try again."',
                 'id="search-books-text" type="search"'):
        assert text in page, text
    assert fs.syntax_error(page.split("<script>")[-1].split("</script>")[0]) is None
    assert frontend.validate(page, {"endpoints": c["endpoints"]}).ok
    # backend ekleme ucunu yazamadıysa sayfa düzeni kurulmaz (çökme yok)
    without = {**c, "endpoints": [e for e in c["endpoints"] if e["action"] != "create"]}
    assert fs.live_pages(without) == [] and 'class="page-link"' not in fs.assemble(without, "")


def _slms_files(tmp_path, funcs=None):
    c = _slms_contract()
    (tmp_path / "app.py").write_text(backend.scaffold.assemble(c, None, funcs or SLMS_FUNCS), encoding="utf-8")
    (tmp_path / "test_app.py").write_text(testing.test_scaffold.assemble(c, []), encoding="utf-8")
    return c


def _run_unittest(folder):
    import subprocess
    out = subprocess.run([sys.executable, "-m", "unittest", "test_app"], cwd=folder, capture_output=True,
                         text=True, timeout=60)
    return out.returncode, out.stderr


def test_kabul_testleri_kodla_yazilir_ve_backende_karsi_gecer(tmp_path):
    c = _slms_files(tmp_path)
    names = [n for n, _d, _s in testing.test_scaffold.acceptance_methods(c)]
    assert names == [f"test_AC_{i}" for i in range(1, 13)]
    src = (tmp_path / "test_app.py").read_text()
    assert "self.skipTest('checked in the browser" in src            # AC-12 menü
    assert "'  Dune  '" in src and "self.restart()" in src
    code, err = _run_unittest(tmp_path)
    assert code == 0, err[-1500:]
    assert "OK (skipped=2)" in err


def test_kabul_testi_bozuk_backendi_yakalar(tmp_path):
    """Tekrar denetimi büyük/küçük harfe duyarlıysa AC-3 düşer."""
    _slms_files(tmp_path, SLMS_FUNCS.replace("WHERE lower(title) = lower(?)", "WHERE title = ?"))
    code, err = _run_unittest(tmp_path)
    assert code != 0 and "FAIL: test_AC_3" in err


def test_sayfalar_tarayicida_kabul_adimlarini_gecer(tmp_path):
    """AC-1…AC-12'nin arayüz adımları gerçek tarayıcıda (Playwright yoksa atlanır)."""
    pw = pytest.importorskip("playwright.sync_api")
    import socket
    import subprocess
    import time
    c = _slms_files(tmp_path)
    (tmp_path / "index.html").write_text(frontend.frontend_scaffold.assemble(c, ""), encoding="utf-8")
    port = 9000
    try:
        socket.create_connection(("127.0.0.1", port), 0.2).close()
        pytest.skip("9000 portu dolu")
    except OSError:
        pass
    proc = subprocess.Popen([sys.executable, "-I", "-c", backend._LAUNCHER, str(tmp_path / "app.py"), str(port)],
                            cwd=tmp_path, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), 0.2).close()
                break
            except OSError:
                time.sleep(0.05)
        with pw.sync_playwright() as p:
            try:
                browser = p.chromium.launch()
            except Exception as exc:   # tarayıcı kurulu değil
                pytest.skip(f"chromium yok: {exc}")
            pg = browser.new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto((tmp_path / "index.html").as_uri())
            text = lambda sel: pg.inner_text(sel)   # noqa: E731

            def save(value, enter=False):
                pg.fill("#book-title", value)
                (pg.press("#book-title", "Enter") if enter else pg.click("#book-submit"))
                pg.wait_for_function("!document.getElementById('book-submit').disabled")
                pg.wait_for_timeout(150)
            assert pg.is_visible("#add-book-heading") and text("label[for=book-title]") == "Book name"   # FR-3
            save("Clean Code")
            assert text("#add-book-message") == "Book saved."                                          # AC-1
            assert text("#add-book-recent li:first-child").startswith("Clean Code")
            save("")
            assert text("#add-book-message") == "Book name cannot be empty."                           # AC-2
            save("clean code", enter=True)
            assert text("#add-book-message") == "This book already exists."                            # AC-3
            for value in ("  Dune  ", "Clean Architecture", "<script>alert(1)</script>"):
                save(value)
            assert text("#add-book-recent li:nth-child(3)").startswith("Dune")                         # AC-5
            pg.click("a[data-page=search-books]")
            pg.wait_for_selector("#search-books-heading", state="visible")
            assert pg.get_attribute("a[data-page=search-books]", "aria-current") == "page"              # AC-12
            assert not pg.is_visible("#add-book-heading")

            def search(value):
                pg.fill("#search-books-text", value)
                pg.click("#search-books-submit")
                pg.wait_for_timeout(250)
                return pg.locator("#search-books-results li span:first-child").all_inner_texts()
            assert search("clean") == ["Clean Architecture", "Clean Code"]                             # AC-6
            assert text("#search-books-count") == "2 books found"
            assert search(" CLEAN ") == ["Clean Architecture", "Clean Code"]                          # AC-7
            search("xyz123")
            assert text("#search-books-count") == "No books found."                                    # AC-8
            assert search("") == []                                                                    # AC-9
            assert search("script") == ["<script>alert(1)</script>"] and not errors                    # AC-10
            assert text("#search-books-count") == "1 book found"
            proc.terminate()
            proc.wait(5)
            pg.click("a[data-page=add-book]")
            pg.wait_for_selector("#book-title", state="visible")
            save("Offline")
            assert text("#add-book-message") == "Server error, please try again."                      # NFR-6
            browser.close()
    finally:
        proc.terminate()


def test_alan_denetimini_tekrarlayan_kural_atilir():
    """11 Ara panel denemesi (SLMS, DGX qwen3:30b-a3b): boş ad, 200 karakter ve boşluk kırpma bir de
    409'lu kural olarak yazıldı (H4–H6); testler 409 bekledi, backend belgedeki gibi 400 döndü."""
    data = json.loads(SLMS_WITH_LIST)
    data["rules"] = [
        {"entity": "books", "action": "create", "rule": r, "source": r, "error": e} for r, e in (
            ("Leading and trailing spaces shall be removed from the book name before saving.", "Not allowed"),
            ("An empty book name (or one with only spaces) shall not be saved.", "Book name cannot be empty."),
            ("A book name longer than 200 characters shall not be saved.", "Book name must be 200 characters or fewer."),
            ("If a book with the same name already exists (case-insensitive comparison), it shall not be saved.",
             "This book already exists."))]
    got = build_plan.parse_analysis(json.dumps(data), SLMS_SPEC)
    assert [r["error"] for r in got["rules"]] == ["This book already exists."]
    c = build_plan.make_plan(LayeredLLM(json.dumps(data), '{"missing": []}'), SLMS_SPEC)["contract"]
    assert [(e["status"], e["message"]) for e in c["errors"] if e["status"] == 409] == [(409, "This book already exists.")]


def test_benzer_ikinci_belge_de_okunur():
    """SLMS'e benzeyen ama ifadesi farklı belge: 'Page title', 'labeled', 'An "Add" button',
    'If nothing matches', 'Find "ada"' (önceki satırın verisine dayanır), 'Add X twice'."""
    import page_spec
    spec = (Path(__file__).parent / "data" / "contacts_spec.md").read_text(encoding="utf-8")
    pages = page_spec.pages_from(spec)
    assert [(p["title"], p["heading"], p["button"]) for p in pages] == [
        ("New Contact", "Add a Contact", "Add"), ("Find Contacts", "Find Contacts", "Find")]
    assert pages[0]["labels"] == ["Full name"] and pages[0]["recent"] == 5 and pages[0]["saved"] == "Contact added."
    assert (pages[1]["found"], pages[1]["none"], pages[1]["empty_none"]) == ("{n} contacts found", "No contacts found.", True)
    assert page_spec.texts_from(spec) == {"server_error": "Cannot connect to server."}
    an = {"app_name": "Contact Book", "entities": [{"name": "contacts", "source": "contact", "fields": [
        {"name": "full_name", "type": "TEXT", "required": True, "max_length": 100,
         "messages": {"required": "Name is required.", "too_long": "Name is too long."}}]}],
        "operations": [{"entity": "contacts", "action": "create", "title": "Add contact", "source": "Add"},
                       {"entity": "contacts", "action": "list", "title": "Find contacts", "source": "Find Contacts"}],
        "rules": [{"entity": "contacts", "action": "create", "rule": "duplicate name",
                   "source": "A duplicate name (case-insensitive) shall not be saved.", "error": "Contact already exists."}]}
    c = build_plan.make_plan(LayeredLLM(json.dumps(an), '{"missing": []}'), spec)["contract"]
    src = {n: s for n, _d, s in testing.test_scaffold.acceptance_methods(c)}
    assert src["test_AC_2"].count("full_name='Alan Turing'") == 2 and "409" in src["test_AC_2"]
    assert "full_name='Ada Lovelace'" in src["test_AC_3"] and "assertEqual(len(rows), 1" in src["test_AC_3"]
    assert "skipTest" not in "".join(src.values())


def test_tekil_isim_ie_ile_biten_sozcukler():
    """11 Ara film listesi belgesi: 'movies' → 'movy' oluyordu (create_movy, 'Add movy')."""
    assert [spec_docs.singular(n) for n in ("movies", "cookies", "user_movies", "categories", "cities", "books")] == \
        ["movie", "cookie", "user_movie", "category", "city", "book"]

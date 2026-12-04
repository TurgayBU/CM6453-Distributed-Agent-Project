"""RAIF DGX ile otomatik plan analizi (raif_client).

Sahte bir RAIF sunucusu gerçek sayfaların biçimini taklit eder (2026-12-04'te uygulama içi
tarayıcıyla okunan yapı): /auth/login formu, dosya sayfasındaki csrf_token, multipart yükleme,
/jobs/start, iş tablosu, log sayfasındaki <pre>, /files/download ve delete_path.
"""
import json
import re
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "master-agent", ROOT / "shared"):
    sys.path.insert(0, str(p))

import build_plan  # noqa: E402
import raif_client  # noqa: E402

REQ = "Kütüphane uygulaması: kitap ekle, listele, sil; üye ekle, listele; kitap ödünç ver, iade al"
# DGX'in gerçek cevabı (job 29, qwen3:30b-a3b)
ANALYSIS = json.dumps({"app_name": "LibraryApp", "entities": [
    {"name": "books", "singular": "book", "source": "kitap", "fields": [
        {"name": "title", "type": "TEXT", "required": True, "max_length": 200},
        {"name": "author", "type": "TEXT", "required": True, "max_length": 200}]},
    {"name": "members", "singular": "member", "source": "üye", "fields": [
        {"name": "name", "type": "TEXT", "required": True, "max_length": 200},
        {"name": "email", "type": "TEXT", "required": True, "max_length": 200}]},
    {"name": "loans", "singular": "loan", "source": "ödünç", "fields": [
        {"name": "book_id", "type": "INTEGER", "required": True},
        {"name": "member_id", "type": "INTEGER", "required": True},
        {"name": "borrow_date", "type": "DATE", "required": True},
        {"name": "return_date", "type": "DATE", "required": False}]}],
    "operations": [
        {"entity": "books", "action": "create", "title": "Add Book", "source": "kitap ekle"},
        {"entity": "books", "action": "list", "title": "List Books", "source": "kitap listele"},
        {"entity": "books", "action": "delete", "title": "Delete Book", "source": "kitap sil"},
        {"entity": "members", "action": "create", "title": "Add Member", "source": "üye ekle"},
        {"entity": "members", "action": "list", "title": "List Members", "source": "üye listele"},
        {"entity": "loans", "action": "create", "title": "Borrow Book", "source": "kitap ödünç ver"},
        {"entity": "loans", "action": "update", "title": "Return Book", "source": "iade al"}],
    "rules": []}, ensure_ascii=False)
LOGIN_FORM = ('<form method="post"><input type="text" name="username">'
              '<input type="password" name="password"><button type="submit">Login</button></form>')


class FakeRaif:
    """mode: ok (analiz yazılır), ham (geçersiz JSON), fail (iş Failed, çıktı yok),
    never (iş hiç bitmez). polls: çıktı kaçıncı durum sorgusundan sonra görünür."""

    def __init__(self, mode="ok", polls=2, password="dogru"):
        self.mode, self.polls, self.password = mode, polls, password
        self.files, self.jobs, self.uploads, self.deleted = {}, {}, [], []
        self.status_calls = 0
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status, body, ctype="text/html; charset=utf-8", headers=()):
                data = body if isinstance(body, bytes) else body.encode()
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                for k, v in headers:
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def _redirect(self, where, cookie=None):
                self.send_response(303)
                self.send_header("Location", where)
                if cookie:
                    self.send_header("Set-Cookie", cookie)
                self.end_headers()

            def _authed(self):
                return "session=ok" in (self.headers.get("Cookie") or "")

            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                q = dict(urllib.parse.parse_qsl(url.query))
                if url.path == "/auth/login":
                    return self._send(200, LOGIN_FORM)
                if not self._authed():
                    return self._redirect("/auth/login")
                if url.path == "/dgx/":
                    msg = q.get("m", "")
                    return self._send(200, f"<div>{msg}</div><h1>DGX Spark Projects</h1>")
                if url.path == "/dgx/projects/12/files":
                    folder = q.get("path", ".")
                    names = "".join(f"<tr><td>{n.split('/', 1)[1]}</td><td>file</td></tr>"
                                    for n in fake.files if n.startswith(folder + "/"))
                    return self._send(200, f'<form><input type="hidden" name="csrf_token" value="tok&amp;1">'
                                           f'</form><table><tr><th>Name</th><th>Type</th></tr>{names}</table>')
                if url.path == "/dgx/projects/12/jobs":
                    fake.status_calls += 1
                    rows = ""
                    for no, job in sorted(fake.jobs.items(), reverse=True):
                        fake.advance(no)
                        rows += (f"<tr><td>{no}</td><td>Turgay</td><td>{job['script']}</td>"
                                 f"<td>{job['status']}</td><td>-</td><td>View Log</td></tr>")
                    return self._send(200, "<table><tr><th>Job</th><th>User</th><th>Script</th><th>Status</th>"
                                           f"<th>Created</th><th>Log</th></tr>{rows}</table>")
                m = re.fullmatch(r"/dgx/projects/12/jobs/(\d+)/log", url.path)
                if m:
                    return self._send(200, "<h1>DGX Job Log</h1><pre>Traceback: model yok &lt;x&gt;</pre>")
                if url.path == "/dgx/projects/12/files/download":
                    path = q.get("file", "")
                    if path in fake.files:
                        return self._send(200, fake.files[path], "application/octet-stream")
                    return self._redirect("/dgx/projects/12/files?path=outputs")
                return self._send(404, "yok")

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                url = urllib.parse.urlsplit(self.path)
                if url.path == "/auth/login":
                    form = dict(urllib.parse.parse_qsl(body.decode()))
                    if form.get("username") == "turgaybozoglu" and form.get("password") == fake.password:
                        return self._redirect("/dgx/", "session=ok; Path=/")
                    return self._send(200, "<p>Invalid credentials</p>" + LOGIN_FORM)
                if not self._authed():
                    return self._redirect("/auth/login")
                if url.path == "/dgx/projects/12/files":
                    ctype = self.headers.get("Content-Type", "")
                    if ctype.startswith("multipart/form-data"):
                        text = body.decode("utf-8")
                        assert 'name="csrf_token"\r\n\r\ntok&1\r\n' in text
                        assert 'name="action"\r\n\r\nupload_file' in text
                        folder = re.search(r'name="relative_path"\r\n\r\n([^\r]*)', text).group(1)
                        name = re.search(r'filename="([^"]+)"', text).group(1)
                        content = text.split("\r\n\r\n", 4)[-1].rsplit("\r\n--", 1)[0]
                        fake.files[f"{folder}/{name}"] = content.encode()
                        fake.uploads.append((folder, name, content))
                        return self._redirect(f"/dgx/projects/12/files?path={folder}")
                    form = dict(urllib.parse.parse_qsl(body.decode()))
                    assert form["csrf_token"] == "tok&1"
                    if form.get("action") == "delete_path":
                        fake.deleted.append(form["target_path"])
                        fake.files.pop(form["target_path"], None)
                    return self._redirect(f"/dgx/projects/12/files?path={form.get('relative_path', '.')}")
                if url.path == "/dgx/projects/12/jobs/start":
                    script = dict(urllib.parse.parse_qsl(body.decode()))["script_name"]
                    if f"workspace/{script}" not in fake.files:
                        return self._redirect("/dgx/projects/12/jobs")
                    no = 28 + len(fake.jobs)
                    fake.jobs[no] = {"script": script, "status": "Running", "seen": 0}
                    msg = urllib.parse.quote(f"DGX job {no} started successfully.")
                    return self._redirect(f"/dgx/?m={msg}")
                return self._send(404, "yok")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def advance(self, no):
        job = self.jobs[no]
        job["seen"] += 1
        if job["seen"] < self.polls or self.mode == "never" or job["status"] != "Running":
            return
        stem = job["script"][:-3]
        script = self.files[f"workspace/{job['script']}"].decode()
        assert f"OUT_JSON = '{stem}.json'" in script and "qwen3:30b-a3b" in script
        if self.mode == "ok":
            self.files[f"outputs/{stem}_bilgi.json"] = b"{}"
            self.files[f"outputs/{stem}.json"] = ANALYSIS.encode()
            job["status"] = "Completed"
        elif self.mode == "ham":
            self.files[f"outputs/{stem}_bilgi.json"] = b"{}"
            self.files[f"outputs/{stem}_ham.txt"] = b"We are given a requirement..."
            job["status"] = "Completed"
        elif self.mode == "fail":
            job["status"] = "Failed"

    def conf(self, **kw):
        return {**raif_client.DEFAULTS, "url": self.url, "username": "turgaybozoglu", "password": "dogru",
                "project_id": 12, "poll_sn": 0.01, **kw}


@pytest.fixture
def raif():
    servers = []

    def make(**kw):
        servers.append(FakeRaif(**kw))
        return servers[-1]
    yield make
    for s in servers:
        s.server.shutdown()


def test_analiz_dgx_isiyle_alinir_ve_dosyalar_temizlenir(raif):
    fake = raif()
    notes = []
    raw = raif_client.analysis_via_raif(REQ, notes.append, fake.conf())
    assert json.loads(raw)["app_name"] == "LibraryApp"
    (folder, name, content), = fake.uploads
    assert folder == "workspace" and name.startswith("cm_plan_") and name.endswith(".py")
    assert REQ in content and "document-ai-ollama:11434" in content
    assert any("iş 28 başladı" in n for n in notes) and any("analiz alındı" in n for n in notes)
    stem = name[:-3]
    assert set(fake.deleted) == {f"workspace/{name}", f"outputs/{stem}.json", f"outputs/{stem}_bilgi.json"}
    assert not fake.files   # RAIF'te iz bırakmaz


def test_yanlis_sifre_master_kendi_modeline_duser(raif):
    fake = raif(password="baska")
    notes = []
    assert raif_client.analysis_via_raif(REQ, notes.append, fake.conf()) is None
    assert "girişi başarısız" in notes[-1] and "kendi modeliyle" in notes[-1]
    assert not fake.uploads


@pytest.mark.parametrize("mode,expect", [("ham", "geçerli JSON üretmedi"), ("fail", "'Failed' ile bitti")])
def test_basarisiz_is_master_kendi_modeline_duser(raif, mode, expect):
    fake = raif(mode=mode)
    notes = []
    assert raif_client.analysis_via_raif(REQ, notes.append, fake.conf()) is None
    assert expect in notes[-1], notes
    if mode == "fail":
        assert "model yok <x>" in notes[-1]   # log'un sonu nota eklenir
    assert not [f for f in fake.files if f.startswith("workspace/")]


def test_bitmeyen_is_sure_dolunca_birakilir(raif):
    fake = raif(mode="never")
    notes = []
    t = [0.0]
    raw = raif_client.analysis_via_raif(REQ, notes.append, fake.conf(timeout_min=1),
                                        sleep=lambda s: t.__setitem__(0, t[0] + 20), clock=lambda: t[0])
    assert raw is None and "1 dk içinde bitmedi" in notes[-1] and "Running" in notes[-1]


def test_ayar_dosyasi_ve_kapatma(tmp_path, monkeypatch):
    f = tmp_path / "raif_local.json"
    monkeypatch.setenv("CM_RAIF_CONFIG", str(f))
    assert raif_client.settings() is None   # dosya yok
    f.write_text(json.dumps({"username": "turgaybozoglu", "password": "", "project_id": 12}))
    assert raif_client.settings() is None   # şifre boş
    f.write_text(json.dumps({"username": "turgaybozoglu", "password": "x", "project_id": 12,
                             "url": "https://raif.beykoz.edu.tr/"}))
    conf = raif_client.settings()
    assert conf["model"] == "qwen3:30b-a3b" and conf["url"] == "https://raif.beykoz.edu.tr"
    assert raif_client.label(conf) == "RAIF DGX qwen3:30b-a3b"
    monkeypatch.setenv("CM_RAIF", "0")
    assert raif_client.settings() is None


def test_giris_bilgileri_git_e_girmez():
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "shared/raif_local.json" in ignored
    example = json.loads((ROOT / "shared" / "raif_local.example.json").read_text(encoding="utf-8"))
    assert example["password"] == "" and example["username"] == ""


class SadeceInceleme:
    def __init__(self):
        self.prompts = []

    def generate(self, prompt, json_mode=True, max_tokens=None):
        self.prompts.append(prompt)
        return '{"missing": []}'


def test_master_plani_dgx_analiziyle_kurar(raif, tmp_path, monkeypatch):
    """Ekip modunda Master'ın make_plan'ı: ayar dosyası varsa analiz DGX'ten gelir,
    yerel model yalnızca gözden geçirme sorusunu cevaplar."""
    fake = raif()
    f = tmp_path / "raif_local.json"
    f.write_text(json.dumps(fake.conf()), encoding="utf-8")
    monkeypatch.setenv("CM_RAIF_CONFIG", str(f))
    monkeypatch.delenv("CM_ANALYSIS_FILE", raising=False)
    llm = SadeceInceleme()
    plan = build_plan.make_plan(llm, REQ)
    tables = {e["name"] for e in plan["contract"]["entities"]}
    assert tables == {"books", "members", "loans"}
    ops = {(e["entity"], e["action"]) for e in plan["contract"]["endpoints"]}
    assert ("loans", "update") in ops and ("books", "delete") in ops
    assert not any("Analyse ONLY the requirement" in p for p in llm.prompts)
    assert fake.uploads
    # panelin Plan kartı: planı RAIF DGX yaptı, iş numarası ve süre
    planner = plan["planner"]
    assert planner["where"] == "raif" and planner["job"] == 28 and planner["model"] == "qwen3:30b-a3b"
    assert planner["seconds"] >= 0 and planner["total_seconds"] >= planner["seconds"]

    import sqlite3
    import progress
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE requirements (id INTEGER PRIMARY KEY, requirement_text TEXT, created_at TEXT)")
    conn.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, task_id TEXT, requirement_id INTEGER, category TEXT, "
                 "title TEXT, description TEXT, status TEXT)")
    conn.execute("CREATE TABLE task_routing (id INTEGER PRIMARY KEY, task_id INTEGER, agent_id INTEGER, "
                 "dispatch_status TEXT, sent_at TEXT, error_message TEXT)")
    conn.execute("CREATE TABLE agents (id INTEGER PRIMARY KEY, agent_name TEXT, model_name TEXT)")
    conn.execute("INSERT INTO requirements VALUES (1, ?, '2026-12-04 15:00:00')", (REQ,))
    build_plan.save_plan(conn, 1, plan)
    card = progress.requirement_progress(conn, 1)["plan"]
    assert card["where"] == "raif" and card["job"] == 28
    assert card["tables"] == ["books", "members", "loans"] and card["endpoints"] >= 7 and card["parts"]


def test_dgx_ulasilamazsa_master_kendi_modeliyle_planlar(tmp_path, monkeypatch):
    f = tmp_path / "raif_local.json"
    f.write_text(json.dumps({"url": "http://127.0.0.1:9", "username": "u", "password": "p", "project_id": 12}))
    monkeypatch.setenv("CM_RAIF_CONFIG", str(f))
    monkeypatch.delenv("CM_ANALYSIS_FILE", raising=False)
    notes = []
    assert build_plan._raif_analysis(REQ, notes.append) is None
    assert "ulaşılamadı" in notes[-1]
    # tam planda: Master yerel modelle planlar, kart sebebini gösterir
    plan = build_plan.make_plan(SadeceInceleme(), REQ)
    assert plan["planner"]["where"] == "local" and "ulaşılamadı" in plan["planner"]["raif_error"]


def test_sertifika_dogrulanir_kok_sertifikalar_certifiden():
    """macOS python.org Python'u: CERTIFICATE_VERIFY_FAILED (20261204). Doğrulama kapanmaz,
    kök sertifikalar certifi'den gelir."""
    import ssl
    ctx = raif_client.ssl_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    certifi = pytest.importorskip("certifi")
    assert ctx.get_ca_certs() or Path(certifi.where()).is_file()
    client = raif_client.RaifClient("https://raif.beykoz.edu.tr", "u", "p", 12)
    https = [h for h in client.opener.handlers if isinstance(h, __import__("urllib.request").request.HTTPSHandler)]
    assert https and https[0]._context.verify_mode == ssl.CERT_REQUIRED

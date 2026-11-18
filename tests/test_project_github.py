"""S4-01 proje klasörü ve projeyi kullanıcının GitHub hesabına gönderme.

GitHub yerine sahte bir sunucu kullanılır; gerçek hesaba dokunulmaz. Sahte sunucu
her yazma isteğini kaydeder: kullanıcının mevcut repolarına hiç yazılmadığı test edilir.
"""
import copy
import io
import json
import os
import sqlite3
import stat
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import requests

from control_center import ControlCenter
from db_writer import save_run, save_task_result
from dispatcher import dispatch
from distribution import dispatch_ready
from github_publisher import GitHubError, GitHubSession, repo_record, repo_slug
from project_writer import collect_files, project_files, project_zip, safe_path, write_project
from shared.protocol import make_task_result
from task_dependencies import add_dependencies

ROOT = Path(__file__).resolve().parent.parent
DB_DIR = ROOT / "worker-agents" / "database-agent" / "db"
sys.path.insert(0, str(DB_DIR))
sys.path.insert(0, str(ROOT / "requirements-service"))
import server as panel  # noqa: E402

W = {"coding": 0.4, "reasoning": 0.4, "context": 0.2}
TASKS = [
    {"category": c, "title": t, "description": "x", "priority": i + 1, "weights": W}
    for i, (c, t) in enumerate([("database", "Şema"), ("backend", "API"),
                                ("frontend", "Arayüz"), ("testing", "Testler")])
]
REQUIREMENT = "Online kütüphane sistemi: üyeler kitap arayıp ödünç alabilsin"
FILES = {
    "database": {"database/schema.sql": "CREATE TABLE IF NOT EXISTS books (id INTEGER PRIMARY KEY);"},
    "backend": {"backend/app.py": "ENDPOINTS = []\n", "../../evil.py": "x", "/etc/passwd": "x",
                ".git/config": "x", "README.md": "ajanın README'si"},
    "frontend": {"frontend/index.html": "<html><body>Kütüphane</body></html>"},
    "testing": {"testing/test_app.py": "import unittest\n"},
}


# ------------------------------------------------------------------ veritabanı
@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "agents.db"
    with sqlite3.connect(path) as conn:
        conn.executescript((DB_DIR / "schema.sql").read_text(encoding="utf-8"))
    return path


def build(db_path, text=REQUIREMENT, upto=("database", "backend", "frontend", "testing"), fail=()):
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        tasks = add_dependencies(copy.deepcopy(TASKS))
        routes = dispatch(tasks)
        req_id = save_run(conn, text, tasks, routes)
        ids = {r["task"].task_type: (r["task"].task_id, r["target_agent"]) for r in routes}
        for cat in upto:
            task_id, agent = ids[cat]
            status = "failed" if cat in fail else "done"
            save_task_result(conn, make_task_result(task_id, agent, status,
                                                    files={} if status == "failed" else FILES[cat],
                                                    error="rol hatası" if status == "failed" else "",
                                                    summary=f"{cat} özeti"))
            dispatch_ready(conn, send=lambda a, p: True)
        conn.commit()
    return req_id if isinstance(req_id, int) else 1


# ------------------------------------------------------------------ proje klasörü
def test_guvensiz_yollar_yazilmaz():
    for bad in ("../x.py", "/etc/passwd", "a/../../x", ".git/config", "README.md", "run.py", "", "a\x00b"):
        assert safe_path(bad) is None, bad
    assert str(safe_path("backend/app.py")) == "backend/app.py"
    assert str(safe_path("backend\\app.py")) == "backend/app.py"


def test_proje_klasoru_yazilir(db_path, tmp_path):
    req = build(db_path)
    root = tmp_path / "projects"
    with sqlite3.connect(db_path) as conn:
        written = write_project(conn, req, root)
    target = root / str(req)
    assert written["path"] == str(target)
    for rel in ("database/schema.sql", "backend/app.py", "frontend/index.html",
                "testing/test_app.py", "README.md", "run.py"):
        assert (target / rel).is_file(), rel
    assert not (root / "evil.py").exists() and not (target / ".git").exists()
    readme = (target / "README.md").read_text(encoding="utf-8")
    assert REQUIREMENT in readme and "ajanın README'si" not in readme
    assert "| Backend |" in readme and "backend özeti" in readme and "python3 run.py" in readme
    compile((target / "run.py").read_text(encoding="utf-8"), "run.py", "exec")
    assert "PYTHONPATH=. python3 -m unittest discover -s ../testing" in readme


def test_readmedeki_test_komutu_calisir(tmp_path):
    """README'deki komut, testing/test_app.py'nin backend/app.py'yi import etmesini sağlar."""
    import subprocess
    (tmp_path / "backend").mkdir()
    (tmp_path / "testing").mkdir()
    (tmp_path / "backend" / "app.py").write_text("VALUE = 42\n")
    (tmp_path / "testing" / "test_app.py").write_text(
        "import unittest\nfrom app import VALUE\n\n"
        "class T(unittest.TestCase):\n    def test_value(self):\n        self.assertEqual(VALUE, 42)\n")
    env = dict(os.environ, PYTHONPATH=".")
    out = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "../testing"],
                         cwd=tmp_path / "backend", env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert "Ran 1 test" in out.stderr


def test_yarim_yapimda_readme_not_dusur_ve_basarisizlar_yazilmaz(db_path, tmp_path):
    req = build(db_path, upto=("database", "backend"), fail=("backend",))
    with sqlite3.connect(db_path) as conn:
        assert sorted(collect_files(conn, req)) == ["database/schema.sql"]
        write_project(conn, req, tmp_path)
    readme = (tmp_path / str(req) / "README.md").read_text(encoding="utf-8")
    assert "başarısız" in readme and "yapım tamamlanmadan" in readme
    assert not (tmp_path / str(req) / "run.py").exists()  # backend yok


def test_dosya_yoksa_klasor_acilmaz_ve_zip(db_path, tmp_path):
    req = build(db_path, upto=())
    with sqlite3.connect(db_path) as conn:
        assert write_project(conn, req, tmp_path) is None
    assert project_zip(tmp_path, req) is None
    req2 = build(db_path, text="İkinci")
    with sqlite3.connect(db_path) as conn:
        write_project(conn, req2, tmp_path)
    (tmp_path / str(req2) / "backend" / "app.db").write_bytes(b"sqlite")  # çalıştırınca oluşan
    names = zipfile.ZipFile(io.BytesIO(project_zip(tmp_path, req2))).namelist()
    assert f"proje-{req2}/backend/app.py" in names
    assert not any(n.endswith(".db") for n in names)


def test_repo_adi():
    assert repo_slug(REQUIREMENT) == "cm6453-online-kutuphane-sistemi"
    assert repo_slug("Öğrenci İşleri Şubesi") == "cm6453-ogrenci-isleri-subesi"
    assert repo_slug("???") == "cm6453-proje"
    assert len(repo_slug("a " * 100)) <= 60


# ------------------------------------------------------------------ sahte GitHub
class FakeGitHub:
    """GitHub'ın kullandığımız uçlarını taklit eder ve her yazmayı kaydeder."""

    def __init__(self, existing=("cm6453-online-kutuphane-sistemi", "onemli-projem")):
        self.login = "turgay"
        self.token = "gho_test"
        self.pending_polls = 1
        self.deny = False
        self.revoked = False
        self.repos = {f"turgay/{n}": {"head": "c0", "files": {"README.md": "mevcut"}} for n in existing}
        self.existing = set(self.repos)
        self.writes = []
        self.counter = 0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body=None):
                data = json.dumps(body or {}).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _body(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.headers.get("Content-Type", "").startswith("application/json"):
                    return json.loads(raw or b"{}")
                return dict(p.split("=", 1) for p in raw.decode().split("&") if "=" in p)

            def _authed(self):
                ok = self.headers.get("Authorization") == f"Bearer {fake.token}" and not fake.revoked
                if not ok:
                    self._send(401, {"message": "Bad credentials"})
                return ok

            def do_POST(self):
                body = self._body()
                if self.path == "/login/device/code":
                    assert body["client_id"] == "cid" and body["scope"] == "public_repo"
                    return self._send(200, {"device_code": "dev", "user_code": "ABCD-1234",
                                            "verification_uri": "https://github.com/login/device",
                                            "expires_in": 900, "interval": 0})
                if self.path == "/login/oauth/access_token":
                    if fake.deny:
                        return self._send(200, {"error": "access_denied"})
                    if fake.pending_polls > 0:
                        fake.pending_polls -= 1
                        return self._send(200, {"error": "authorization_pending"})
                    return self._send(200, {"access_token": fake.token, "expires_in": 28800,
                                            "token_type": "bearer", "scope": "public_repo"})
                if not self._authed():
                    return
                fake.writes.append(("POST", self.path))
                if self.path == "/user/repos":
                    full = f"{fake.login}/{body['name']}"
                    if full in fake.repos:
                        return self._send(422, {"message": "name already exists on this account"})
                    fake.repos[full] = {"head": "init", "files": {"README.md": "auto"}}
                    return self._send(201, {"full_name": full, "html_url": f"https://github.com/{full}",
                                            "owner": {"login": fake.login}, "default_branch": "main"})
                fake.counter += 1
                sha = f"s{fake.counter}"
                if self.path.endswith("/git/commits"):
                    return self._send(201, {"sha": sha, "html_url": f"https://github.com/c/{sha}"})
                return self._send(201, {"sha": sha})

            def do_GET(self):
                if not self._authed():
                    return
                if self.path == "/user":
                    return self._send(200, {"login": fake.login, "name": "Turgay", "avatar_url": "a"})
                if "/git/ref/heads/" in self.path:
                    repo = "/".join(self.path.split("/")[2:4])
                    return self._send(200, {"object": {"sha": fake.repos[repo]["head"]}})
                if "/git/commits/" in self.path:
                    return self._send(200, {"tree": {"sha": "tree0"}})
                return self._send(404, {"message": "Not Found"})

            def do_PUT(self):
                self._body()
                if self._authed():
                    fake.writes.append(("PUT", self.path))
                    self._send(200, {"names": ["cm6453-generated"]})

            def do_PATCH(self):
                body = self._body()
                if self._authed():
                    fake.writes.append(("PATCH", self.path))
                    repo = "/".join(self.path.split("/")[2:4])
                    fake.repos[repo]["head"] = body["sha"]
                    self._send(200, {"object": {"sha": body["sha"]}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def written_repos(self):
        return {"/".join(p.split("/")[2:4]) for _, p in self.writes if p.startswith("/repos/")}


@pytest.fixture
def fake_github(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    fake = FakeGitHub()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


def session(fake, tmp_path, **kw):
    return GitHubSession(client_id="cid", web_url=fake.url, api_url=fake.url,
                         token_file=kw.pop("token_file", tmp_path / "gh" / "github.json"),
                         sleep=lambda s: time.sleep(0.01), **kw)


def wait_login(gh, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = gh.status()
        if st["logged_in"] or (st["error"] and not st["pending"]):
            return st
        time.sleep(0.02)
    raise AssertionError("giriş tamamlanmadı")


# ------------------------------------------------------------------ giriş
def test_device_flow_giris_ve_hatirlanmayan_token(fake_github, tmp_path):
    gh = session(fake_github, tmp_path)
    st = gh.start_login(remember=False)
    assert st["pending"]["user_code"] == "ABCD-1234" and not st["logged_in"]
    st = wait_login(gh)
    assert st["logged_in"] and st["login"] == "turgay" and st["pending"] is None
    assert "token" not in json.dumps(st)  # durum cevabında token yok
    assert not (tmp_path / "gh" / "github.json").exists()  # beni hatırla seçilmedi


def test_beni_hatirla_dosyasi_yalnizca_kullaniciya_acik(fake_github, tmp_path):
    gh = session(fake_github, tmp_path)
    gh.start_login(remember=True)
    wait_login(gh)
    path = tmp_path / "gh" / "github.json"
    assert path.exists()
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    again = session(fake_github, tmp_path)  # panel yeniden başlatıldı
    assert again.status()["login"] == "turgay"
    again.logout()
    assert not path.exists() and not again.status()["logged_in"]


def test_giris_reddedilirse(fake_github, tmp_path):
    fake_github.deny = True
    gh = session(fake_github, tmp_path)
    gh.start_login()
    st = wait_login(gh)
    assert not st["logged_in"] and st["error"] == "Giriş iptal edildi."


def test_sure_dolunca_ve_izin_geri_alininca_cikis(fake_github, tmp_path):
    gh = session(fake_github, tmp_path)
    gh.start_login()
    wait_login(gh)
    gh._expires_at = time.time() - 1
    st = gh.status()
    assert not st["logged_in"] and "süresi doldu" in st["error"]

    gh.start_login()
    wait_login(gh)
    fake_github.revoked = True
    with pytest.raises(GitHubError) as exc:
        gh._fetch_user()
    assert exc.value.status == 401 and not gh.status()["logged_in"]


# ------------------------------------------------------------------ gönderme
@pytest.fixture
def logged_in(fake_github, tmp_path):
    gh = session(fake_github, tmp_path)
    gh.start_login()
    wait_login(gh)
    return gh


def test_yeni_repo_ad_cakisirsa_numara_ve_mevcut_repolara_dokunulmaz(fake_github, logged_in, db_path, tmp_path):
    req = build(db_path)
    with sqlite3.connect(db_path) as conn:
        write_project(conn, req, tmp_path)
        result = logged_in.publish(conn, req, REQUIREMENT, project_files(tmp_path, req), "ilk")
    # "cm6453-online-kutuphane-sistemi" kullanıcıda zaten var: -2 açıldı
    assert result["created"] and result["full_name"] == "turgay/cm6453-online-kutuphane-sistemi-2"
    assert result["files"] == 6
    assert fake_github.written_repos() == {"turgay/cm6453-online-kutuphane-sistemi-2"}
    for repo in fake_github.existing:
        assert fake_github.repos[repo]["head"] == "c0"  # mevcut repolar değişmedi
    assert ("PUT", "/repos/turgay/cm6453-online-kutuphane-sistemi-2/topics") in fake_github.writes
    with sqlite3.connect(db_path) as conn:
        rec = repo_record(conn, req)
    assert rec["owner"] == "turgay" and rec["last_commit_sha"] == result["commit_sha"]


def test_ayni_yapim_tekrar_gonderilince_yeni_repo_acilmaz(fake_github, logged_in, db_path, tmp_path):
    req = build(db_path)
    with sqlite3.connect(db_path) as conn:
        write_project(conn, req, tmp_path)
        first = logged_in.publish(conn, req, REQUIREMENT, project_files(tmp_path, req), "1")
        second = logged_in.publish(conn, req, REQUIREMENT, project_files(tmp_path, req), "2")
    assert not second["created"] and second["full_name"] == first["full_name"]
    assert second["commit_sha"] != first["commit_sha"]
    assert [w for w in fake_github.writes if w[1] == "/user/repos"] == [("POST", "/user/repos")] * 2  # 422 + 201


def test_kayit_degistirilse_bile_baskasinin_reposuna_yazilmaz(fake_github, logged_in, db_path, tmp_path):
    req = build(db_path)
    with sqlite3.connect(db_path) as conn:
        write_project(conn, req, tmp_path)
        logged_in.publish(conn, req, REQUIREMENT, project_files(tmp_path, req), "1")
        # biri veritabanında kaydı kullanıcının mevcut reposuna çevirse
        conn.execute("UPDATE github_repos SET full_name = 'baskasi/onemli-projem'")
        conn.commit()
        fake_github.writes.clear()
        with pytest.raises(GitHubError) as exc:
            logged_in.publish(conn, req, REQUIREMENT, project_files(tmp_path, req), "2")
    assert exc.value.status == 403 and fake_github.writes == []


def test_bos_proje_ve_girissiz_gonderme(fake_github, tmp_path, db_path):
    gh = session(fake_github, tmp_path)
    with sqlite3.connect(db_path) as conn:
        with pytest.raises(GitHubError, match="dosya yok"):
            gh.publish(conn, 1, REQUIREMENT, {}, "x")
        with pytest.raises(GitHubError) as exc:
            gh.publish(conn, 1, REQUIREMENT, {"a.txt": "a"}, "x")
    assert exc.value.status == 401


# ------------------------------------------------------------------ panel API
@pytest.fixture
def panel_api(db_path, tmp_path, logged_in):
    cc = ControlCenter(db_path, projects_dir=tmp_path / "projects", github=logged_in,
                       master_url="http://127.0.0.1:8000")
    srv = panel.make_server("127.0.0.1", 0, db_path=db_path, control=cc)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    s = requests.Session()
    s.trust_env = False
    yield cc, s, f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()
    srv.server_close()
    cc.shutdown()


def test_api_gonder_zip_ve_ilerleme(panel_api, db_path, fake_github):
    cc, s, base = panel_api
    req = build(db_path)
    assert s.get(f"{base}/api/github/status", timeout=5).json()["login"] == "turgay"
    r = s.get(f"{base}/api/project.zip", timeout=5)
    assert r.status_code == 200 and r.headers["Content-Type"] == "application/zip"
    assert f"proje-{req}/run.py" in zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    pub = s.post(f"{base}/api/github/publish", json={}, timeout=10).json()
    assert pub["full_name"].startswith("turgay/cm6453-")
    prog = s.get(f"{base}/api/progress", timeout=5).json()
    assert prog["project"]["github"]["html_url"] == pub["html_url"]
    assert "backend/app.py" in prog["project"]["files"]
    assert any("GitHub:" in e["message"] for e in cc.events.since(0))


def test_api_baska_siteden_ve_baska_bilgisayardan_istek_reddedilir(panel_api, monkeypatch, db_path, fake_github):
    cc, s, base = panel_api
    build(db_path)
    port = base.rsplit(":", 1)[1]
    # panelin kendi sayfası: izinli
    ok = s.get(f"{base}/api/github/status", headers={"Origin": f"http://localhost:{port}"}, timeout=5)
    assert ok.status_code == 200 and "Access-Control-Allow-Origin" not in ok.headers
    # kötü niyetli bir site tarayıcı üzerinden
    fake_github.writes.clear()
    bad = s.post(f"{base}/api/github/publish", json={}, headers={"Origin": "https://evil.example"}, timeout=5)
    assert bad.status_code == 403 and fake_github.writes == []
    pre = s.options(f"{base}/api/github/publish", headers={"Origin": "https://evil.example"}, timeout=5)
    assert "Access-Control-Allow-Origin" not in pre.headers
    assert s.get(f"{base}/api/project.zip", headers={"Origin": "https://evil.example"},
                 timeout=5).status_code == 403
    # Tailscale'deki başka bir bilgisayar
    monkeypatch.setattr(panel.RequirementHandler, "LOCAL_CLIENTS", ())
    remote = s.post(f"{base}/api/github/publish", json={}, timeout=5)
    assert remote.status_code == 403 and "yalnızca paneli çalıştıran" in remote.json()["error"]
    assert fake_github.writes == []
    # ajanların kullandığı diğer adresler etkilenmez
    assert s.get(f"{base}/api/system", timeout=5).headers["Access-Control-Allow-Origin"] == "*"


def test_ajan_sonucu_gelince_klasor_yazilir(db_path, tmp_path):
    """ControlCenter: TASK_RESULT kaydedilince proje klasörü güncellenir."""
    cc = ControlCenter(db_path, projects_dir=tmp_path / "p", master_url="http://127.0.0.1:8000")
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        tasks = add_dependencies(copy.deepcopy(TASKS))
        routes = dispatch(tasks)
        save_run(conn, REQUIREMENT, tasks, routes)
        conn.commit()
    db_route = next(r for r in routes if r["task"].task_type == "database")
    # sıradaki görevler ağa gönderilmesin; sonucun kaydı ve klasör yazımı gerçek kodla
    cc._client_for = lambda requirement_id: (lambda agent, payload: True)
    cc.poll_once = lambda: {}
    cc._record_result(make_task_result(db_route["task"].task_id, db_route["target_agent"], "done",
                                       files=FILES["database"]))
    assert (tmp_path / "p" / "1" / "database" / "schema.sql").exists()
    assert (tmp_path / "p" / "1" / "README.md").exists()

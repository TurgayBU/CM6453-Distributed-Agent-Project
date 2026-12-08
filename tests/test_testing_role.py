"""S3-04: Testing Agent rolü testleri. Gerçek Ollama gerekmez; FakeLLM kullanılır."""
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "worker-agents" / "common"))
sys.path.insert(0, str(ROOT / "master-agent"))

_spec = importlib.util.spec_from_file_location(
    "testing_role", ROOT / "worker-agents" / "testing-agent" / "role.py")
role = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(role)

import codegen  # noqa: E402

# Backend Agent'ın ürettiği örnek app.py (testler bunu test edecek)
GOOD_APP = '''
import json
import sqlite3
from http.server import BaseHTTPRequestHandler, HTTPServer

SCHEMA = """
CREATE TABLE IF NOT EXISTS books (id INTEGER PRIMARY KEY, title TEXT, author TEXT,
                                  available INTEGER DEFAULT 1);
"""

ENDPOINTS = [
    {"method": "GET", "path": "/api/books", "description": "List books"},
    {"method": "POST", "path": "/api/books", "description": "Create a book"},
]


def connect(path="app.db"):
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    return conn


class Handler(BaseHTTPRequestHandler):
    def _json(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        rows = connect().execute("SELECT id, title, author FROM books").fetchall()
        self._json(200, [dict(zip(("id", "title", "author"), r)) for r in rows])


if __name__ == "__main__":
    HTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
'''

CONTEXT = {"requirement": "Online kütüphane sistemi",
           "files": {"backend/app.py": GOOD_APP}}
TASK = {"title": "Test", "description": "Backend API için birim testleri"}

# LLM'in üretmesi beklenen iyi test kodu
GOOD_TEST = '''
import json
import threading
import unittest
import urllib.request
from http.server import HTTPServer

from app import Handler, connect

class TestBookAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_get_books_returns_200(self):
        url = f"http://127.0.0.1:{self.port}/api/books"
        with urllib.request.urlopen(url) as resp:
            self.assertEqual(resp.status, 200)

    def test_get_books_returns_json_list(self):
        url = f"http://127.0.0.1:{self.port}/api/books"
        with urllib.request.urlopen(url) as resp:
            data = json.loads(resp.read())
            self.assertIsInstance(data, list)

    def test_endpoints_list_exists(self):
        from app import ENDPOINTS
        self.assertIsInstance(ENDPOINTS, list)
        self.assertGreater(len(ENDPOINTS), 0)

if __name__ == "__main__":
    unittest.main()
'''


def fenced(code, text="Here are the tests:"):
    return f"{text}\n```python\n{code}\n```\nGood luck!"


class FakeLLM:
    """Sırayla verilen cevapları döndürür; gelen promptları saklar."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts = []
        self.json_modes = []

    def generate(self, prompt, json_mode=True):
        self.prompts.append(prompt)
        self.json_modes.append(json_mode)
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


# --- prompt -----------------------------------------------------------------

def test_prompt_contains_requirement_and_rules():
    prompt = role.build_prompt(TASK, CONTEXT)
    assert "Online kütüphane sistemi" in prompt
    assert "Backend API" in prompt
    assert "unittest" in prompt
    assert "__main__" in prompt
    assert "test_*" in prompt or "test_" in prompt


def test_prompt_contains_app_code():
    prompt = role.build_prompt(TASK, CONTEXT)
    assert "ENDPOINTS" in prompt
    assert "Handler" in prompt


def test_prompt_without_app_code_still_works():
    prompt = role.build_prompt(TASK, {"requirement": "Todo"})
    assert "Todo" in prompt
    assert "unittest" in prompt


def test_prompt_includes_previous_error():
    prompt = role.build_prompt(TASK, CONTEXT, previous_error="test metodu yok")
    assert "rejected because: test metodu yok" in prompt


# --- validate ---------------------------------------------------------------

def test_good_test_passes():
    check = role.validate(GOOD_TEST, CONTEXT, run_tests=False)
    assert check.ok, check.reason
    assert check.details["test_count"] == 3


@pytest.mark.parametrize("code, fragment", [
    ("", "boş"),
    ("def broken(:\n    pass", "derlenmiyor"),
    (GOOD_TEST.replace("import unittest", "import unittest\nimport pytest"), "pytest"),
    (GOOD_TEST.replace('if __name__ == "__main__":\n    unittest.main()',
                       'unittest.main()'),
     "__main__"),
    (GOOD_TEST.replace("def test_get_books_returns_200", "def check_get_books_returns_200")
          .replace("def test_get_books_returns_json_list", "def check_get_books_returns_json_list")
          .replace("def test_endpoints_list_exists", "def check_endpoints_list_exists"),
     "test_"),
])
def test_bad_code_rejected(code, fragment):
    check = role.validate(code, CONTEXT, run_tests=False)
    assert not check.ok
    assert fragment in check.reason


def test_validate_with_run_tests_catches_broken_test():
    """Test dosyasında import hatası varsa _run_tests yakalar."""
    broken_test = GOOD_TEST.replace("from app import Handler, connect",
                                    "from app import NonExistentThing")
    check = role.validate(broken_test, CONTEXT, run_tests=True)
    assert not check.ok
    assert "çalıştırılamadı" in check.reason


def test_validate_with_run_tests_passes_good_test():
    """İyi test kodu hem statik hem dinamik kontrolden geçer."""
    check = role.validate(GOOD_TEST, CONTEXT, run_tests=True)
    assert check.ok, check.reason


# --- _count_test_cases ------------------------------------------------------

def test_count_test_cases():
    assert role._count_test_cases(GOOD_TEST) == 3


def test_count_test_cases_empty():
    assert role._count_test_cases("class Foo:\n    def bar(self): pass") == 0


def test_count_test_cases_syntax_error():
    assert role._count_test_cases("def broken(:") == 0


# --- run --------------------------------------------------------------------

def test_run_success_first_try_and_json_mode_off():
    llm = FakeLLM(fenced(GOOD_TEST))
    result = role.run(TASK, CONTEXT, llm)
    assert result["status"] == "done"
    assert result["attempts"] == 1
    assert result["files"]["testing/test_app.py"].strip().startswith("import")
    assert result["test_count"] == 3
    assert llm.json_modes == [False]


def test_run_retries_with_error_feedback():
    bad_code = "import pytest\nimport unittest\n\nclass T(unittest.TestCase):\n    def test_x(self): pass\n\nif __name__ == '__main__':\n    unittest.main()"
    llm = FakeLLM(fenced(bad_code), fenced(GOOD_TEST))
    result = role.run(TASK, CONTEXT, llm)
    assert result["status"] == "done"
    assert result["attempts"] == 2
    assert "rejected because" not in llm.prompts[0]
    assert "pytest" in llm.prompts[1]


def test_run_gives_up_after_max_attempts():
    llm = FakeLLM("I cannot do this")
    result = role.run(TASK, CONTEXT, llm, max_attempts=2)
    assert result["status"] == "failed"
    assert result["attempts"] == 2
    assert "2 denemede" in result["error"]
    assert len(llm.prompts) == 2


def test_run_stops_when_llm_unreachable():
    class DownLLM:
        def generate(self, prompt, json_mode=True):
            raise ConnectionError("Ollama kapalı")

    result = role.run(TASK, CONTEXT, DownLLM())
    assert result["status"] == "failed"
    assert result["attempts"] == 1
    assert "Ollama kapalı" in result["error"]


def test_run_works_with_client_without_json_mode():
    class OldLLM:
        def generate(self, prompt):
            return fenced(GOOD_TEST)

    assert role.run(TASK, CONTEXT, OldLLM())["status"] == "done"


# --- S4-03: unittest parser, sınıflandırma, TASK_RESULT.details ve tekrar çalıştırma ---

def test_parse_unittest_all_passing():
    out = (
        "test_a (test_app.TestBookAPI.test_a) ... ok\n"
        "test_b (test_app.TestBookAPI.test_b) ... ok\n"
        "test_c (test_app.TestBookAPI.test_c) ... ok\n\n"
        "----------------------------------------------------------------------\n"
        "Ran 3 tests in 0.012s\n\n"
        "OK\n"
    )
    report = role.unittest_report.parse_unittest_output(out)
    assert report["tests_run"] == 3
    assert report["passed"] == 3
    assert report["failed"] == 0
    assert report["skipped"] == 0
    assert report["failing_tests"] == []


def test_parse_unittest_failures_errors_and_skips():
    out = (
        "test_create (test_app.TestBookAPI.test_create) ... FAIL\n"
        "test_crash (test_app.TestBookAPI) ... ERROR\n"
        "test_list (test_app.TestBookAPI.test_list) ... ok\n"
        "test_skip (test_app.TestBookAPI.test_skip) ... skipped 'later'\n"
        "======================================================================\n"
        "FAIL: test_create (test_app.TestBookAPI.test_create)\n"
        "----------------------------------------------------------------------\n"
        "AssertionError: 500 != 201\n"
        "======================================================================\n"
        "ERROR: test_crash (test_app.TestBookAPI)\n"
        "----------------------------------------------------------------------\n"
        "RuntimeError: boom\n"
        "----------------------------------------------------------------------\n"
        "Ran 6 tests in 0.045s\n\n"
        "FAILED (failures=1, errors=1, skipped=1)\n"
    )
    report = role.unittest_report.parse_unittest_output(out)
    # passed = tests_run - failures - errors (skips are not failures)
    assert report["tests_run"] == 6
    assert report["passed"] == 4
    assert report["failed"] == 2
    assert report["skipped"] == 1
    assert report["failing_tests"] == ["TestBookAPI.test_create", "TestBookAPI.test_crash"]


def test_parse_unittest_no_tests_collected():
    out = "----------------------------------------------------------------------\nRan 0 tests in 0.000s\n\nOK\n"
    report = role.unittest_report.parse_unittest_output(out)
    assert report == {"tests_run": 0, "passed": 0, "failed": 0, "skipped": 0, "failing_tests": []}
    assert role.unittest_report.classify(out, 0, report) == "test_file_broken"


def test_classification_broken_test_file_retries_then_succeeds():
    """Import/NameError at import time -> test_file_broken -> testing agent retries."""
    broken_import = GOOD_TEST.replace("from app import Handler, connect",
                                      "from app import MissingSymbol")
    llm = FakeLLM(fenced(broken_import), fenced(GOOD_TEST))
    result = role.run(TASK, CONTEXT, llm)
    assert result["status"] == "done"
    assert result["attempts"] == 2
    assert "MissingSymbol" in llm.prompts[1]
    assert result["tests_run"] == 3 and result["passed"] == 3 and result["failed"] == 0
    assert result["failing_tests"] == []
    assert result["failure_kind"] is None


def test_classification_broken_test_file_gives_up_with_kind():
    """All attempts have broken import -> status='failed' and failure_kind='test_file_broken'."""
    broken_name = GOOD_TEST.replace("class TestBookAPI(unittest.TestCase):",
                                    "UNDEFINED_AT_IMPORT()\nclass TestBookAPI(unittest.TestCase):")
    llm = FakeLLM(fenced(broken_name))
    result = role.run(TASK, CONTEXT, llm, max_attempts=2)
    assert result["status"] == "failed"
    assert result["attempts"] == 2
    assert result["failure_kind"] == "test_file_broken"


def test_classification_backend_failure_does_not_retry_and_reports_finding():
    """Deliberately broken backend endpoint -> no retry (attempts=1), status='done',
    failing test name and counts in result/TASK_RESULT.details."""
    broken_app = GOOD_APP.replace("self._json(200,", "self._json(500,")
    ctx = {"requirement": "Online kütüphane sistemi", "files": {"backend/app.py": broken_app}}
    llm = FakeLLM(fenced(GOOD_TEST), fenced(GOOD_TEST))
    result = role.run(TASK, ctx, llm, max_attempts=3)
    assert result["status"] == "done"
    assert result["attempts"] == 1  # backend hatası: yeniden denenmez
    assert len(llm.prompts) == 1
    assert result["tests_run"] == 3
    assert result["passed"] == 1
    assert result["failed"] == 2
    assert result["failure_kind"] == "backend_failure"
    assert "TestBookAPI.test_get_books_returns_200" in result["failing_tests"]
    assert "TestBookAPI.test_get_books_returns_json_list" in result["failing_tests"]
    assert result["summary"] == "1/3 test geçti"

    # TaskRunner._to_message bu alanları TASK_RESULT.details içine koyar
    from types import SimpleNamespace
    from task_runner import TaskRunner
    runner = TaskRunner(SimpleNamespace(name="agent_okan", category="testing", model_name="gemma3:4b"))
    msg = runner._to_message("t-test-1", result, "2026-11-23T10:00:00+00:00", 0.0)
    assert msg["status"] == "done"
    assert msg["details"]["tests_run"] == 3
    assert msg["details"]["passed"] == 1
    assert msg["details"]["failed"] == 2
    assert msg["details"]["failure_kind"] == "backend_failure"
    assert "TestBookAPI.test_get_books_returns_200" in msg["details"]["failing_tests"]


def test_rerun_tests_endpoint_updates_details_without_calling_llm(tmp_path):
    """POST /api/tests/rerun re-runs saved test file against current backend code
    without calling any LLM, updates step details, and reflects broken/fixed backend."""
    import sqlite3
    import threading
    import requests
    from control_center import ControlCenter
    from db_writer import save_run, save_task_result
    from dispatcher import dispatch
    from progress import requirement_progress
    from seed_agents import seed_agents
    from shared.protocol import make_task_result
    from task_dependencies import add_dependencies
    import server as panel

    db_dir = ROOT / "worker-agents" / "database-agent" / "db"
    db_path = tmp_path / "agents.db"
    with sqlite3.connect(db_path) as conn:
        conn.executescript((db_dir / "schema.sql").read_text(encoding="utf-8"))
        seed_agents(conn)
        conn.execute("UPDATE agents SET status='online', coding_score=75, reasoning_score=75, context_score=75")
        w = {"coding": 0.4, "reasoning": 0.4, "context": 0.2}
        tasks = add_dependencies([
            {"category": "database", "title": "DB", "description": "x", "priority": 1, "weights": w},
            {"category": "backend", "title": "API", "description": "x", "priority": 2, "weights": w},
            {"category": "testing", "title": "Tests", "description": "x", "priority": 3, "weights": w},
        ])
        routes = dispatch(tasks)
        req_id = save_run(conn, "Online kütüphane sistemi", tasks, routes)
        ids = {r["task"].task_type: (r["task"].task_id, r["target_agent"]) for r in routes}
        save_task_result(conn, make_task_result(ids["database"][0], ids["database"][1], "done",
                                                files={"database/schema.sql": "CREATE TABLE books (id INT);"}))
        save_task_result(conn, make_task_result(ids["backend"][0], ids["backend"][1], "done",
                                                files={"backend/app.py": GOOD_APP}))
        save_task_result(conn, make_task_result(
            ids["testing"][0], ids["testing"][1], "done",
            files={"testing/test_app.py": GOOD_TEST}, summary="3/3 test geçti",
            details={"tests_run": 3, "passed": 3, "failed": 0, "failing_tests": [], "failure_kind": None},
        ))

    def forbidden_llm(*args, **kwargs):
        raise AssertionError("LLM must not be called during test rerun")

    projects_dir = tmp_path / "projects"
    cc = ControlCenter(db_path, endpoints={}, projects_dir=projects_dir, llm_factory=forbidden_llm)
    cc._write_project(req_id)
    srv = panel.make_server("127.0.0.1", 0, db_path=db_path, control=cc)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    s = requests.Session()
    s.trust_env = False
    base = f"http://127.0.0.1:{srv.server_port}/api"
    try:
        # 1) Başlangıçta/progress'te 3/3 görünüyor
        p0 = s.get(f"{base}/progress", timeout=5).json()
        t_step = next(st for st in p0["steps"] if st["category"] == "testing")
        assert t_step["details"]["passed"] == 3 and t_step["details"]["tests_run"] == 3

        # 2) Proje klasöründeki backend/app.py'de endpoint kasıtlı bozulur (200 -> 500)
        app_file = projects_dir / str(req_id) / "backend" / "app.py"
        app_file.write_text(GOOD_APP.replace("self._json(200,", "self._json(500,"), encoding="utf-8")

        # 3) Run tests again çağrılır -> LLM çağrılmaz, 1/3 geçer, kalan test adları döner
        r = s.post(f"{base}/tests/rerun", json={"task_id": ids["testing"][0]}, timeout=30)
        assert r.status_code == 200
        body = r.json()
        assert body["summary"] == "1/3 test geçti"
        assert body["details"]["tests_run"] == 3
        assert body["details"]["passed"] == 1
        assert body["details"]["failed"] == 2
        assert body["details"]["failure_kind"] == "backend_failure"
        assert "TestBookAPI.test_get_books_returns_200" in body["details"]["failing_tests"]

        # 4) /api/progress güncellenmiş details ve summary'yi döndürür
        p1 = s.get(f"{base}/progress", timeout=5).json()
        t_step1 = next(st for st in p1["steps"] if st["category"] == "testing")
        assert t_step1["summary"] == "1/3 test geçti"
        assert t_step1["details"]["passed"] == 1
        assert "TestBookAPI.test_get_books_returns_200" in t_step1["details"]["failing_tests"]

        # 5) Hata durumları: olmayan görev -> 404, yanlış kategori -> 400
        assert s.post(f"{base}/tests/rerun", json={"task_id": "yok"}, timeout=5).status_code == 404
        assert s.post(f"{base}/tests/rerun", json={"task_id": ids["backend"][0]}, timeout=5).status_code == 400
        # Üretilen kodu çalıştırdığı için başka bir sitenin sayfasından çağrılamaz
        r = s.post(f"{base}/tests/rerun", json={"task_id": ids["testing"][0]},
                   headers={"Origin": "https://evil.example"}, timeout=5)
        assert r.status_code == 403 and "Access-Control-Allow-Origin" not in r.headers
    finally:
        cc.shutdown()
        srv.shutdown()
        srv.server_close()
        panel.RequirementHandler.control = None






def test_testlerin_hepsi_kendi_hatasiyla_kalirsa_test_dosyasi_bozuktur():
    """Tam deneme (kütüphane): 5 testin 5'i 'NameError: name SCHEMA is not defined' ile kaldı
    ve 'backend testleri geçemedi' sayıldı; sorun testteydi, test yeniden yazılmalıydı."""
    import unittest_report as u
    app = "TABLES = ['books']\ndef list_books():\n    return []\n"
    broken = ("import unittest, app\nclass T(unittest.TestCase):\n"
              "    def test_a(self): self.assertIn('books', SCHEMA)\n"
              "    def test_b(self): self.assertTrue(SCHEMA)\n")
    r = u.run_unittest(broken, app)
    assert r["failure_kind"] == u.TEST_FILE_BROKEN and "NameError" in r["error"]
    backend_bug = ("import unittest, app\nclass T(unittest.TestCase):\n"
                   "    def test_a(self): self.assertEqual(app.list_books(), [1])\n"
                   "    def test_b(self): self.assertTrue(app.TABLES)\n")
    assert u.run_unittest(backend_bug, app)["failure_kind"] == u.BACKEND_FAILURE
    mixed = broken.replace("self.assertTrue(SCHEMA)", "self.assertEqual(app.list_books(), [1])")
    assert u.run_unittest(mixed, app)["failure_kind"] == u.BACKEND_FAILURE   # biri gerçek bulgu


# Tam deneme (27 Kasım, qwen2.5-coder:7b): 3 denemenin 3'ünde de bu kalıp; testler hiç bitmedi
HANGING_TESTS = """import unittest
import threading
import time
import urllib.request
from http.server import HTTPServer
from app import Handler, ENDPOINTS, SCHEMA, db

class TestLibraryAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server_thread = threading.Thread(target=lambda: HTTPServer(("0.0.0.0", 9000), Handler).serve_forever())
        cls.server_thread.start()
        time.sleep(1)  # Wait for the server to start

    @classmethod
    def tearDownClass(cls):
        conn = db()
        conn.execute("DELETE FROM Books")
        conn.commit()
        conn.close()
        cls.server_thread.join()

    def test_list_books(self):
        response = urllib.request.urlopen("http://0.0.0.0:9000/api/books")
        self.assertEqual(response.status, 200)

if __name__ == "__main__":
    unittest.main()
"""


def test_kapanmayan_sunucu_calistirmadan_yakalanir():
    problem = role.server_lifecycle_problem(HANGING_TESTS)
    assert problem and "shutdown()" in problem and "daemon=True" in problem
    joined = HANGING_TESTS.replace("cls.server_thread.join()", "cls.server.shutdown()\n        cls.server_thread.join()")
    assert "join()" in role.server_lifecycle_problem(joined)
    assert role.server_lifecycle_problem(role.TEST_SKELETON) is None
    v = role.validate(HANGING_TESTS, {"files": {"backend/app.py": "x = 1"}})
    assert not v.ok and "shutdown" in v.reason                 # 30 sn beklemeden


def test_iskelet_prompta_girer_ve_kendisi_calisir():
    import unittest_report as u
    prompt = role.build_prompt({"title": "Testler"}, {})
    assert "setUpClass" in prompt and "port 0" in prompt and "NEVER call join()" in prompt
    app = ("import json\nfrom http.server import BaseHTTPRequestHandler\n"
           "class Handler(BaseHTTPRequestHandler):\n"
           "    def log_message(self, *a): pass\n"
           "    def do_GET(self):\n"
           "        body = json.dumps([]).encode()\n"
           "        self.send_response(200); self.end_headers(); self.wfile.write(body)\n")
    report = u.run_unittest(role.TEST_SKELETON, app, timeout=20)
    assert report["failure_kind"] is None and report["passed"] == 1


NOTES_APP = '''import json
import sqlite3
from http.server import BaseHTTPRequestHandler, HTTPServer

DB = "app.db"
SCHEMA = """
CREATE TABLE notes (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL);
"""
ENDPOINTS = [{"method": "POST", "path": "/api/notes", "description": "Create a note"}]


def db():
    return sqlite3.connect(DB)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        try:
            conn = db()
            cur = conn.execute("INSERT INTO notes (title) VALUES (?)", (data["title"],))
            conn.commit()
            status, body = 201, {"id": cur.lastrowid}
        except sqlite3.Error as exc:
            status, body = 500, {"error": str(exc)}
        out = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(out)


if __name__ == "__main__":
    db().executescript(SCHEMA)
    HTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
'''

NOTES_TEST_NO_TABLES = '''import json
import threading
import unittest
import urllib.request
from http.server import HTTPServer

from app import Handler


class TestAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_create_note(self):
        req = urllib.request.Request(self.base + "/api/notes", data=json.dumps({"title": "a"}).encode(),
                                     method="POST", headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 201)
            self.assertIn("id", json.loads(resp.read()))


if __name__ == "__main__":
    unittest.main()
'''


def test_tablolar_test_oncesi_kurulur():
    """Tam deneme (27 Kasım, not uygulaması): backend tabloları yalnızca __main__'de kuruyor,
    testler app'i import ettiği için her istek 'no such table' ile 500 döndü; doğru backend
    0/3 test geçti. Artık testler tablolar kurulmuş halde çalışır."""
    report = role.run_saved_tests(NOTES_TEST_NO_TABLES, NOTES_APP)
    assert report["passed"] == 1 and report["failed"] == 0 and report["failure_kind"] is None, report


def test_iskelet_tablolari_kendisi_de_kurar():
    """Proje indirilip testler elle çalıştırılınca da (python -m unittest) tablolar olsun;
    şema 'IF NOT EXISTS' içermese de ikinci kurulum testi bozmasın."""
    skeleton = role.TEST_SKELETON.replace('status, body = self.request("GET", "/api/books")',
                                          'status, body = self.request("POST", "/api/notes", {"title": "a"})'
                                          ).replace("self.assertEqual(status, 200)", "self.assertEqual(status, 201)"
                                          ).replace("self.assertIsInstance(body, list)", "self.assertIn('id', body)")
    assert '"POST", "/api/notes"' in skeleton
    assert "conn.executescript" in skeleton
    report = role.run_saved_tests(skeleton, NOTES_APP)
    assert report["failure_kind"] is None and report["passed"] == 1, report


def test_test_icinden_test_cagrisi_reddedilir():
    """Tam deneme (27 Kasım, 2. kısa koşu): test_get_note `_, note = self.test_create_note()`
    yaptı; 3 testin 2'si 'cannot unpack non-iterable NoneType' ile kaldı."""
    code = NOTES_TEST_NO_TABLES.replace(
        "    def test_create_note(self):",
        "    def test_get_note(self):\n        _, note = self.test_create_note()\n\n    def test_create_note(self):")
    check = role.validate(code, {"files": {"backend/app.py": NOTES_APP}})
    assert not check.ok and "self.test_create_note()" in check.reason and "yardımcı metot" in check.reason
    assert "Never call one test method from another" in role.build_prompt({"title": "t"}, {})
    # test_ ile başlamayan yardımcı serbest
    assert role.test_call_problem("def create(self): ...\n    self.create()\n    self.testing_mode()") is None


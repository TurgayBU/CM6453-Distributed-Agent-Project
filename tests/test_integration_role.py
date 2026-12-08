"""S4-02: Integration Agent rolü testleri. Gerçek Ollama gerekmez; FakeLLM kullanılır."""
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "integration_role", ROOT / "worker-agents" / "integration-agent" / "role.py")
role = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(role)

APP = (ROOT / "worker-agents" / "frontend-agent" / "examples" / "library_app.py").read_text(encoding="utf-8")
SCHEMA = (ROOT / "worker-agents" / "backend-agent" / "examples" / "library_schema.sql").read_text(encoding="utf-8")

HTML = """<!DOCTYPE html><html><head><title>Kütüphane</title></head><body>
<script>
  const API_BASE = "http://localhost:9000";
  async function api(method, path, body) {
    const res = await fetch(API_BASE + path, {method, headers: {"Content-Type": "application/json"},
      body: body ? JSON.stringify(body) : undefined});
    return res.json();
  }
  // api("GET", "/api/yorumdaki_cagri_sayilmaz")
  api("GET", "/api/books").then(render);
  api("POST", "/api/books", {title: "x", author: "y"});
  api("GET", "/api/members");
  api('PUT', "/api/loans/" + loan.id + "/return");
</script></body></html>
"""

TESTS = '''
import json, threading, unittest, urllib.request
from http.server import HTTPServer
from app import Handler, db, SCHEMA


class LibraryTest(unittest.TestCase):
    def setUp(self):
        db().executescript(SCHEMA)
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_list_books(self):
        with urllib.request.urlopen(self.base + "/api/books") as r:
            self.assertEqual(r.status, 200)
            self.assertIsInstance(json.loads(r.read()), list)

    def test_list_members(self):
        with urllib.request.urlopen(self.base + "/api/members") as r:
            self.assertEqual(r.status, 200)


if __name__ == "__main__":
    unittest.main()
'''


def context(**overrides):
    files = {"database/schema.sql": SCHEMA, "backend/app.py": APP,
             "frontend/index.html": HTML, "testing/test_app.py": TESTS}
    files.update(overrides)
    return {"requirement": "Online kütüphane sistemi",
            "files": {k: v for k, v in files.items() if v is not None}}


class FakeLLM:
    def __init__(self, *answers, model="gemma3:4b"):
        self.answers = list(answers)
        self.prompts = []
        self.model = model

    def generate(self, prompt, json_mode=True):
        self.prompts.append(prompt)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


# ---------------------------------------------------------------- frontend çağrıları
def test_frontend_calls_reads_helper_fetch_and_template_calls():
    html = """<script>
      const API_BASE = "http://localhost:9000";
      api("POST", "/api/books", data);
      fetch(API_BASE + "/api/members");
      fetch(`${API_BASE}/api/loans/${id}/return`, {method: "PUT", body: JSON.stringify({a: 1})});
      fetch(API_BASE + "/api/books/" + id, {headers: {}});
      fetch(API_BASE + "/api/search?q=" + q);
      fetch(API_BASE + "/api/opts", options);
      /* api("DELETE", "/api/blok_yorum") */
    </script>"""
    calls = role.frontend_calls(html)
    assert calls == [
        {"method": "POST", "path": "/api/books"},
        {"method": "GET", "path": "/api/members"},
        {"method": "PUT", "path": "/api/loans/*/return"},
        {"method": "GET", "path": "/api/books/*"},
        {"method": "GET", "path": "/api/search"},
        {"method": "?", "path": "/api/opts"},   # seçenekler değişkende: metot bilinmiyor
    ]


def test_api_base_definition_is_not_a_call():
    html = '<script>const API_BASE = "http://localhost:9000/api"; api("GET", "/api/books");</script>'
    assert role.frontend_calls(html) == [{"method": "GET", "path": "/api/books"}]


@pytest.mark.parametrize("frontend, backend, ok", [
    ("/api/books/*", "/api/books/<id>", True),
    ("/api/books/*", "/api/books/{book_id}", True),
    ("/api/loans/*/return", "/api/loans/:id/return", True),
    ("/api/books", "/api/books/<id>", False),
    ("/api/authors", "/api/books", False),
])
def test_paths_match(frontend, backend, ok):
    assert role.paths_match(frontend, backend) is ok


# ---------------------------------------------------------------- statik kontroller
def test_good_project_passes_static_checks():
    checks = role.static_checks(context())
    assert [c.status for c in checks] == ["pass", "pass", "pass"]
    assert role.mismatches(checks) == []


def test_missing_endpoint_reported_concretely():
    html = HTML.replace('api("GET", "/api/members");', 'fetch(API_BASE + "/api/authors");')
    check = role.check_endpoints(context(**{"frontend/index.html": html}))
    assert check.status == "fail"
    assert check.problems == ["frontend GET /api/authors çağırıyor, backend'de böyle bir endpoint yok"]


def test_wrong_method_reported():
    html = HTML.replace('api("GET", "/api/members");', 'api("DELETE", "/api/members");')
    check = role.check_endpoints(context(**{"frontend/index.html": html}))
    assert check.problems == ["frontend DELETE /api/members çağırıyor, backend /api/members "
                              "yolunda yalnızca GET, POST kabul ediyor"]


def test_unused_backend_endpoints_are_info_not_failure():
    check = role.check_endpoints(context())
    assert check.status == "pass"
    assert any("GET /api/loans" in n for n in check.notes)


def test_frontend_without_api_calls_fails():
    check = role.check_endpoints(context(**{"frontend/index.html": "<html><body>Merhaba</body></html>"}))
    assert check.status == "fail" and "hiç istek atmıyor" in check.problems[0]


def test_backend_table_missing_from_schema():
    app = APP.replace("UPDATE books SET available = 0", "UPDATE authors SET available = 0")
    check = role.check_tables(context(**{"backend/app.py": app}))
    assert check.status == "fail"
    assert check.problems[0].startswith("backend 'authors' tablosunu kullanıyor, schema.sql'de böyle bir tablo yok")


def test_table_check_ignores_docstrings_and_imports():
    app = '"""Select a book from the list."""\nfrom json import dumps\nQ = "SELECT * FROM books"\n'
    assert role.backend_tables(app) == ["books"]


def test_api_base_port_mismatch():
    html = HTML.replace("http://localhost:9000", "http://localhost:8080")
    check = role.check_port(context(**{"frontend/index.html": html}))
    assert check.problems == ["frontend API_BASE = http://localhost:8080 (port 8080), backend 9000 "
                              "portunda dinliyor"]


def test_backend_on_other_port_breaks_run_py():
    app = APP.replace('HTTPServer(("0.0.0.0", 9000)', 'HTTPServer(("0.0.0.0", 8080)')
    html = HTML.replace("http://localhost:9000", "http://localhost:8080")
    check = role.check_port(context(**{"backend/app.py": app, "frontend/index.html": html}))
    assert check.problems == ["backend 8080 portunda dinliyor; run.py backend'i 9000 portunda bekliyor"]


@pytest.mark.parametrize("code, port", [
    ('HTTPServer(("0.0.0.0", 9000), H).serve_forever()', 9000),
    ('PORT = 8123\nHTTPServer(("", PORT), H)', 8123),
    ('import os\nHTTPServer(("", int(os.environ.get("PORT", 9001))), H)', 9001),
    ('ADDR = ("0.0.0.0", 9002)\nThreadingHTTPServer(ADDR, H)', 9002),
    ("print('sunucu yok')", None),
])
def test_backend_port(code, port):
    assert role.backend_port(code) == port


def test_missing_files_are_skipped():
    checks = role.static_checks(context(**{"frontend/index.html": None}))
    assert [c.status for c in checks] == ["skip", "pass", "skip"]


# ---------------------------------------------------------------- çalışma zamanı
def test_runtime_checks_pass_for_good_project():
    get, tests = role.runtime_checks(context())
    assert get.status == "pass", get.problems
    assert tests.status == "pass", tests.problems
    assert tests.detail == "2 testten 2 tanesi geçti"


def test_failing_generated_test_is_reported_with_reason():
    bad = TESTS.replace("self.assertIsInstance(json.loads(r.read()), list)",
                        "self.assertEqual(r.status, 201)")
    check = role.check_tests(context(**{"testing/test_app.py": bad}))
    assert check.status == "fail"
    assert check.problems == ["test test_list_books geçmedi: AssertionError: 200 != 201"]
    assert check.detail == "2 testten 1 tanesi geçti"


def test_test_file_that_cannot_import_is_reported():
    bad = TESTS.replace("from app import Handler, db, SCHEMA", "from app import Handler, connect")
    check = role.check_tests(context(**{"testing/test_app.py": bad}))
    assert check.status == "fail"
    assert check.problems[0].startswith("test dosyası çalıştırılamadı")
    assert "connect" in check.problems[0]


def test_backend_that_crashes_on_start_is_reported():
    app = APP.replace('    db().executescript(SCHEMA)\n', '    raise RuntimeError("boom")\n')
    check = role.check_get_endpoints(context(**{"backend/app.py": app}))
    assert check.status == "fail"
    assert "backend başlatılamadı" in check.problems[0] and "boom" in check.problems[0]


def test_get_endpoint_returning_500_is_reported():
    app = APP.replace("rows = db().execute(", "rows = db().execute('SELECT * FROM yok') or db().execute(")
    check = role.check_get_endpoints(context(**{"backend/app.py": app}))
    assert check.status == "fail"
    assert all("GET /api/" in p for p in check.problems)


# ---------------------------------------------------------------- run + rapor
def test_run_good_project_is_done_without_calling_the_model():
    llm = FakeLLM()  # cevap yok: çağrılırsa IndexError
    result = role.run({"title": "Entegrasyon"}, context(), llm)
    assert result["status"] == "done", result["error"]
    assert result["summary"] == "5/5 kontrol geçti"
    report = result["files"]["integration/report.md"]
    assert "✅ Tüm kontroller geçti" in report and "Uyumsuzluk bulunmadı." in report
    assert llm.prompts == []


def test_run_reports_mismatch_and_model_suggestions():
    html = HTML.replace('api("GET", "/api/members");', 'fetch(API_BASE + "/api/authors");')
    llm = FakeLLM("Tamam.",  # madde listesi yok -> reddedilir
                  "- backend/app.py: ENDPOINTS'e GET /api/authors ekle ya da arayüzden kaldır")
    result = role.run({"title": "Entegrasyon"}, context(**{"frontend/index.html": html}), llm)
    assert result["status"] == "failed"
    assert result["error"] == "frontend GET /api/authors çağırıyor, backend'de böyle bir endpoint yok"
    assert result["summary"] == "4/5 kontrol geçti, 1 uyumsuzluk"
    assert result["attempts"] == 2
    report = result["files"]["integration/report.md"]
    assert "- frontend GET /api/authors çağırıyor, backend'de böyle bir endpoint yok" in report
    assert "## Önerilen düzeltmeler (gemma3:4b)" in report
    assert "madde listesi yok" in llm.prompts[1]  # ret sebebi modele söylendi


def test_run_still_writes_report_when_model_is_down():
    html = HTML.replace('api("GET", "/api/members");', 'fetch(API_BASE + "/api/authors");')
    llm = FakeLLM(ConnectionError("Ollama kapalı"))
    result = role.run({}, context(**{"frontend/index.html": html}), llm)
    assert result["status"] == "failed"
    assert "Model notları eklenemedi: model çağrılamadı (Ollama kapalı)" in result["files"]["integration/report.md"]


def test_validate_rejects_notes_that_ignore_the_problems():
    ctx = context(**{"frontend/index.html": HTML.replace('"/api/members"', '"/api/authors"')})
    ctx["integration_checks"] = role.static_checks(ctx)
    assert not role.validate("- kodu güzelleştir", ctx).ok
    assert role.validate("- /api/authors endpoint'ini backend'e ekle", ctx).ok


def test_run_without_any_files_fails_clearly():
    result = role.run({}, {"files": {}}, None)
    assert result["status"] == "failed"
    assert "kontrol edilecek dosya yok" in result["error"]
    assert "integration/report.md" in result["files"]


def test_error_lists_first_three_mismatches():
    html = HTML.replace("</script>", 'api("GET", "/api/a"); api("GET", "/api/b"); api("GET", "/api/c");</script>')
    result = role.run({}, context(**{"frontend/index.html": html}), None, runtime=False)
    assert result["error"].count("çağırıyor") == 3
    assert "+1 uyumsuzluk daha" not in result["error"]
    html = html.replace("</script>", 'api("GET", "/api/d");</script>')
    result = role.run({}, context(**{"frontend/index.html": html}), None, runtime=False)
    assert "(+1 uyumsuzluk daha, bkz. integration/report.md)" in result["error"]


def test_parse_unittest_output_with_docstring_test():
    output = """test_a (test_app.T.test_a)
Docstring. ... FAIL

======================================================================
FAIL: test_a (test_app.T.test_a)
Docstring.
----------------------------------------------------------------------
Traceback (most recent call last):
  File "x", line 1, in test_a
AssertionError: 404 != 200

----------------------------------------------------------------------
Ran 3 tests in 0.010s

FAILED (failures=1)
"""
    parsed = role.parse_unittest_output(output)
    assert parsed["total"] == 3
    assert parsed["failures"] == [{"name": "test_a", "kind": "FAIL", "reason": "AssertionError: 404 != 200"}]


def test_command_line_writes_report(tmp_path, capsys):
    for rel, content in context()["files"].items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(content, encoding="utf-8")
    assert role.main(["--project", str(tmp_path)]) == 0
    assert "Tüm kontroller geçti" in (tmp_path / "integration" / "report.md").read_text(encoding="utf-8")


def test_role_interface_matches_other_roles():
    sys.path.insert(0, str(ROOT / "worker-agents" / "common"))
    from task_runner import load_role
    loaded = load_role("integration")
    assert loaded.CATEGORY == "integration" and loaded.OUTPUT_FILE == "integration/report.md"
    assert all(callable(getattr(loaded, n)) for n in ("build_prompt", "validate", "run"))


def test_s407_missing_column_detected():
    app = APP + '\nQ = "SELECT nonexistent_column FROM books"\n'
    check = role.check_tables(context(**{"backend/app.py": app}))
    assert check.status == "fail"
    assert any("nonexistent_column" in p for p in check.problems)


def test_s407_test_contract_detection():
    bad = TESTS.replace('"/api/books"', '"/api/not_real"') + '\nfrom app import nonexistent_function\n'
    problems = role.test_contract_problems(APP, bad)
    assert any('missing endpoint: /api/not_real' in p for p in problems)
    assert any('missing app symbol: nonexistent_function' in p for p in problems)


def test_s407_test_contract_valid_parameter_path():
    assert role.test_contract_problems(APP, TESTS) == []


def test_endpoint_aciklamasi_sql_sanilmaz():
    """Tam deneme (27 Kasım): 'Update a book by ID' açıklaması UPDATE ile başladığı için SQL
    sanıldı, 'a' tablo sayıldı; integration yanlış alarm verdi, backend boşuna geri gönderildi."""
    code = '''
ENDPOINTS = [{"method": "PUT", "path": "/api/books/<id>", "description": "Update a book by ID"},
             {"method": "DELETE", "path": "/api/books/<id>", "description": "Delete from the list"},
             {"method": "GET", "path": "/api/books", "description": "Select books from catalog"}]
def f(c):
    c.execute("UPDATE books SET title = ? WHERE id = ?", (1, 2))
    c.execute("select * from members m join loans l on l.member_id = m.id")
    c.execute("INSERT OR IGNORE INTO payments (x) VALUES (?)", (1,))
    c.execute("DELETE FROM borrow_transactions WHERE id=?", (1,))
    c.execute("WITH t AS (SELECT 1) SELECT * FROM t")
'''
    assert role.backend_tables(code) == ["books", "members", "loans", "payments", "borrow_transactions"]



def test_testler_tablolar_kurulmus_calisir():
    """Tam deneme (not uygulaması): backend tabloları yalnızca __main__'de kuruyor, testler
    kurmuyordu; her istek 'no such table' ile 500 döndü ve doğru backend 0/3 geçti."""
    import re as _re
    no_setup = _re.sub(r"\n[ \t]*[^\n]*executescript\(SCHEMA\)[^\n]*", "", TESTS)
    check = role.check_tests(context(**{"testing/test_app.py": no_setup}))
    assert check.status == "pass", (check.detail, check.problems)

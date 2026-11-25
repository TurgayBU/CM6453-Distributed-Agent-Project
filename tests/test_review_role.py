"""S4-04: Code Review Agent rolü (worker-agents/review-agent/role.py).

Kurallar sahte kodlarla denenir; model gerekmez (sahte LLM)."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "worker-agents" / "common"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

_spec = importlib.util.spec_from_file_location("review_role", ROOT / "worker-agents" / "review-agent" / "role.py")
role = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(role)

from test_integration_role import APP, HTML, SCHEMA, TESTS  # noqa: E402


def rules(path, code, severity=None):
    return [(f.rule, f.line) for f in role.static_review({path: code})
            if severity is None or f.severity == severity]


# ---------------------------------------------------------------- düzeltilmiş örnek proje
_WRAP = '''    def {h}(self):
        try:
            return self._{n}()
        except Exception as exc:  # noqa: BLE001
            return self.send_json(500, {{"error": str(exc)}})

    def _{n}(self):'''
APP_FIXED = APP
for _h, _n in (("do_POST", "post"), ("do_PUT", "put")):
    APP_FIXED = APP_FIXED.replace(f"    def {_h}(self):", _WRAP.format(h=_h, n=_n))
HTML_FIXED = HTML.replace("return res.json();",
                          "if (!res.ok) throw new Error(res.status);\n    return res.json();") \
    .replace('api("GET", "/api/books").then(render);',
             'api("GET", "/api/books").then(render).catch(err => console.error(err));')


def test_fixed_sample_project_has_no_serious_problems():
    files = {"database/schema.sql": SCHEMA, "backend/app.py": APP_FIXED,
             "frontend/index.html": HTML_FIXED, "testing/test_app.py": TESTS}
    assert role.blocking(role.static_review(files)) == []


def test_sample_backend_without_error_handling_is_serious():
    found = rules("backend/app.py", APP, role.SERIOUS)
    assert ("missing-error-handling", APP.splitlines().index("    def do_POST(self):") + 1) in found
    assert {r for r, _ in found} == {"missing-error-handling"}


# ---------------------------------------------------------------- Python: SQL injection
def _handler(body):
    return ("import json, sqlite3\nclass H:\n    def do_GET(self):\n        try:\n"
            + "".join(f"            {line}\n" for line in body.splitlines())
            + "        except Exception:\n            self.send(500)\n")


@pytest.mark.parametrize("line", [
    "conn.execute(f\"SELECT * FROM books WHERE id = {book_id}\")",
    "conn.execute(\"SELECT * FROM books WHERE title = '\" + title + \"'\")",
    "conn.execute(\"SELECT * FROM books WHERE id = %s\" % book_id)",
    "conn.execute(\"DELETE FROM books WHERE id = {}\".format(book_id))",
    "conn.execute(f\"SELECT * FROM books WHERE title LIKE '%{q}%'\")",
])
def test_values_concatenated_into_sql_are_injection(line):
    assert rules("backend/app.py", _handler(line), role.SERIOUS) == [("sql-injection", 5)]


def test_sql_built_in_a_variable_is_followed():
    code = _handler('sql = "SELECT * FROM books WHERE id = " + str(book_id)\nconn.execute(sql)')
    assert rules("backend/app.py", code, role.SERIOUS) == [("sql-injection", 6)]


def test_parameters_and_placeholder_lists_are_safe():
    code = _handler('conn.execute("SELECT * FROM books WHERE id = ?", (book_id,))\n'
                    'marks = ", ".join("?" for _ in cols)\n'
                    'conn.execute(f"INSERT INTO books VALUES ({marks})", values)')
    assert rules("backend/app.py", code) == []


def test_dynamic_table_name_is_only_a_warning():
    found = role.static_review({"backend/app.py": _handler('conn.execute(f"SELECT * FROM {table}")')})
    assert [(f.rule, f.severity) for f in found] == [("dynamic-sql", role.WARNING)]


# ---------------------------------------------------------------- Python: diğer kurallar
def test_eval_shell_and_secrets_are_serious():
    code = ('import os, subprocess\nAPI_KEY = "sk-123456"\nDB_PATH = "app.db"\n'
            'def f(x):\n    eval(x)\n    os.system("ls " + x)\n    subprocess.run(x, shell=True)\n')
    assert rules("backend/app.py", code, role.SERIOUS) == [
        ("hardcoded-secret", 2), ("eval", 5), ("shell", 6), ("shell", 7)]
    # test dosyasındaki örnek parola sorun değil
    assert rules("testing/test_app.py", 'PASSWORD = "test1234"\n') == []


def test_handler_with_try_in_helper_is_protected():
    code = ('import json\nclass H:\n    def do_POST(self):\n        self.handle()\n'
            '    def handle(self):\n        try:\n            data = json.loads(self.body())\n'
            '            self.db.execute("INSERT INTO t VALUES (?)", (data,))\n'
            '        except ValueError:\n            self.send(400)\n')
    assert rules("backend/app.py", code, role.SERIOUS) == []


def test_json_read_outside_try_is_serious_even_if_handler_has_try():
    code = ('import json\nclass H:\n    def read_json(self):\n        return json.loads(self.rfile.read(1))\n'
            '    def do_POST(self):\n        data = self.read_json()\n        try:\n'
            '            self.db.execute("INSERT INTO t VALUES (?)", (data,))\n'
            '        except Exception:\n            self.send(500)\n')
    assert rules("backend/app.py", code, role.SERIOUS) == [("unchecked-json", 4)]


def test_json_read_in_helper_called_inside_try_is_fine():
    code = ('import json\nclass H:\n    def read_json(self):\n        return json.loads(self.rfile.read(1))\n'
            '    def do_POST(self):\n        try:\n            data = self.read_json()\n'
            '            self.db.execute("INSERT INTO t VALUES (?)", (data,))\n'
            '        except ValueError:\n            self.send(400)\n')
    assert rules("backend/app.py", code, role.SERIOUS) == []


def test_swallowed_and_bare_except_are_warnings():
    code = ('def f():\n    try:\n        g()\n    except:\n        pass\n'
            '    try:\n        g()\n    except ValueError:\n        pass\n'
            'try:\n    main()\nexcept KeyboardInterrupt:\n    pass\n')
    found = role.static_review({"backend/app.py": code})
    assert [(f.rule, f.line, f.severity) for f in found] == [
        ("bare-except", 4, role.WARNING), ("swallowed-error", 8, role.WARNING)]


def test_syntax_error_is_reported():
    assert rules("backend/app.py", "def f(:\n") == [("syntax", 1)]


# ---------------------------------------------------------------- HTML / JavaScript
PAGE = """<!DOCTYPE html><html><body><table id="t"></table><p id="e"></p>
<script>
const API_BASE = "http://localhost:9000";
async function load() {
  try {
    const res = await fetch(API_BASE + "/api/books");
    if (!res.ok) throw new Error(res.status);
    const rows = await res.json();
    %s
  } catch (err) { document.getElementById("e").textContent = err.message; }
}
</script></body></html>"""


def test_server_data_in_innerhtml_is_xss():
    code = PAGE % ('document.getElementById("t").innerHTML = rows.map(b => '
                   '`<tr><td>${b.id}</td><td>${b.title}</td></tr>`).join("");')
    found = role.static_review({"frontend/index.html": code})
    assert [(f.rule, f.line, f.severity) for f in found] == [("xss", 9, role.SERIOUS)]
    assert "b.title" in found[0].message and "b.id" not in found[0].message


def test_concatenated_html_is_xss():
    code = PAGE % 'document.getElementById("t").innerHTML += "<tr><td>" + rows[0].title + "</td></tr>";'
    assert rules("frontend/index.html", code, role.SERIOUS) == [("xss", 9)]


@pytest.mark.parametrize("line", [
    'document.getElementById("t").innerHTML = rows.map(b => `<tr><td>${escapeHtml(b.title)}</td></tr>`).join("");',
    'rows.forEach(b => { const td = document.createElement("td"); td.textContent = b.title; });',
    'document.getElementById("t").innerHTML = `<tr><td>${rows.length} kayıt</td></tr>`;',
])
def test_escaped_or_text_content_is_safe(line):
    assert rules("frontend/index.html", PAGE % line) == []


def test_fetch_without_error_handling_is_serious():
    code = HTML.replace("return res.json();", "if (!res.ok) throw new Error();\n    return res.json();")
    assert rules("frontend/index.html", code) == [("unhandled-fetch", 5)]
    assert rules("frontend/index.html", HTML) == [("unhandled-fetch", 5), ("http-status", 5)]


def test_eval_secret_and_cdn_in_page():
    code = ('<html><head><script src="https://cdn.example.com/x.js"></script></head><body><script>\n'
            'const apiKey = "abcd1234";\ntry { eval(location.hash) } catch (e) {}\n</script></body></html>')
    found = [(f.rule, f.line, f.severity) for f in role.static_review({"frontend/index.html": code})]
    assert ("eval", 3, role.SERIOUS) in found and ("hardcoded-secret", 2, role.SERIOUS) in found
    assert ("external-script", 1, role.WARNING) in found


# ---------------------------------------------------------------- SQL
def test_schema_rules():
    sql = ("-- DROP TABLE yorumda sayılmaz\nDROP TABLE IF EXISTS users;\n"
           "CREATE TABLE IF NOT EXISTS users (\n  id INTEGER PRIMARY KEY,\n  password TEXT\n);\n"
           "CREATE TABLE IF NOT EXISTS loans (\n  book_id INTEGER,\n  user_id INTEGER REFERENCES users(id)\n);\n")
    found = [(f.rule, f.line, f.severity) for f in role.static_review({"database/schema.sql": sql})]
    assert found == [("drop-table", 2, role.SERIOUS), ("plaintext-password", 3, role.WARNING),
                     ("no-primary-key", 7, role.WARNING), ("missing-foreign-key", 7, role.WARNING)]
    assert rules("database/schema.sql", SCHEMA) == []
    assert rules("database/migrations/001.sql", "DROP TABLE old;") == []  # yalnız schema.sql


# ---------------------------------------------------------------- run(): model + sonuç
class FakeLLM:
    model = "fake-coder"

    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts = []

    def generate(self, prompt, json_mode=True):
        self.prompts.append((prompt, json_mode))
        answer = self.answers.pop(0) if self.answers else '{"comments": []}'
        if isinstance(answer, Exception):
            raise answer
        return answer


def _context(files, category="backend"):
    return {"requirement": "Kütüphane", "files": files, "reviewed_category": category}


def test_run_requests_changes_with_feedback_for_the_author():
    llm = FakeLLM(json.dumps({"comments": [
        {"file": "app.py", "line": 4, "severity": "uyarı", "comment": "Kitap adı boş olabilir",
         "fix": "Boş adı reddet"}]}))
    result = role.run({"title": "İnceleme"}, _context({"backend/app.py": APP}), llm)
    assert result["status"] == "done" and result["verdict"] == role.CHANGES_REQUESTED
    assert result["serious"] == 2 and result["warnings"] == 4
    assert list(result["files"]) == ["review/backend.md"]
    report = result["files"]["review/backend.md"]
    assert "❌ Düzeltme istendi" in report and "Kitap adı boş olabilir" in report
    # geri bildirim satır numarası ve sorunlu satırla; model yorumu da ekleniyor
    assert "line 78" in result["feedback"] and "`def do_POST(self):`" in result["feedback"]
    assert "Kitap adı boş olabilir" in result["feedback"]
    model = [f for f in result["findings"] if f["source"] == "model"]
    assert model == [{"file": "backend/app.py", "line": 4, "severity": "uyarı", "rule": "model",
                      "message": "Kitap adı boş olabilir", "fix": "Boş adı reddet",
                      "source": "model", "snippet": APP.splitlines()[3].strip()}]
    prompt, json_mode = llm.prompts[0]
    assert json_mode is True and "   1 | " in prompt and "do not repeat" in prompt


def test_model_alone_cannot_send_code_back():
    llm = FakeLLM(json.dumps({"comments": [{"file": "backend/app.py", "line": 1, "severity": "ciddi",
                                            "comment": "Şüpheli", "fix": ""}]}))
    result = role.run({}, _context({"backend/app.py": APP_FIXED}), llm)
    assert result["verdict"] == role.APPROVED and result["feedback"] == ""
    assert "Onaylandı" in result["summary"] and "1 model yorumu" in result["summary"]


def test_invalid_model_answer_is_retried_then_ignored():
    llm = FakeLLM("bu JSON değil", '{"comments": [{"file": "backend/app.py", "comment": "Not"}]}')
    result = role.run({}, _context({"backend/app.py": APP_FIXED}), llm)
    assert result["attempts"] == 2 and "rejected because: cevap JSON değil" in llm.prompts[1][0]
    llm = FakeLLM("x", "y")
    result = role.run({}, _context({"backend/app.py": APP_FIXED}), llm)
    assert "Model geçerli yorum üretemedi" in result["files"]["review/backend.md"]


def test_review_works_without_ollama():
    result = role.run({}, _context({"backend/app.py": APP}), FakeLLM(RuntimeError("Ollama kapalı")))
    assert result["status"] == "done" and result["verdict"] == role.CHANGES_REQUESTED
    assert "Model yorumu alınamadı: Ollama kapalı" in result["files"]["review/backend.md"]


def test_no_code_is_approved():
    result = role.run({}, {"files": {"notes.txt": "x"}, "reviewed_category": "testing"}, FakeLLM())
    assert result["verdict"] == role.APPROVED and result["files"] == {}


def test_runs_inside_task_runner():
    """Ajan döngüsü rolü kategori adından bulur; ek alanlar TASK_RESULT.details'e gider."""
    import task_runner
    from agent_server import WorkerAgent
    loaded = task_runner.load_role("review")
    assert loaded.CATEGORY == "review"
    agent = WorkerAgent("agent_melisa_review", "review", model_name="qwen2.5-coder:7b")
    runner = task_runner.TaskRunner(agent, llm_factory=lambda model: FakeLLM())
    msg = {"task_id": "r1", "category": "review", "title": "İnceleme", "description": "x",
           "context": _context({"frontend/index.html": HTML_FIXED}, "frontend")}
    result = runner.execute(msg)
    assert result["status"] == "done" and list(result["files"]) == ["review/frontend.md"]
    assert result["details"]["verdict"] == "approved" and result["details"]["serious"] == 0

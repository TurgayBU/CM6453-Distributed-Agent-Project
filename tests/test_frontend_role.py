"""S3-01: Frontend Agent rolü testleri. Gerçek Ollama gerekmez; FakeLLM kullanılır."""
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "worker-agents" / "common"))
sys.path.insert(0, str(ROOT / "master-agent"))

_spec = importlib.util.spec_from_file_location(
    "frontend_role", ROOT / "worker-agents" / "frontend-agent" / "role.py")
role = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(role)

from agent_server import WorkerAgent  # noqa: E402
from shared import protocol  # noqa: E402
from task_runner import TaskRunner, load_role  # noqa: E402

APP = (ROOT / "worker-agents" / "frontend-agent" / "examples" / "library_app.py").read_text()
# master-agent/db_writer.py dependency_context() çıktısı biçiminde
CONTEXT = {"requirement": "Online kütüphane sistemi",
           "files": {"backend/app.py": APP},
           "outputs": {"backend": {"status": "done", "file_path": "backend/app.py",
                                   "summary": "7 endpoint", "output": None}}}
TASK = {"title": "Arayüz", "description": "Kitap ve üye ekranları"}

GOOD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>Library</title>
  <style>body { font-family: sans-serif; }</style>
</head>
<body>
  <h1>Library</h1>
  <p id="error"></p>
  <form id="book-form">
    <input name="title" placeholder="Title">
    <input name="author" placeholder="Author"><br/>
    <button type="submit">Add</button>
  </form>
  <table><tbody id="books"></tbody></table>
  <script>
    const API_BASE = "http://localhost:9000";
    async function api(method, path, body) {
      const res = await fetch(API_BASE + path, {
        method, headers: {"Content-Type": "application/json"},
        body: body ? JSON.stringify(body) : undefined });
      return res.json();
    }
    async function load() {
      try {
        const rows = await api("GET", "/api/books");
        document.getElementById("books").innerHTML =
          rows.map(b => `<tr><td>${b.title}</td><td>${b.author}</td></tr>`).join("");
      } catch (e) { document.getElementById("error").textContent = e; }
    }
    document.getElementById("book-form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const f = new FormData(ev.target);
      await api("POST", "/api/books", {title: f.get("title"), author: f.get("author")});
      load();
    });
    function giveBack(id) { return api("PUT", `/api/loans/${id}/return`); }
    load();
  </script>
</body>
</html>"""


def fenced(code, lang="html", text="Here is the interface:"):
    return f"{text}\n```{lang}\n{code}\n```\nEnjoy!"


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


# --- endpoint listesi -------------------------------------------------------

def test_endpoints_read_from_backend_app():
    eps = role.backend_endpoints(CONTEXT)
    assert [(e["method"], e["path"]) for e in eps][:2] == [("GET", "/api/books"), ("POST", "/api/books")]
    assert ("PUT", "/api/loans/<id>/return") in [(e["method"], e["path"]) for e in eps]


def test_direct_endpoints_take_priority():
    ctx = dict(CONTEXT, endpoints=["GET /api/todos", {"method": "post", "path": "/api/todos"}])
    assert [(e["method"], e["path"]) for e in role.backend_endpoints(ctx)] == [
        ("GET", "/api/todos"), ("POST", "/api/todos")]


def test_endpoints_from_backend_output_details():
    ctx = {"outputs": {"backend": {"endpoints": [{"method": "GET", "path": "/api/items"}]}}}
    assert role.backend_endpoints(ctx)[0]["path"] == "/api/items"


def test_endpoints_guessed_when_no_endpoints_list():
    app = 'def do_GET(self):\n    if self.path == "/api/notes":\n        pass\n'
    eps = role.backend_endpoints({"files": {"backend/app.py": app}})
    assert [e["path"] for e in eps] == ["/api/notes"]


def test_no_backend_means_no_endpoints():
    assert role.backend_endpoints({"requirement": "x"}) == []


@pytest.mark.parametrize("path, prefix", [
    ("/api/books", "/api/books"),
    ("/api/loans/<id>/return", "/api/loans"),
    ("/api/books/{id}", "/api/books"),
    ("/api/books/:id", "/api/books"),
    ("/api/<table>", "/api"),
])
def test_endpoint_prefix(path, prefix):
    assert role.endpoint_prefix(path) == prefix


# --- prompt -----------------------------------------------------------------

def test_prompt_contains_requirement_endpoints_and_rules():
    prompt = role.build_prompt(TASK, CONTEXT)
    assert "Online kütüphane sistemi" in prompt
    assert "Kitap ve üye ekranları" in prompt
    assert "- GET /api/books" in prompt and "- PUT /api/loans/<id>/return" in prompt
    assert 'const API_BASE = "http://localhost:9000"' in prompt
    assert "CREATE TABLE IF NOT EXISTS books" in prompt  # alan adları app.py SCHEMA'dan
    assert "React" in prompt  # yasak olarak geçer
    assert "```html" in prompt


def test_prompt_uses_custom_api_base():
    prompt = role.build_prompt(TASK, dict(CONTEXT, api_base="http://backend-pc:9000/"))
    assert 'const API_BASE = "http://backend-pc:9000"' in prompt
    assert "localhost:9000" not in prompt


def test_prompt_without_backend_still_works():
    prompt = role.build_prompt(TASK, {"requirement": "Todo"})
    assert "Todo" in prompt and "Use these endpoints" not in prompt


def test_prompt_includes_previous_error():
    prompt = role.build_prompt(TASK, CONTEXT, previous_error="<div> kapatılmamış")
    assert "rejected because: <div> kapatılmamış" in prompt


# --- HTML çıkarma -----------------------------------------------------------

def test_extract_html_from_fenced_answer():
    assert role.extract_html(fenced(GOOD_HTML)).startswith("<!DOCTYPE html>")


def test_extract_html_prefers_full_document_over_other_blocks():
    text = fenced("body { color: red; " * 50 + "}", lang="css") + fenced(GOOD_HTML)
    assert role.extract_html(text).startswith("<!DOCTYPE html>")


def test_extract_html_without_fence():
    text = "Sure! Here it is:\n" + GOOD_HTML + "\nHope it helps."
    out = role.extract_html(text)
    assert out.startswith("<!DOCTYPE html>") and out.endswith("</html>")


# --- validate ---------------------------------------------------------------

def test_good_html_passes():
    check = role.validate(GOOD_HTML, CONTEXT)
    assert check.ok, check.reason
    assert check.details["endpoints_used"] == [
        "GET /api/books", "POST /api/books", "PUT /api/loans/<id>/return"]
    assert "GET /api/members" in check.details["endpoints_unused"]
    assert check.details["page_title"] == "Library"
    assert check.details["external_resources"] == []


def test_good_html_passes_without_backend_context():
    assert role.validate(GOOD_HTML, {}).ok


def test_external_resources_reported_not_rejected():
    html = GOOD_HTML.replace("<style>", '<script src="https://cdn.example.com/x.js"></script>\n  <style>')
    check = role.validate(html, CONTEXT)
    assert check.ok and check.details["external_resources"] == ["https://cdn.example.com/x.js"]


@pytest.mark.parametrize("code, fragment", [
    ("", "boş"),
    ("   \n  ", "boş"),
    ("import json\nprint(json.dumps({}))", "Python"),
    ("Sorry, I cannot do that.", "HTML etiketi yok"),
    (GOOD_HTML.replace("</form>", ""), "<form> kapatılmamış"),
    (GOOD_HTML.replace("</script>", "", 1), "<script> kapatılmamış"),
    (GOOD_HTML.replace("<h1>Library</h1>", "<h1>Library</h1></section>"), "</section>"),
    (GOOD_HTML.replace("<table>", "<div><table>"), "<div> kapatılmamış"),
    ("<div><p>Only a fragment</p></div>", "tam bir HTML belgesi değil"),
    (GOOD_HTML.split("<script>")[0] + "</body></html>", "<script> yok"),
    (GOOD_HTML.replace("fetch(", "doSomething("), "fetch"),
    (GOOD_HTML.replace("/api/books", "/books").replace("/api/loans", "/loans"),
     "hiçbirini kullanmıyor"),
])
def test_bad_html_rejected(code, fragment):
    check = role.validate(code, CONTEXT)
    assert not check.ok
    assert fragment in check.reason, check.reason


def test_optional_close_tags_are_valid():
    html = GOOD_HTML.replace("<p id=\"error\"></p>", "<ul><li>one<li>two</ul><p>text")
    assert role.validate(html, CONTEXT).ok


def test_xhr_counts_as_backend_call():
    html = GOOD_HTML.replace("await fetch(API_BASE + path, {", "await myFetch(API_BASE + path, {")
    html = html.replace("async function load", "const x = new XMLHttpRequest();\n    async function load")
    assert role.validate(html, CONTEXT).ok


def test_params_only_endpoints_do_not_block():
    ctx = {"endpoints": [{"method": "GET", "path": "/api/<table>"}]}
    assert role.validate(GOOD_HTML.replace("/api/", "/x/"), ctx).ok


@pytest.mark.parametrize("snippet, used", [
    ('fetch(API_BASE + "/api/books")', ["GET /api/books"]),
    ("fetch(`${API_BASE}/api/books?q=${q}`)", ["GET /api/books"]),
    ('fetch(API_BASE + "/api/books/" + id)', ["DELETE /api/books/<id>"]),
    ('fetch(API_BASE + "/api/loans/" + id + "/return")', ["PUT /api/loans/<id>/return"]),
    ('fetch(API_BASE + "/api/loans/" + id)', []),
])
def test_used_endpoints_matching(snippet, used):
    eps = role._normalize(["GET /api/books", "DELETE /api/books/<id>",
                           "PUT /api/loans/<id>/return"])
    assert [f"{e['method']} {e['path']}" for e in role.used_endpoints(snippet, eps)] == used


# --- run --------------------------------------------------------------------

def test_run_success_first_try_and_json_mode_off():
    llm = FakeLLM(fenced(GOOD_HTML))
    out = role.run(TASK, CONTEXT, llm)
    assert out["status"] == "done" and out["attempts"] == 1
    assert out["files"] == {"frontend/index.html": GOOD_HTML}
    assert "GET /api/books" in out["endpoints_used"]
    assert "kullanılan endpoint'ler" in out["summary"]
    assert llm.json_modes == [False]


def test_run_retries_with_reason():
    bad = GOOD_HTML.replace("</form>", "")
    llm = FakeLLM(fenced(bad), fenced(GOOD_HTML))
    out = role.run(TASK, CONTEXT, llm)
    assert out["status"] == "done" and out["attempts"] == 2
    assert "<form> kapatılmamış" in llm.prompts[1]


def test_run_fails_after_max_attempts():
    llm = FakeLLM(fenced("<div>no</div>"))
    out = role.run(TASK, CONTEXT, llm, max_attempts=2)
    assert out["status"] == "failed" and out["attempts"] == 2
    assert "2 denemede" in out["error"] and "tam bir HTML" in out["error"]
    assert out["files"] == {"frontend/index.html": "<div>no</div>"}


def test_run_llm_error_is_failed_result():
    class Broken:
        def generate(self, prompt, json_mode=True):
            raise ConnectionError("Ollama kapalı")
    out = role.run(TASK, CONTEXT, Broken())
    assert out["status"] == "failed" and "Ollama kapalı" in out["error"]


def test_run_works_with_llm_without_json_mode_param():
    class Simple:
        def generate(self, prompt):
            return fenced(GOOD_HTML)
    assert role.run(TASK, CONTEXT, Simple())["status"] == "done"


# --- S3-05 ajan döngüsüyle -------------------------------------------------

def test_role_loaded_by_task_runner():
    loaded = load_role("frontend")
    assert loaded.CATEGORY == "frontend" and loaded.OUTPUT_FILE == "frontend/index.html"
    assert callable(loaded.run)


def test_task_runner_executes_frontend_task():
    agent = WorkerAgent("agent_melisa", "frontend", model_name="qwen2.5-coder:7b")
    llm = FakeLLM(fenced(GOOD_HTML))
    runner = TaskRunner(agent, llm_factory=lambda model: llm, mock_delay=0, retry_wait=0)
    message = protocol.make_task_assign("t-front", "frontend", "Arayüz", "Kitap ekranları",
                                        context=CONTEXT)
    result = runner.execute(message)
    protocol.validate_message(result, expected_type=protocol.TASK_RESULT)
    assert result["status"] == "done", result["error"]
    assert result["files"]["frontend/index.html"] == GOOD_HTML
    assert "GET /api/books" in result["details"]["endpoints_used"]
    assert "- GET /api/books" in llm.prompts[0]  # backend çıktısı context ile role ulaştı


# --- gerçek Ollama ---------------------------------------------------------

@pytest.mark.integration
def test_real_ollama_generates_valid_interface():
    from llm_client import OllamaClient
    from shared import config
    llm = OllamaClient(model="qwen2.5-coder:7b", base_url=config.OLLAMA_HOST, timeout=300)
    if not llm.health_check():
        pytest.skip("Ollama açık değil")
    out = role.run(TASK, CONTEXT, llm)
    assert out["status"] == "done", out["error"]


def test_tekrar_denemede_onceki_html_verilir():
    """Tam deneme: gemma3 3 denemede 3 farklı bozuk HTML üretti (her seferinde sıfırdan)."""
    broken = GOOD_HTML.replace("</script>", "", 1)
    assert broken != GOOD_HTML
    llm = FakeLLM(fenced(broken), fenced(GOOD_HTML))
    result = role.run(TASK, CONTEXT, llm)
    assert result["status"] == "done" and result["attempts"] == 2
    assert "Your previous file:" in llm.prompts[1] and "Fix ONLY this problem" in llm.prompts[1]
    assert "Your previous file:" not in llm.prompts[0]


def test_sablonun_api_yardimcisi_govdesiz_cevabi_ve_hatayi_karsilar():
    """Gerçek tarayıcı denemesi: silmeden sonra gövdesiz cevapta res.json() hata verdi."""
    assert "await res.text()" in role.TEMPLATE and "if (!res.ok) throw" in role.TEMPLATE
    assert "only through the api() helper" in role.build_prompt({"title": "x"}, {})

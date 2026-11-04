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




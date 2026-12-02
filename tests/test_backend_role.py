"""S3-02: Backend Agent rolü testleri. Gerçek Ollama gerekmez; FakeLLM kullanılır."""
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "worker-agents" / "common"))
sys.path.insert(0, str(ROOT / "master-agent"))

_spec = importlib.util.spec_from_file_location(
    "backend_role", ROOT / "worker-agents" / "backend-agent" / "role.py")
role = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(role)

import codegen  # noqa: E402

SCHEMA = (ROOT / "worker-agents" / "backend-agent" / "examples" / "library_schema.sql").read_text()
CONTEXT = {"requirement": "Online kütüphane sistemi", "files": {"database/schema.sql": SCHEMA}}
TASK = {"title": "API", "description": "Kitap ve üye işlemleri için REST API"}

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

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            data = json.loads(self.rfile.read(length))
            conn = connect()
            cur = conn.execute("INSERT INTO books (title, author) VALUES (?, ?)", (data["title"], data["author"]))
            conn.commit()
        except (ValueError, KeyError, TypeError) as exc:
            return self._json(400, {"error": str(exc)})
        except sqlite3.Error as exc:
            return self._json(500, {"error": str(exc)})
        self._json(201, {"id": cur.lastrowid})


if __name__ == "__main__":
    HTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
'''

GOOD_APP = role.ensure_cors(GOOD_APP)  # tarayıcının CORS ön kontrolü (do_OPTIONS)


def fenced(code, text="Here is the backend:"):
    return f"{text}\n```python\n{code}\n```\nGood luck!"


# Yalnızca books tablosu olan şema: GOOD_APP'in endpoint'leri şemayı tam karşılar
BOOKS_CONTEXT = {**CONTEXT, "files": {**CONTEXT.get("files", {}), role.SCHEMA_FILE: (
    "CREATE TABLE IF NOT EXISTS books (id INTEGER PRIMARY KEY, title TEXT, author TEXT, "
    "available INTEGER DEFAULT 1);")}}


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

def test_schema_tables_parsed_in_order():
    assert role.schema_tables(SCHEMA) == ["members", "books", "loans"]


def test_prompt_contains_requirement_schema_and_rules():
    prompt = role.build_prompt(TASK, CONTEXT)
    assert "Online kütüphane sistemi" in prompt
    assert "Kitap ve üye işlemleri" in prompt
    assert "CREATE TABLE IF NOT EXISTS books" in prompt
    assert "Tables: members, books, loans" in prompt
    assert "ENDPOINTS" in prompt
    assert "__main__" in prompt
    assert "Flask" in prompt  # yasak olarak geçer


def test_prompt_without_schema_still_works():
    prompt = role.build_prompt(TASK, {"requirement": "Todo"})
    assert "SQLite schema" not in prompt
    assert "Todo" in prompt


def test_prompt_includes_previous_error():
    prompt = role.build_prompt(TASK, CONTEXT, previous_error="ENDPOINTS yok")
    assert "rejected because: ENDPOINTS yok" in prompt


# --- kod çıkarma ------------------------------------------------------------

def test_extract_code_from_fenced_answer():
    assert codegen.extract_code(fenced(GOOD_APP)).startswith("import json")


def test_extract_code_picks_compiling_block():
    text = "```python\nthis is not python(\n```\n" + fenced(GOOD_APP)
    assert "ENDPOINTS" in codegen.extract_code(text)


def test_extract_code_from_json_answer():
    assert codegen.extract_code('{"code": "x = 1"}') == "x = 1"


# --- validate ---------------------------------------------------------------

def test_good_app_passes():
    check = role.validate(GOOD_APP, CONTEXT)
    assert check.ok, check.reason
    assert [e["path"] for e in check.details["endpoints"]] == ["/api/books", "/api/books"]
    assert check.details["tables_used"] == ["books"]
    assert set(check.details["tables_unused"]) == {"members", "loans"}


@pytest.mark.parametrize("code, fragment", [
    ("", "boş"),
    ("def broken(:\n    pass", "derlenmiyor"),
    (GOOD_APP.replace("import json", "import json\nfrom flask import Flask"), "flask"),
    (GOOD_APP.replace('if __name__ == "__main__":\n    HTTPServer', 'if True:\n    HTTPServer'),
     "__main__"),
    (GOOD_APP.replace("ENDPOINTS = [", "ROUTES = ["), "ENDPOINTS"),
    (GOOD_APP.replace('"method": "GET"', '"method": "FETCH"'), "metodu"),
    (GOOD_APP.replace('"path": "/api/books", "description": "List', '"path": "api/books", "description": "List'),
     "'/'"),
    (GOOD_APP.replace("books", "things"), "tabloların hiçbirini"),
    (GOOD_APP.replace("\nENDPOINTS = [", "\nundefined_name()\nENDPOINTS = ["), "import edilirken"),
])
def test_bad_code_rejected(code, fragment):
    check = role.validate(code, CONTEXT)
    assert not check.ok
    assert fragment in check.reason


REJECTED_GEMMA = (ROOT / "worker-agents" / "backend-agent" / "examples"
                  / "rejected_gemma3_app.py.txt").read_text()


def test_real_gemma_output_is_rejected():
    """gemma3:4b'nin ilk gerçek denemede ürettiği, kontrolden geçip çalışınca çöken kod."""
    check = role.validate(REJECTED_GEMMA, CONTEXT)
    assert not check.ok
    assert "SimpleHTTPRequestHandler" in check.reason


def test_real_gemma_output_without_static_check_crashes_in_smoke_test():
    # Statik kontrol olmasaydı bile sunucu başlatma denemesi executescript hatasını yakalar.
    code = REJECTED_GEMMA.replace("SimpleHTTPRequestHandler", "BaseHTTPRequestHandler")
    code = code.replace("def update_member", "class X:\n    def do_GET(self): pass\n\ndef update_member")
    code = code.replace("urllib.parse.quote_plus(input(\"New name: \"))", "'a'")
    code = code.replace("urllib.parse.quote_plus(input(\"New email: \"))", "'b'")
    error = role.smoke_test(code, role.parse_endpoints(code))
    assert error and "one statement at a time" in error


def test_input_call_rejected():
    code = GOOD_APP.replace("def connect(", "def ask():\n    return input('x')\n\n\ndef connect(")
    check = role.validate(code, CONTEXT)
    assert not check.ok and "input()" in check.reason


def test_missing_handler_rejected():
    check = role.validate(GOOD_APP.replace("def do_GET", "def handle_get"), CONTEXT)
    assert not check.ok and "do_GET" in check.reason


@pytest.mark.parametrize("change, fragment", [
    (("    def do_GET(self):", "    def do_GET(self):\n        raise RuntimeError('boom')"), "cevap gelmedi"),
    (('self._json(200, [dict', 'self._json(404, [dict'), "404"),
    (('data = json.dumps(body).encode()', 'data = b"<html>hi</html>"'), "JSON döndürmedi"),
    (('if __name__ == "__main__":\n    HTTPServer', 'if __name__ == "__main__":\n    connect("/nonexistent/x/app.db")\n    HTTPServer'),
     "çöktü"),
    (('    HTTPServer(("0.0.0.0", 9000), Handler).serve_forever()', '    pass'), "serve_forever"),
    (('{"method": "GET", "path": "/api/books"', '{"method": "GET", "path": "/api/books/<id>"'),
     "parametresiz"),
])
def test_smoke_test_failures(change, fragment):
    code = GOOD_APP.replace(*change)
    assert code != GOOD_APP
    error = role.smoke_test(code, role.parse_endpoints(code), startup_timeout=3)
    assert error and fragment in error, error


def test_smoke_test_passes_for_good_app():
    assert role.smoke_test(GOOD_APP, role.parse_endpoints(GOOD_APP)) is None


def test_server_started_at_import_is_caught():
    code = GOOD_APP.replace("\n\nif __name__", "\n\nHTTPServer(('127.0.0.1', 0), Handler).serve_forever()\n\nif __name__")
    check = role.validate(code, CONTEXT, import_timeout=2)
    assert not check.ok
    assert "bitmedi" in check.reason


def test_validate_without_schema_skips_table_check():
    assert role.validate(GOOD_APP.replace("books", "things"), {}).ok


# --- run --------------------------------------------------------------------

def test_run_success_first_try_and_json_mode_off():
    llm = FakeLLM(fenced(GOOD_APP))
    result = role.run(TASK, BOOKS_CONTEXT, llm)
    assert result["status"] == "done"
    assert result["attempts"] == 1
    assert result["files"]["backend/app.py"].startswith("import json")
    assert len(result["endpoints"]) == 2
    assert llm.json_modes == [False]


def test_run_retries_with_error_feedback():
    llm = FakeLLM(fenced("from flask import Flask\napp = Flask(__name__)"), fenced(GOOD_APP))
    result = role.run(TASK, BOOKS_CONTEXT, llm)
    assert result["status"] == "done"
    assert result["attempts"] == 2
    assert "rejected because" not in llm.prompts[0]
    assert "flask" in llm.prompts[1]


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
            return fenced(GOOD_APP)

    assert role.run(TASK, BOOKS_CONTEXT, OldLLM())["status"] == "done"


def test_generated_app_actually_serves(tmp_path):
    """Kontrolden geçen örnek uygulama gerçekten HTTP isteğine JSON döndürüyor mu."""
    import json
    import threading
    import urllib.request

    ns = {"__name__": "generated"}
    exec(compile(GOOD_APP, "app.py", "exec"), ns)
    db = tmp_path / "app.db"
    conn = ns["connect"](str(db))
    conn.execute("INSERT INTO books (title, author) VALUES ('Dune', 'Herbert')")
    conn.commit()
    ns["connect"].__defaults__ = (str(db),)
    server = ns["HTTPServer"](("127.0.0.1", 0), ns["Handler"])
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/api/books") as r:
            assert r.headers["Access-Control-Allow-Origin"] == "*"
            assert json.loads(r.read()) == [{"id": 1, "title": "Dune", "author": "Herbert"}]
    finally:
        server.shutdown()


# --- llm_client -------------------------------------------------------------

def test_llm_client_json_mode_flag(monkeypatch):
    import llm_client

    sent = []

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"response": "ok"}

    monkeypatch.setattr(llm_client.requests, "post",
                        lambda url, json, timeout: sent.append(json) or Resp())
    client = llm_client.OllamaClient("m")
    client.generate("p")
    client.generate("p", json_mode=False)
    assert sent[0]["format"] == "json"
    assert "format" not in sent[1]


def test_llm_client_think_flag(monkeypatch):
    import llm_client

    sent = []

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"response": "ok"}

    monkeypatch.setattr(llm_client.requests, "post",
                        lambda url, json, timeout: sent.append(json) or Resp())
    llm_client.OllamaClient("m").generate("p")
    llm_client.OllamaClient("m", think=False).generate("p")
    assert "think" not in sent[0]
    assert sent[1]["think"] is False


def test_smoke_test_survives_locked_temp_file(monkeypatch, tmp_path):
    """Windows'ta venv'in python.exe'si gerçek yorumlayıcıyı alt süreç olarak başlatır;
    kill() sonrası o alt süreç app.db'yi bir an daha açık tutabilir ve geçici klasör
    silinemez (WinError 32). Bu, kodun geçerli olup olmadığını etkilememeli."""
    import os
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))  # artıklar pytest klasöründe kalsın
    real_unlink = os.unlink

    def locked_unlink(path, *args, **kwargs):
        if str(path).endswith("app.db"):
            raise PermissionError(13, "Dosya başka bir işlem tarafından kullanılıyor", str(path))
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", locked_unlink)
    assert role.smoke_test(GOOD_APP, role.parse_endpoints(GOOD_APP)) is None


def test_genel_yol_yazan_modele_acik_geri_bildirim():
    """qwen2.5-coder:7b market gereksiniminde ENDPOINTS'i /api/<table> şablonuyla yazdı ve
    3 denemede de 'parametresiz GET yok' hatasını aldı. Artık sebep açıkça söyleniyor."""
    endpoints = [{"method": "GET", "path": "/api/<table>"}, {"method": "GET", "path": "/api/<table>/<id>"},
                 {"method": "POST", "path": "/api/<table>"}]
    error = role.smoke_test("print('x')", endpoints)
    assert "genel yol" in error and "/api/<table>" in error and "GET /api/products" in error
    assert "parametresiz" in role.smoke_test("print('x')", [{"method": "POST", "path": "/api/books"}])
    prompt = role.build_prompt({"title": "Market API", "description": "Ürün, sepet"}, {})
    assert "/api/<table>" in prompt and "SQL injection" in prompt


# --- S4-04 uyumu: inceleme kurallarına göre öz-kontrol ---------------------------------
GOOD_POST = GOOD_APP[GOOD_APP.index("    def do_POST"):GOOD_APP.index('\n\nif __name__')]
UNSAFE_POST = '''    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        data = json.loads(self.rfile.read(length) or b"{}")   # try yok: inceleme kuralı ihlali
        conn = connect()
        cur = conn.execute("INSERT INTO books (title, author) VALUES (?, ?)", (data.get("title"), data.get("author")))
        conn.commit()
        self._json(201, {"id": cur.lastrowid})'''
SAFE_APP = GOOD_APP
UNSAFE_APP = GOOD_APP.replace(GOOD_POST, UNSAFE_POST)


def test_iskelet_inceleme_kurallarini_gecer_ve_genel_yol_ogretmez():
    """Modele verilen iskelet /api/<table> örneği ve try'sız json.loads içeriyordu: model
    bunu kopyalıyor, inceleme geri gönderiyordu (kütüphane: 2 tur, market: 3 deneme)."""
    assert "/api/<table>" not in role.SKELETON
    assert role.self_review(role.SKELETON.replace("...  #", "pass  #")) == []


def test_inceleme_kurali_ihlali_ajanin_icinde_duzeltilir():
    assert UNSAFE_APP != GOOD_APP and role.self_review(UNSAFE_APP)
    assert role.self_review(SAFE_APP) == []
    llm = FakeLLM(fenced(UNSAFE_APP), fenced(SAFE_APP))
    result = role.run(TASK, BOOKS_CONTEXT, llm)
    assert result["status"] == "done" and result["attempts"] == 2
    assert "hata yönetimi yok" in llm.prompts[1]          # sebep modele söylendi
    assert "try:" in result["files"]["backend/app.py"]


def test_son_denemede_inceleme_sorunu_kalsa_da_kod_gonderilir():
    """Öz-kontrol yapımı düşürmez: son denemede kalan sorunu kod incelemesi değerlendirir."""
    result = role.run(TASK, BOOKS_CONTEXT, FakeLLM(fenced(UNSAFE_APP)), max_attempts=2)
    assert result["status"] == "done" and result["attempts"] == 2


def test_her_denemenin_sebebi_bildirilir():
    seen = []
    role.run(TASK, BOOKS_CONTEXT, FakeLLM(fenced(UNSAFE_APP), fenced(SAFE_APP)),
             on_attempt=lambda n, why: seen.append((n, why)))
    assert len(seen) == 1 and seen[0][0] == 1 and "hata yönetimi" in seen[0][1]


ROUTING_BUG_APP = GOOD_APP.replace('''    {"method": "POST", "path": "/api/books", "description": "Create a book"},''', '''    {"method": "POST", "path": "/api/books", "description": "Create a book"},
    {"method": "GET", "path": "/api/books/<id>", "description": "Get a book"},''')


def test_smoke_tek_kayit_yolu_liste_donerse_yakalanir():
    """Turgay'ın tek başına denemesi (qwen2.5-coder:7b): do_GET önce /api/books'u kontrol
    ediyordu; /api/books/1 hep liste döndürdü. Olmayan id için 404 beklenir."""
    error = role.smoke_test(ROUTING_BUG_APP, role.parse_endpoints(ROUTING_BUG_APP))
    assert "tek kayıt yerine liste" in error and "/api/books/<id>" in error
    fixed = ROUTING_BUG_APP.replace('''    def do_GET(self):
''', '''    def do_GET(self):
        parts = self.path.strip("/").split("/")
        if len(parts) == 3:
            row = connect().execute("SELECT id FROM books WHERE id = ?", (parts[2],)).fetchone()
            return self._json(200, {"id": row[0]}) if row else self._json(404, {"error": "yok"})
''')
    assert role.smoke_test(fixed, role.parse_endpoints(fixed)) is None


def test_smoke_eksik_alanda_coken_ve_yazilmamis_endpoint_yakalanir():
    crash = GOOD_APP.replace("except (ValueError, KeyError, TypeError) as exc:", "except ValueError as exc:")
    error = role.smoke_test(crash, role.parse_endpoints(crash))
    assert "POST /api/books" in error and ("KeyError" in error or "çöktü" in error)
    no_post = GOOD_APP.replace("def do_POST", "def _unused_post")
    assert "do_POST yazılmamış" in role.smoke_test(no_post, role.parse_endpoints(no_post))


def test_semadaki_her_tablo_icin_endpoint_istenir():
    """Tam deneme (kütüphane): şemada members, books, loans, users vardı; backend yalnızca
    books için endpoint yazdı, frontend /api/members çağırınca integration düştü."""
    issues = role.coverage_issues(role.parse_endpoints(GOOD_APP), role._schema(CONTEXT))
    assert issues and "members" in issues[0] and "loans" in issues[0] and "books" not in issues[0].split(":")[1]
    full = GOOD_APP.replace('''    {"method": "POST", "path": "/api/books", "description": "Create a book"},''', '''    {"method": "POST", "path": "/api/books", "description": "Create a book"},
    {"method": "GET", "path": "/api/members", "description": "List members"},
    {"method": "GET", "path": "/api/loans", "description": "List loans"},''')
    llm = FakeLLM(fenced(GOOD_APP), fenced(full))
    result = role.run(TASK, CONTEXT, llm)
    assert result["status"] == "done" and result["attempts"] == 2
    assert "hiç endpoint yok" in llm.prompts[1] and "members" in llm.prompts[1]
    assert "EVERY table" in llm.prompts[0]
    # son denemede de eksikse kod yine gönderilir (yapım düşmez, kararı inceleme verir)
    assert role.run(TASK, CONTEXT, FakeLLM(fenced(GOOD_APP)), max_attempts=2)["status"] == "done"


def test_kapsam_kurali_ad_bicimlerini_ve_ara_tablolari_tanir():
    schema = """CREATE TABLE UYELER (id INTEGER PRIMARY KEY);
    CREATE TABLE kitap (id INTEGER PRIMARY KEY);
    CREATE TABLE uye_kitap (uye_id INTEGER, kitap_id INTEGER);"""
    eps = [{"method": "GET", "path": "/api/uyeler"}, {"method": "GET", "path": "/api/kitaplar"}]
    assert role.coverage_issues(eps, schema) == []          # Türkçe çoğul, büyük harf, ara tablo
    assert "kitap" in role.coverage_issues(eps[:1], schema)[0]


def test_tekrar_denemede_onceki_kod_verilir_ve_hedefli_duzeltme_istenir():
    """Tam deneme (27 Kasım): model 3 denemede de dosyayı sıfırdan yazdı, her seferinde başka
    bir endpoint'i unuttu (GET /api/members 404). Artık önceki kodu görüp yalnızca sorunu düzeltir."""
    llm = FakeLLM(fenced(ROUTING_BUG_APP), fenced(GOOD_APP))
    role.run(TASK, BOOKS_CONTEXT, llm)
    assert "Your previous code:" in llm.prompts[1] and "Fix ONLY this problem" in llm.prompts[1]
    assert "def do_GET" in llm.prompts[1].split("Your previous code:")[1]
    assert "Your previous code:" not in llm.prompts[0]


def test_son_denemede_yalnizca_endpoint_davranisi_hataliysa_kod_gonderilir():
    """Sunucu çalışıyor ama bir endpoint hatalı: yapım düşmez, kod bilinen sorunuyla gider;
    inceleme, testler ve integration (S4-07) backend'e yeniden şans verir."""
    result = role.run(TASK, BOOKS_CONTEXT, FakeLLM(fenced(ROUTING_BUG_APP)), max_attempts=2)
    assert result["status"] == "done" and result["attempts"] == 2
    assert "tek kayıt yerine liste" in result["known_issues"][0] and "bilinen sorun" in result["summary"]
    # sunucu hiç çalışmıyorsa (çöküyor / başlamıyor) yine başarısız
    dead = GOOD_APP.replace('HTTPServer(("0.0.0.0", 9000), Handler).serve_forever()', 'raise SystemExit(3)')
    assert dead != GOOD_APP
    result = role.run(TASK, BOOKS_CONTEXT, FakeLLM(fenced(dead)), max_attempts=2)
    assert result["status"] == "failed"


def test_cevapsiz_kapanan_get_bilinen_sorun_diye_gonderilmez():
    """Tam deneme (27 Kasım, 4. koşu): S4-07 düzeltmesinin son denemesinde GET /api/books
    bağlantıyı cevapsız kapatıyordu (do_GET'te yakalanmayan hata). Yumuşak hata sayılıp
    gönderildi; testler 0/4 (RemoteDisconnected). Artık bu sert hata: kod gönderilmez."""
    broken = GOOD_APP.replace('rows = connect().execute("SELECT id, title, author FROM books").fetchall()',
                              'rows = connect().execute("SELECT id, title, author FROM bookz").fetchall()')
    assert broken != GOOD_APP
    result = role.run(TASK, BOOKS_CONTEXT, FakeLLM(fenced(broken)), max_attempts=2)
    assert result["status"] == "failed"
    assert "cevap gelmedi" in " ".join(result.get("attempt_errors") or [result.get("error") or ""])


def test_cors_on_kontrolu_yoksa_eklenir_ve_smoke_yakalar():
    """Turgay'ın açtığı not uygulaması: tarayıcı JSON POST'tan önce OPTIONS yolladı, backend
    501 döndü, sayfa 'Not eklenirken hata oluştu' dedi. Python testleri ön kontrol yapmıyordu."""
    raw = GOOD_APP.split("    def do_OPTIONS")[0] + "    def _x" + GOOD_APP.split("    def do_OPTIONS")[1]
    assert "do_OPTIONS" not in raw and role.compile_error(raw) is None
    error = role.smoke_test(raw, role.parse_endpoints(raw))
    assert error and "OPTIONS /api/books" in error and "501" in error
    fixed = role.ensure_cors(raw)
    assert "def do_OPTIONS" in fixed and role.smoke_test(fixed, role.parse_endpoints(fixed)) is None
    assert role.ensure_cors(fixed) == fixed
    # run, model unutsa da kodu ön kontrollü gönderir
    result = role.run(TASK, BOOKS_CONTEXT, FakeLLM(fenced(raw)))
    assert result["status"] == "done" and "def do_OPTIONS" in result["files"]["backend/app.py"]


def test_govdeli_204_tarayicida_bozulur_200_olur():
    """Not uygulaması gerçek tarayıcıda denendi: DELETE send_json(204, {}) döndü; 204'ün
    gövdesi olmaz, res.json() hata verdi, sayfa listeyi yenilemedi (not ekranda kaldı)."""
    code = GOOD_APP.replace("self._json(201, {\"id\": cur.lastrowid})", "self._json(204, {\"id\": cur.lastrowid})")
    assert "_json(204," in code
    fixed = role.browser_fixes(code)
    assert "_json(204," not in fixed and "_json(200, {\"id\": cur.lastrowid})" in fixed
    assert "self.send_response(204)" in fixed               # do_OPTIONS'ın gövdesiz 204'ü kalır
    assert role.compile_error(fixed) is None


def test_bilinmeyen_yolda_coken_do_get_yakalanir():
    """Parça parça 2. tur: do_GET parts[1]'e baktı; tarayıcı backend adresini açınca ('/')
    IndexError ile çöktü, terminal traceback'le doldu."""
    crash = GOOD_APP.replace(
        '    def do_GET(self):\n',
        '    def do_GET(self):\n        parts = self.path.strip("/").split("/")\n'
        '        if parts[1] != "books":\n            return self._json(404, {"error": "yok"})\n')
    assert crash != GOOD_APP
    error = role.smoke_test(crash, role.parse_endpoints(crash))
    assert error and "GET / " in error and "çöküyor" in error
    assert role.smoke_test(GOOD_APP, role.parse_endpoints(GOOD_APP)) is None


def test_eklenen_kayit_listede_gorunmeli():
    """Belge setiyle ilk tam deneme: backend db().execute(...); db().commit() yazdı (iki ayrı
    bağlantı). POST 201 döndü ama not listede hiç görünmedi; tarayıcıda 'ekledim, yok'."""
    lost = GOOD_APP.replace(
        '            conn = connect()\n            cur = conn.execute("INSERT INTO books (title, author) VALUES (?, ?)", (data["title"], data["author"]))\n            conn.commit()',
        '            cur = connect().execute("INSERT INTO books (title, author) VALUES (?, ?)", (data["title"], data["author"]))\n            connect().commit()')
    assert lost != GOOD_APP
    error = role.smoke_test(lost, role.parse_endpoints(lost))
    assert error and "listesinde yok" in error and "conn.commit()" in error
    assert role.smoke_test(GOOD_APP, role.parse_endpoints(GOOD_APP)) is None
    assert role._sample_body(GOOD_APP, "books") == {"title": "Deneme çğış", "author": "Deneme çğış", "available": 1}


def test_silinen_kayit_listeden_kalkmali():
    """Aynı denemede DELETE de iki bağlantı kullandı: 200 döndü, not listede kaldı."""
    app = GOOD_APP.replace('{"method": "POST", "path": "/api/books", "description": "Create a book"},',
                           '{"method": "POST", "path": "/api/books", "description": "Create a book"},\n'
                           '    {"method": "DELETE", "path": "/api/books/<id>", "description": "Delete"},')
    delete = '''
    def do_DELETE(self):
        parts = self.path.strip("/").split("/")
        if len(parts) != 3 or not parts[2].isdigit():
            return self._json(404, {"error": "yok"})
        cur = connect().execute("DELETE FROM books WHERE id = ?", (int(parts[2]),))
        connect().commit()
        self._json(200, {"deleted": int(parts[2])})
'''
    broken = app.replace("\n\nif __name__", delete + "\n\nif __name__")
    error = role.smoke_test(broken, role.parse_endpoints(broken))
    assert error and "DELETE /api/books/" in error and "hâlâ var" in error
    fixed = broken.replace('cur = connect().execute("DELETE FROM books WHERE id = ?", (int(parts[2]),))\n        connect().commit()',
                           'conn = connect()\n        conn.execute("DELETE FROM books WHERE id = ?", (int(parts[2]),))\n        conn.commit()')
    assert role.smoke_test(fixed, role.parse_endpoints(fixed)) is None


# ---------------------------------------------------------------- canlı deneme: bağlantılı kayıt
def test_roundtrip_reference_record_does_not_collide_with_unique_fields():
    """İnceleme demosu (20261202): kod incelemesinin istediği hata yönetimini ekleyen backend,
    UNIQUE e-posta ihlalinde düzgünce 400 döndürüyordu. Canlı deneme ödünç kaydı için önce
    deneme@example.com ile bir üye ekleyip sonra üye eklemeyi AYNI e-postayla deniyordu: doğru
    kod "geçerli veriyi reddediyor" diye 3 kez geri çevrildi, hata yönetimi olmayan eski kod ise
    (çakışmada çöküp cevap vermediği için) geçiyordu. Bağlantı için eklenen kayıt farklı değerler
    kullanır."""
    code = (ROOT / "worker-agents" / "frontend-agent" / "examples" / "library_app.py").read_text(
        encoding="utf-8")
    code = code.replace("    def do_POST(self):\n", '''    def do_POST(self):
        try:
            return self._post()
        except sqlite3.IntegrityError as exc:
            return self.send_json(400, {"error": str(exc)})

    def _post(self):
''', 1)
    assert "IntegrityError" in code
    assert role.smoke_test(code, role.parse_endpoints(code)) is None
    first = role._sample_body(code, "members")
    assert role._sample_body(code, "members", variant=1) != first
    assert role._sample_body(code, "members", variant=1)["email"] == "deneme1@example.com"

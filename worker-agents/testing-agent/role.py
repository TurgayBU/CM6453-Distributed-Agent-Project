"""
Testing Agent rolü (S3-04): testing görevini LLM ile gerçek test koduna dönüştürür.

Girdi : testing görevi + test edilecek kod (ör. Backend Agent'ın ürettiği app.py
        ve ENDPOINTS listesi)
Çıktı : testing/test_app.py, yalnızca Python standart kütüphanesiyle (unittest)
        çalışan bir test dosyası

Her ajan rolü aynı arayüzü sunar; S3-05'teki ajan döngüsü bunları çağırır:

    CATEGORY, OUTPUT_FILE
    build_prompt(task, context, previous_error=None) -> str
    validate(code, context) -> Validation
    run(task, context, llm, max_attempts=3) -> dict   (TASK_RESULT'a dönüşür)

context biçimi:
    {"requirement": "Online kütüphane sistemi ...",
     "files": {"backend/app.py": "import json ..."}}

Tek başına denemek için (Ollama açık olmalı):
    python3 worker-agents/testing-agent/role.py --model gemma3:4b
"""
import argparse
import ast
import inspect
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "worker-agents" / "common"))
sys.path.insert(0, str(HERE))
import plan_parts  # noqa: E402

from codegen import (  # noqa: E402
    compile_error, extract_code, has_main_guard, non_stdlib_imports,
)
import unittest_report  # noqa: E402  (S4-03: unittest çıktısı -> sayılar + başarısızlık türü)
import importlib.util as _ilu  # noqa: E402

_ts_spec = _ilu.spec_from_file_location("testing_scaffold", HERE / "testing_scaffold.py")
test_scaffold = _ilu.module_from_spec(_ts_spec)
_ts_spec.loader.exec_module(test_scaffold)

CATEGORY = "testing"
OUTPUT_FILE = "testing/test_app.py"
APP_FILE = "backend/app.py"
# S4-03: TASK_RESULT.details'e giden test raporu alanları
REPORT_KEYS = ("tests_run", "passed", "failed", "skipped", "failing_tests", "failure_kind")


@dataclass
class Validation:
    ok: bool
    reason: str = ""
    details: dict = field(default_factory=dict)


def _app_code(context: dict) -> str:
    """context içindeki Backend Agent çıktısını (app.py) döndürür."""
    files = (context or {}).get("files") or {}
    return files.get(APP_FILE) or ""


def _count_test_cases(code: str) -> int:
    """Kodda unittest.TestCase alt sınıflarındaki test_ ile başlayan metot sayısı."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return 0
    count = 0
    for cls in ast.walk(tree):
        if not isinstance(cls, ast.ClassDef):
            continue
        for item in cls.body:
            if isinstance(item, ast.FunctionDef) and item.name.startswith("test_"):
                count += 1
    return count


def build_prompt(task: dict, context: dict, previous_error: Optional[str] = None,
                 previous_code: Optional[str] = None, focus: Optional[str] = None) -> str:
    """Modele gidecek talimat. Modeller İngilizce talimata daha iyi uyduğu için
    talimat İngilizce; gereksinim ve görev metni olduğu gibi eklenir."""
    context = context or {}
    requirement = context.get("requirement") or task.get("requirement") or ""
    app_code = _app_code(context)
    title = task.get("title", "")
    description = task.get("description", "")

    parts = [
        "You are the testing agent in a multi-agent software team.",
        "Write unit tests for the backend code below.",
        "",
        f"Project requirement:\n{requirement}" if requirement else "",
        f"Your task: {title}" + (f" - {description}" if description else ""),
        "",
        *plan_parts.spec_block(context, CATEGORY),
    ]
    if app_code:
        parts += [
            "The backend agent produced this code. Write tests for it:",
            "```python", app_code.strip(), "```",
            "",
        ]
    parts += [
        "Rules:",
        "1. One Python 3 file. Use ONLY the standard library (unittest). "
        "Do NOT use pytest, requests, or any package that needs pip install.",
        "2. Import the backend code with: "
        "from app import Handler, ENDPOINTS, SCHEMA, db, connect "
        "(use only the names that actually exist in app.py).",
        "3. Write a class that extends unittest.TestCase with methods named test_*.",
        "4. Each test method should test one behavior: correct status codes, "
        "JSON responses, CRUD operations, error handling, etc.",
        "5. For HTTP testing follow the skeleton below exactly: start the server once in "
        "setUpClass on port 0 (a free port) in a daemon thread, and in tearDownClass call "
        "server.shutdown() and server.server_close(). NEVER call join() on the server thread and "
        "never use a fixed port such as 9000: the tests would hang forever. "
        "Use urllib.request to make requests; import json if you parse JSON. "
        "Keep the table creation at the top of setUpClass: app.py creates its tables only "
        "when it is started directly, so without it every request fails with 'no such table'.",
        "6. Include at least 3 test methods. Never call one test method from another (a test "
        "returns None): put shared steps such as creating a record in a helper method whose "
        "name does not start with test_ and that returns the created record.",
        "7. Include if __name__ == \"__main__\": unittest.main() at the end.",
        "8. Reply with exactly one ```python code block and nothing else.",
    ]
    if focus:
        # Parça parça yapım: bu adımda yalnızca bir parçanın testleri eklenir
        parts += ["", focus]
        if previous_code:
            label = ("Your previous test file:" if previous_error else
                     "Current test file (the tests of the earlier features are finished):")
            parts += ["", label, "```python", previous_code.strip()[:16000], "```"]
            if previous_error:
                parts += [f"It was rejected because: {previous_error}",
                          "Fix ONLY this problem and send the complete file."]
            else:
                parts += ["Add new test methods ONLY for the new feature. Keep the existing "
                          "tests, helpers and setUpClass exactly as they are; send the complete file."]
            return "\n".join(p for p in parts if p is not None)
    parts += [
        "",
        "Start from this skeleton (replace the example test with tests for the real endpoints "
        "in ENDPOINTS; use the real field names from the code above):",
        "```python", TEST_SKELETON.strip(), "```",
    ]
    revision_files = context.get("revision_files") or {}
    if isinstance(revision_files, dict) and revision_files:
        parts += ["", "Previous files to revise (preserve valid behavior):"]
        for path, content in revision_files.items():
            if isinstance(content, str):
                parts += [str(path), content[:12000]]
        parts += ["Return the complete corrected file, not a diff."]
    if previous_error:
        parts += ["", f"Your previous answer was rejected because: {previous_error}",
                  "Fix this problem and send the complete file again."]
    return "\n".join(p for p in parts if p is not None)


def run_saved_tests(test_code: str, app_code: str, timeout: float = 30) -> dict:
    """Test dosyasını app.py ile birlikte geçici bir klasörde LLM'siz çalıştırır (S4-03).

    Testlerin kendisi başarısız olabilir (assertEqual vs.) — bu test edilen backend
    hakkında bir bulgudur (failure_kind=backend_failure), yeniden denenmez. Ama test
    dosyası çalıştırılamıyorsa (SyntaxError, ImportError, NameError, "Ran 0 tests"
    vb.: failure_kind=test_file_broken) sebep (error) modele geri bildirilir.
    Döner: {tests_run, passed, failed, skipped, failing_tests, failure_kind, error}.
    Master'daki "Testleri tekrar çalıştır" da bunu kullanır.
    """
    return unittest_report.run_unittest(test_code, app_code, timeout)


TEST_SKELETON = '''
import json
import sqlite3
import threading
import unittest
import urllib.error
import urllib.request
from http.server import HTTPServer

import app


class TestAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # app.py creates its tables only when started directly (__main__): create them here
        try:
            with sqlite3.connect(getattr(app, "DB", "app.db")) as conn:
                conn.executescript(getattr(app, "SCHEMA", ""))
        except sqlite3.Error:
            pass  # the tables already exist
        # port 0: the OS picks a free port (9000 may be used by a running backend)
        cls.server = HTTPServer(("127.0.0.1", 0), app.Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()      # stops serve_forever; never join() a serve_forever thread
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

    def test_list_books(self):
        status, body = self.request("GET", "/api/books")
        self.assertEqual(status, 200)
        self.assertIsInstance(body, list)


if __name__ == "__main__":
    unittest.main()
'''


def server_lifecycle_problem(code: str) -> Optional[str]:
    """Testleri çalıştırmadan önce, testlerin hiç bitmemesine yol açan sunucu kalıbı.
    Tam denemede (qwen2.5-coder:7b) 3 denemenin 3'ünde de testler sunucuyu serve_forever ile
    daemon olmayan bir thread'de başlatıp tearDownClass'ta thread.join() bekledi: testler
    30 sn'de bitmedi, model geri bildirimden ne yapacağını anlamadı."""
    if "serve_forever" not in code:
        return None
    hint = ("cls.server = HTTPServer((\"127.0.0.1\", 0), app.Handler) ile başlat, "
            "threading.Thread(target=cls.server.serve_forever, daemon=True).start() yap ve "
            "tearDownClass'ta cls.server.shutdown(); cls.server.server_close() çağır")
    if ".shutdown()" not in code:
        return ("sunucu serve_forever ile başlatılıyor ama hiç shutdown() çağrılmıyor: testler "
                "hiç bitmez. " + hint)
    if re.search(r"def tear[Dd]own\w*\(.*?\):(?:(?!\n    def ).)*?\.join\(\)", code, flags=re.S):
        return ("tearDown içinde thread.join() var: serve_forever thread'i kendiliğinden bitmez, "
                "join sonsuza kadar bekler. join() kullanma; " + hint)
    return None


TEST_CALL_RE = re.compile(r"\bself\.(test_\w+)\s*\(")


def test_call_problem(code: str) -> Optional[str]:
    """Bir test başka bir test metodunu çağırıyor mu? Tam denemede (not uygulaması) test_get_note
    `_, note = self.test_create_note()` yaptı: test metotları None döndürür, 3 testin 2'si
    'cannot unpack non-iterable NoneType' ile kaldı ve doğru backend suçlandı."""
    m = TEST_CALL_RE.search(code or "")
    if not m:
        return None
    return (f"bir test başka bir test metodunu çağırıyor (self.{m.group(1)}()): test metotları "
            "hiçbir şey döndürmez (None). Kayıt oluşturmak için adı test_ ile başlamayan, "
            "oluşan kaydı döndüren bir yardımcı metot yaz (ör. def create_note(self): "
            "status, body = self.request(\"POST\", ...); return body) ve testlerde onu çağır")


def validate(code: str, context: Optional[dict] = None,
             run_tests: bool = True) -> Validation:
    """Üretilen test kodunu kontrol eder. Kontroller ucuzdan pahalıya sıralıdır;
    ilk sorunda durur ve modele geri söylenebilecek bir sebep döndürür."""
    if not code or not code.strip():
        return Validation(False, "boş cevap, kod bulunamadı")
    error = compile_error(code)
    if error:
        return Validation(False, f"kod derlenmiyor ({error})")
    # Test dosyası doğal olarak "app" modülünü import eder; bu standart kütüphane
    # dışı bir paket değil, test edilen koddur.
    extra = [m for m in non_stdlib_imports(code) if m != "app"]
    if extra:
        return Validation(False, f"standart kütüphane dışı paket kullanıyor: {', '.join(extra)}")
    if not has_main_guard(code):
        return Validation(False, 'if __name__ == "__main__": bloğu yok')
    test_count = _count_test_cases(code)
    if test_count == 0:
        return Validation(False, "test_* ile başlayan test metodu bulunamadı")
    problem = server_lifecycle_problem(code) or test_call_problem(code)
    if problem:  # çalıştırmadan yakala: her denemede 30 sn beklenmesin
        return Validation(False, problem, details={"failure_kind": unittest_report.TEST_FILE_BROKEN})

    app_code = _app_code(context or {})
    details = {"test_count": test_count}
    if run_tests and app_code:
        report = run_saved_tests(code, app_code)
        if report["failure_kind"] == unittest_report.TEST_FILE_BROKEN:
            return Validation(False, report["error"],
                              details={"failure_kind": unittest_report.TEST_FILE_BROKEN})
        # S4-03: testler çalıştı; backend'in geçemediği testler bulgu olarak raporlanır
        details.update({k: report[k] for k in REPORT_KEYS})
        details["failure_lines"] = report.get("failure_lines") or {}

    return Validation(True, details=details)


# Bir parçanın fonksiyonları/testleri bu kadar token'ı geçmez; geçerse model döngüdedir.
PART_MAX_TOKENS = 1600
TRUNCATED_NOTE = (" (cevap uzunluk sınırında kesildi: açıklama ve tekrar yazma, yalnızca istenen "
                  "kodu kısa yaz)")


def _generate(llm: Any, prompt: str, max_tokens: Optional[int] = None) -> str:
    """Kod üretirken JSON zorlaması kapalı olmalı; istemci destekliyorsa kapatılır. max_tokens:
    çıktı sınırı (istemci destekliyorsa; döngüye giren model zaman aşımına kadar yazmasın)."""
    try:
        params = inspect.signature(llm.generate).parameters
    except (TypeError, ValueError):
        params = {}
    kwargs = {}
    if "json_mode" in params:
        kwargs["json_mode"] = False
    if max_tokens and "max_tokens" in params:
        kwargs["max_tokens"] = max_tokens
    return llm.generate(prompt, **kwargs)


def run(task: dict, context: dict, llm: Any, max_attempts: int = 3) -> dict:
    """Görevi çalıştırır. Kontrolden geçmeyen cevapta (test dosyası bozuk) sebebi
    modele söyleyip yeniden dener. Testler çalışıp backend bazılarını geçemezse
    yeniden denenmez: bu backend hakkında bir bulgudur (S4-03). Dönen sözlük S3-05'te
    TASK_RESULT mesajına dönüşür; ek alanlar TASK_RESULT.details'e gider:

        {"status": "done" | "failed", "files": {"testing/test_app.py": "..."},
         "test_count": n, "attempts": n, "error": "...", "summary": "...",
         "tests_run": n, "passed": n, "failed": n, "skipped": n,
         "failing_tests": ["TestBookAPI.test_x"],
         "failure_kind": None | "backend_failure" | "test_file_broken"}
    """
    contract = ((context or {}).get("plan") or {}).get("contract")
    function_style = (bool(contract) and contract.get("tests") and (context or {}).get("build_mode") == "parca"
                      and context.get("testing_style", "fonksiyon") == "fonksiyon")
    if function_style:
        # metot metot yazım; düzeltme turlarında (inceleme, S4-07) bulunan sorun söylenir
        feedback = ((context.get("review") or {}).get("feedback") or
                    str(task.get("description") or "").partition("S4-07 REVISION:")[2]).strip()
        return run_test_functions(task, context, llm, contract, feedback=feedback)
    if plan_parts.incremental(context):
        return run_parts(task, context, llm)
    previous_error, broken = None, None
    code = ""
    for attempt in range(1, max_attempts + 1):
        try:
            raw = _generate(llm, build_prompt(task, context, previous_error))
        except Exception as exc:  # Ollama kapalı / zaman aşımı: tekrar denemek fayda etmez
            return {"status": "failed", "files": {}, "test_count": 0, "attempts": attempt,
                    "error": f"LLM çağrısı başarısız: {exc}", "summary": ""}
        code = extract_code(raw)
        check = validate(code, context)
        if check.ok:
            test_count = check.details["test_count"]
            summary = f"{test_count} test metodu"
            if "tests_run" in check.details:
                summary = unittest_report.summary_text(check.details)
            return {
                "status": "done",
                "files": {OUTPUT_FILE: code},
                "attempts": attempt,
                "error": "",
                "summary": summary,
                **check.details,
            }
        previous_error, broken = check.reason, check.details.get("failure_kind")
    return {"status": "failed", "files": {OUTPUT_FILE: code} if code else {}, "test_count": 0,
            "attempts": max_attempts,
            "error": f"{max_attempts} denemede geçerli kod üretilemedi; son sebep: {previous_error}",
            "summary": "", **({"failure_kind": broken} if broken else {})}


def _test_names(code: str) -> set:
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return set()
    return {item.name for cls in ast.walk(tree) if isinstance(cls, ast.ClassDef)
            for item in cls.body if isinstance(item, ast.FunctionDef) and item.name.startswith("test_")}


def _backend_endpoint_keys(context: dict) -> list:
    """app.py'deki ENDPOINTS (backend'de eksik kalan parçaların testi istenmez)."""
    code = _app_code(context)
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "ENDPOINTS"
                                                for t in node.targets):
            try:
                value = ast.literal_eval(node.value)
            except ValueError:
                return []
            return [plan_parts.endpoint_key(ep) for ep in value if isinstance(ep, dict)]
    return []


def _backend_checked(context: dict) -> bool:
    """Backend dosyası canlı kontrollerden geçiyor mu (backend rolünün smoke_test'i)."""
    app_code = _app_code(context or {})
    if not app_code:
        return False
    try:
        import importlib.util as ilu
        path = ROOT / "worker-agents" / "backend-agent" / "role.py"
        spec = ilu.spec_from_file_location("backend_role_for_tests", path)
        mod = ilu.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.smoke_test(app_code, mod.parse_endpoints(app_code) or []) is None
    except Exception:
        return False


def run_test_functions(task: dict, context: dict, llm: Any, contract: dict, tries_per_part: int = 3,
                       feedback: str = "") -> dict:
    """Metot metot yazım (Sprint 5): test dosyasının çerçevesini (sunucu, tablolar, istek
    yardımcıları, her tablo için create_<tekil>()) sözleşmeden kod yazar; model her parçada
    yalnızca o parçanın test metotlarını yazar. Dosya her parçada backend'e karşı çalıştırılır.
    Dosyayı bozan metot (yükleme hatası, test içinden test çağrısı ...) yalnızca kendisi
    düzeltilir; backend'in geçemediği testler bulgudur (S4-03), yeniden denenmez."""
    backend = set(_backend_endpoint_keys(context))
    backend_checked = _backend_checked(context)
    planned = contract
    if backend:   # backend'in ekleyemediği tablolar için yardımcı (create_loan → POST /api/loans) ve
        # çerçeve testi yazılmaz (tam deneme 123805: entegrasyon "olmayan adres" diye başarısız saydı)
        contract = {**contract, "endpoints": [e for e in contract["endpoints"]
                                              if plan_parts.endpoint_key(e) in backend]}
    if (context or {}).get("testing_generated") is False:   # karşılaştırma: sözleşme testlerini de model yazar
        contract = {**contract, "generate_tests": False}
    skipped = test_scaffold.unwritable_tests(contract)
    by_part = test_scaffold.tests_by_part(contract)
    methods, done = [], []
    code, details = None, {}
    reasons, log, known = [], [], []
    attempts = 0
    generated = len(test_scaffold.fixed_methods(contract, backend))
    if generated:   # sözleşme testleri (kodla): model hiç çağrılmasa da dosya hazır
        base = test_scaffold.assemble(contract, [], backend)
        base_check = validate(base, context)
        if base_check.ok:
            code, details = base, base_check.details
    for part in contract["parts"]:
        tests = by_part.get(part["id"], [])
        part_eps = {(e["method"], e["path"]) for e in planned["endpoints"] if e["part"] == part["id"]}
        if not tests or (part_eps and not part_eps & backend):
            continue  # backend bu parçayı ekleyemediyse testleri yazılmaz
        names = [t["name"] for t in tests]
        prompt = test_scaffold.prompt_part(contract, part["id"], done)
        if feedback:
            prompt += ("\n\nThe review of the earlier version found these problems; make sure your tests "
                       "do not have them:\n" + feedback[:2000])
        error, previous, accepted = None, None, False
        fallback = None   # dosyayı bozmayan ama backend'e karşı bazı yeni testleri geçmeyen en iyi cevap
        keep = {}         # geçen testler: düzeltme turunda yalnızca geçmeyenler yeniden istenir
        for attempt in range(1, tries_per_part + 1):
            attempts += 1
            text = prompt
            if error:
                text += ("\n\nYour previous answer:\n```python\n" + (previous or "")[:5000] +
                         f"\n```\nIt was rejected because: {error}\nFix ONLY this problem.")
            try:
                raw = _generate(llm, text, max_tokens=PART_MAX_TOKENS)
            except Exception as exc:  # Ollama kapalı / zaman aşımı
                error = f"LLM çağrısı başarısız: {exc}"
                break
            wanted = [n for n in names if n not in keep]
            got, problem = test_scaffold.extract_methods(
                raw, wanted, {f"{k}_{e['singular']}" for e in test_scaffold.creatable(contract)
                              for k in ("create", "valid")}, contract)
            new = []
            if problem is None:
                written = dict(zip(wanted, got))
                new = [keep.get(n) or written[n] for n in names]
            if problem is None:
                candidate = test_scaffold.assemble(contract, methods + new, backend)
                check = validate(candidate, context)
                problem = None if check.ok else check.reason
            if problem is None and backend_checked:
                # Backend canlı kontrollerden (liste, 404, 400, CORS, ekle-listede-sil) geçti; bu
                # parçanın yeni testi geçmiyorsa büyük ihtimalle testin varsayımı yanlış (tam deneme
                # 111130: "id == 1"). Hata satırıyla modele geri gönderilir; düzelmezse son denemede
                # bulgu olarak kabul edilir (gerçek backend hatası gizlenmez).
                lines = check.details.get("failure_lines") or {}
                own = {n: lines.get(n) or lines.get(f"TestAPI.{n}", "") for n in names
                       if any(f.split(".")[-1] == n for f in check.details.get("failing_tests") or [])}
                if own:
                    failing = len(own)
                    if fallback is None or failing < fallback[0]:
                        fallback = (failing, new, candidate, check)
                    if attempt < tries_per_part:
                        # tam deneme 122021: model yalnızca geçmeyen testi yeniden yazdı, cevap "öteki
                        # testler yok" diye reddedildi. Geçenler tutulur, yalnızca geçmeyenler istenir.
                        keep = {n: src for n, src in zip(names, new) if n not in own}
                        problem = ("bu testler backend'e karşı geçmedi: " +
                                   "; ".join(f"{n}: {why or 'başarısız'}" for n, why in own.items()) +
                                   ". Backend kendi canlı kontrollerinden geçti; testin sözleşmede yazmayan "
                                   "bir şeyi varsaymadığından emin ol (sabit id, başlık, alan, sayı). "
                                   "Yalnızca şu metotları yeniden yaz (ötekiler geçti, korunuyor): " +
                                   ", ".join(own))
                    else:
                        _f, new, candidate, check = fallback
            if problem is None:
                methods += new
                done += names
                code, details, accepted = candidate, check.details, True
                log.append({"no": part["no"], "name": part["name"], "status": "tamam", "attempts": attempt,
                            "tests": len(names), "lines": sum(len(m.splitlines()) for m in new)})
                break
            if problem and getattr(llm, "last_truncated", False) is True:
                problem += TRUNCATED_NOTE
            reasons.append(f"{part['no']}. parça ({part['name']}), {attempt}. deneme: {problem}")
            if keep and new:
                new = [src for n, src in zip(names, new) if n not in keep]
            error, previous = problem, "\n\n".join(new) if new else extract_code(raw)
        if not accepted and fallback is not None:   # LLM hatasıyla erken çıkıldıysa en iyi cevap
            _f, new, candidate, check = fallback
            methods += new
            done += names
            code, details, accepted = candidate, check.details, True
            log.append({"no": part["no"], "name": part["name"], "status": "tamam", "attempts": tries_per_part,
                        "tests": len(names), "lines": sum(len(m.splitlines()) for m in new)})
        if not accepted:
            known.append(f"{part['no']}. parça ({part['name']}) testleri eklenemedi: {error}")
            log.append({"no": part["no"], "name": part["name"], "status": "eksik", "attempts": tries_per_part})
    if skipped:
        known.append("kayıt oluşturulamadığı için (backend'de ekleme eksik) yazılmayan testler: " +
                     ", ".join(skipped))
    if code is None:
        return {"status": "failed", "files": {}, "test_count": 0, "attempts": attempts,
                "error": "metot metot yazımda hiçbir parçanın testi yazılamadı; son sebep: "
                         + (known[-1] if known else "backend'de planın endpoint'i yok"),
                "attempt_errors": reasons, "parts": log, "summary": ""}
    summary = unittest_report.summary_text(details) if "tests_run" in details else \
        f"{details.get('test_count', 0)} test metodu"
    done_parts = sum(1 for p in log if p["status"] == "tamam")
    return {
        "status": "done", "files": {OUTPUT_FILE: code}, "attempts": max(1, attempts), "error": "",
        "parts": log, "build_mode": "parca", "testing_style": "fonksiyon",
        **({"known_issues": known} if known else {}),
        **({"attempt_errors": reasons} if reasons else {}),
        "generated_tests": generated,
        "summary": f"{summary} · sözleşme testleri kodla: {generated}, kural testleri modelle: "
                   f"{sum(p.get('tests', 0) for p in log)} ({done_parts}/{len(log)} parça, "
                   f"{sum(p.get('lines', 0) for p in log)} satır)",
        **details,
    }


def run_parts(task: dict, context: dict, llm: Any, tries_per_part: int = 3) -> dict:
    """Parça parça yapım (Sprint 5): her parçada o parçanın testleri test dosyasına eklenir ve
    dosya backend'e karşı hemen çalıştırılır. Test dosyası bozulursa (import, NameError, test
    içinden test çağrısı...) yalnızca o parçanın eklemesi düzeltilir; önceki testler korunur.
    Backend'in geçemediği testler bulgudur (S4-03): yeniden denenmez, raporlanır."""
    parts = plan_parts.parts(context)
    total = len(parts)
    backend = set(_backend_endpoint_keys(context))
    code, details = None, {}
    reasons, log, known = [], [], []
    attempts = 0
    for part in parts:
        eps = [plan_parts.endpoint_key(ep) for ep in plan_parts.part_endpoints(part)]
        eps = [key for key in eps if key in backend]
        if not eps:
            continue
        focus = "\n".join([
            f"The tests are written feature by feature. Now write the tests of feature "
            f"{part.get('no')} of {total}.",
            plan_parts.part_text(part),
            "",
            "Add 1 to 3 test methods that check exactly this feature (its endpoints and the "
            "'Done when' items). Do not test later features yet.",
        ])
        before = _test_names(code) if code else set()
        previous_error, attempt_code, accepted = None, None, False
        for attempt in range(1, tries_per_part + 1):
            attempts += 1
            base = attempt_code if previous_error and attempt_code else code
            try:
                raw = _generate(llm, build_prompt(task, context, previous_error, base, focus=focus))
            except Exception as exc:  # Ollama kapalı / zaman aşımı
                previous_error = f"LLM çağrısı başarısız: {exc}"
                break
            new = extract_code(raw)
            check = validate(new, context)
            problem = None if check.ok else check.reason
            if problem is None:
                names = _test_names(new)
                if before - names:
                    problem = ("önceki parçaların testleri silinmiş: " + ", ".join(sorted(before - names)) +
                               ". Mevcut testleri koru, yalnızca yeni testleri ekle")
                elif not names - before:
                    problem = "bu parça için yeni bir test_* metodu eklenmemiş"
            if problem is None:
                code, details, accepted = new, check.details, True
                log.append({"no": part.get("no"), "name": part.get("name"), "status": "tamam",
                            "attempts": attempt, "tests": len(_test_names(new) - before)})
                break
            reasons.append(f"{part.get('no')}. parça ({part.get('name')}), {attempt}. deneme: {problem}")
            previous_error = problem
            attempt_code = new if new and new.strip() else attempt_code
        if not accepted:
            known.append(f"{part.get('no')}. parça ({part.get('name')}) testleri eklenemedi: {previous_error}")
            log.append({"no": part.get("no"), "name": part.get("name"), "status": "eksik",
                        "attempts": tries_per_part})
    if code is None:
        return {"status": "failed", "files": {}, "test_count": 0, "attempts": attempts,
                "error": "parça parça yapımda hiçbir parçanın testi yazılamadı; son sebep: "
                         + (known[-1] if known else "backend'de planın endpoint'i yok"),
                "attempt_errors": reasons, "parts": log, "summary": ""}
    summary = unittest_report.summary_text(details) if "tests_run" in details else \
        f"{details.get('test_count', 0)} test metodu"
    done = sum(1 for p in log if p["status"] == "tamam")
    return {
        "status": "done",
        "files": {OUTPUT_FILE: code},
        "attempts": attempts,
        "error": "",
        "parts": log,
        "build_mode": "parca",
        **({"known_issues": known} if known else {}),
        **({"attempt_errors": reasons} if reasons else {}),
        "summary": f"{summary} · parça parça: {done}/{len(log)} parça",
        **details,
    }


def main(argv=None) -> int:
    """Testing ajanını Master'a bağlamadan tek başına dener."""
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "master-agent"))
    from shared import config
    from llm_client import OllamaClient

    p = argparse.ArgumentParser(description="Testing Agent'ı tek başına çalıştırır (S3-04).")
    p.add_argument("--model", default="qwen2.5-coder:7b", help="Ollama modeli (agent_okan: qwen2.5-coder:7b)")
    p.add_argument("--requirement", default="Online kütüphane sistemi: üyeler kitap arayıp "
                                            "ödünç alabilsin, kütüphaneci iadeleri takip etsin")
    p.add_argument("--app", default=str(ROOT / "projects" / "manual" / "backend" / "app.py"),
                   help="Test edilecek backend app.py dosyası")
    p.add_argument("--title", default="Test")
    p.add_argument("--description", default="Backend API için birim testleri")
    p.add_argument("--out", default=str(ROOT / "projects" / "manual"),
                   help="Üretilen test_app.py'nin yazılacağı proje klasörü")
    p.add_argument("--attempts", type=int, default=3)
    p.add_argument("--ollama", default=config.OLLAMA_HOST,
                   help="Ollama adresi (Tailscale ile başka makine: http://<cihaz-adı>:11434)")
    args = p.parse_args(argv)

    app_path = Path(args.app)
    if not app_path.exists():
        print(f"Backend app.py bulunamadı: {app_path}\n"
              "Önce Backend Agent'ı çalıştırın (S3-02): python3 worker-agents/backend-agent/role.py",
              file=sys.stderr)
        return 1
    app_code = app_path.read_text(encoding="utf-8")
    context = {"requirement": args.requirement, "files": {APP_FILE: app_code}}
    task = {"title": args.title, "description": args.description}
    llm = OllamaClient(model=args.model, base_url=args.ollama, timeout=300)
    if not llm.health_check():
        print(f"Ollama'ya ulaşılamadı ({args.ollama}). Ollama açık mı?", file=sys.stderr)
        return 1

    print(f"{args.model} ile test kodu üretiliyor (en fazla {args.attempts} deneme)...")
    result = run(task, context, llm, max_attempts=args.attempts)
    for rel_path, content in result["files"].items():
        target = Path(args.out) / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        print(f"Yazıldı: {target}")
    if result["status"] == "done":
        print(f"Başarılı ({result['attempts']}. denemede): {result['summary']}")
        print(f"Çalıştırmak için: python3 -m unittest {Path(args.out) / OUTPUT_FILE}")
        return 0
    print(f"Başarısız: {result['error']}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())

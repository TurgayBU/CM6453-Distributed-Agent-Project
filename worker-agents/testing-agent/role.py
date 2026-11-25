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
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "worker-agents" / "common"))

from codegen import (  # noqa: E402
    compile_error, extract_code, has_main_guard, non_stdlib_imports,
)

CATEGORY = "testing"
OUTPUT_FILE = "testing/test_app.py"
APP_FILE = "backend/app.py"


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


def build_prompt(task: dict, context: dict, previous_error: Optional[str] = None) -> str:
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
        "5. For HTTP testing, start the server on a free port in setUp using "
        "threading and HTTPServer, and shut it down in tearDown. "
        "Use urllib.request to make requests.",
        "6. Include at least 3 test methods.",
        "7. Include if __name__ == \"__main__\": unittest.main() at the end.",
        "8. Reply with exactly one ```python code block and nothing else.",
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


def _run_tests(test_code: str, app_code: str, timeout: float = 30) -> Optional[str]:
    """Test dosyasını app.py ile birlikte geçici bir klasörde çalıştırır.

    Testlerin kendisi başarısız olabilir (assertEqual vs.) — bu sorun değil,
    test edilen backend kodu yanlış olabilir. Ama test dosyası çalıştırılamıyorsa
    (SyntaxError, ImportError, NameError vb.) bu modele geri bildirilir.
    Sorun yoksa None, varsa kısa bir hata metni döndürür.
    """
    # ignore_cleanup_errors: Windows'ta testlerin açtığı app.db bir an daha kilitli
    # kalabilir; silinemeyen geçici klasör hata sayılmasın.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        (tmp_path / "app.py").write_text(app_code, encoding="utf-8")
        (tmp_path / "test_app.py").write_text(test_code, encoding="utf-8")
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "unittest", "test_app", "-v"],
                cwd=tmp, capture_output=True, text=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return (f"testler {timeout:.0f} sn içinde bitmedi; sonsuz döngü veya "
                    "sunucuyu kapatmayan bir setUp olabilir")
        stderr = proc.stderr or ""
        # unittest exit code: 0 = pass, 1 = test failures/errors, 2 = usage error
        # returncode >= 2 → test dosyası hiç yüklenemedi
        if proc.returncode >= 2:
            lines = [ln for ln in stderr.strip().splitlines() if ln.strip()]
            last = lines[-1] if lines else f"çıkış kodu {proc.returncode}"
            return f"test dosyası çalıştırılamadı: {last}"
        # returncode == 1 olabilir; test modülü import edilemiyorsa bu da hatadır
        if proc.returncode == 1 and "Failed to import test module" in stderr:
            lines = [ln for ln in stderr.strip().splitlines() if ln.strip()]
            last = lines[-1] if lines else "import hatası"
            return f"test dosyası çalıştırılamadı: {last}"
    return None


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

    app_code = _app_code(context or {})
    if run_tests and app_code:
        error = _run_tests(code, app_code)
        if error:
            return Validation(False, error)

    return Validation(True, details={
        "test_count": test_count,
    })


def _generate(llm: Any, prompt: str) -> str:
    """Kod üretirken JSON zorlaması kapalı olmalı; istemci destekliyorsa kapatılır."""
    try:
        params = inspect.signature(llm.generate).parameters
    except (TypeError, ValueError):
        params = {}
    if "json_mode" in params:
        return llm.generate(prompt, json_mode=False)
    return llm.generate(prompt)


def run(task: dict, context: dict, llm: Any, max_attempts: int = 3) -> dict:
    """Görevi çalıştırır. Kontrolden geçmeyen cevapta sebebi modele söyleyip
    yeniden dener. Dönen sözlük S3-05'te TASK_RESULT mesajına dönüşür:

        {"status": "done" | "failed", "files": {"testing/test_app.py": "..."},
         "test_count": n, "attempts": n, "error": "...", "summary": "..."}
    """
    previous_error = None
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
            return {
                "status": "done",
                "files": {OUTPUT_FILE: code},
                "test_count": test_count,
                "attempts": attempt,
                "error": "",
                "summary": f"{test_count} test metodu",
            }
        previous_error = check.reason
    return {"status": "failed", "files": {OUTPUT_FILE: code} if code else {}, "test_count": 0,
            "attempts": max_attempts,
            "error": f"{max_attempts} denemede geçerli kod üretilemedi; son sebep: {previous_error}",
            "summary": ""}


def main(argv=None) -> int:
    """Testing ajanını Master'a bağlamadan tek başına dener."""
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "master-agent"))
    from shared import config
    from llm_client import OllamaClient

    p = argparse.ArgumentParser(description="Testing Agent'ı tek başına çalıştırır (S3-04).")
    p.add_argument("--model", default="gemma3:4b", help="Ollama modeli (agent_okan: gemma3:4b)")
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

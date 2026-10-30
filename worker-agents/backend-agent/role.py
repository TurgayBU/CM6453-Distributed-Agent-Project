"""
Backend Agent rolü (S3-02): backend görevini LLM ile gerçekten koda dönüştürür.

Girdi : backend görevi + gereksinim + Database Agent'ın ürettiği şema (context)
Çıktı : backend/app.py, yalnızca Python standart kütüphanesiyle çalışan bir REST API
        ve frontend ajanının (S3-01) kullanacağı ENDPOINTS listesi

Her ajan rolü aynı arayüzü sunar; S3-05'teki ajan döngüsü bunları çağırır:

    CATEGORY, OUTPUT_FILE
    build_prompt(task, context, previous_error=None) -> str
    validate(code, context) -> Validation
    run(task, context, llm, max_attempts=3) -> dict   (TASK_RESULT'a dönüşür)

context biçimi:
    {"requirement": "Online kütüphane sistemi ...",
     "files": {"database/schema.sql": "CREATE TABLE ..."}}

Tek başına denemek için (Ollama açık olmalı):
    python3 worker-agents/backend-agent/role.py --model gemma3:4b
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

from codegen import (  # noqa: E402
    compile_error, extract_code, has_main_guard, import_check, non_stdlib_imports,
)

CATEGORY = "backend"
OUTPUT_FILE = "backend/app.py"
SCHEMA_FILE = "database/schema.sql"
DEFAULT_PORT = 9000
HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")

TABLE_RE = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"\[]?(\w+)", re.IGNORECASE)


@dataclass
class Validation:
    ok: bool
    reason: str = ""
    details: dict = field(default_factory=dict)


def schema_tables(schema_sql: str) -> list[str]:
    """Şemadaki tablo adları, yazıldıkları sırayla."""
    return TABLE_RE.findall(schema_sql or "")


def _schema(context: dict) -> str:
    files = (context or {}).get("files") or {}
    return files.get(SCHEMA_FILE) or (context or {}).get("schema") or ""


def build_prompt(task: dict, context: dict, previous_error: Optional[str] = None) -> str:
    """Modele gidecek talimat. Modeller İngilizce talimata daha iyi uyduğu için
    talimat İngilizce; gereksinim ve görev metni olduğu gibi eklenir."""
    context = context or {}
    requirement = context.get("requirement") or task.get("requirement") or ""
    schema = _schema(context)
    tables = schema_tables(schema)
    title = task.get("title", "")
    description = task.get("description", "")

    parts = [
        "You are the backend developer agent in a multi-agent software team.",
        "Write the backend for the project below.",
        "",
        f"Project requirement:\n{requirement}" if requirement else "",
        f"Your task: {title}" + (f" - {description}" if description else ""),
        "",
    ]
    if schema:
        parts += [
            "The database agent already designed this SQLite schema. Use it as is:",
            "```sql", schema.strip(), "```",
            f"Tables: {', '.join(tables)}" if tables else "",
            "",
        ]
    parts += [
        "Rules:",
        "1. One Python 3 file. Use ONLY the standard library (http.server, sqlite3, json, urllib). "
        "Do NOT use Flask, FastAPI, Django or any package that needs pip install.",
        "2. Store data in a SQLite file named app.db. At startup create the tables by running "
        "the schema above (keep it in a SCHEMA string constant and call executescript).",
        "3. Provide JSON REST endpoints under /api/ that cover the task: list, create and update "
        "the main records. Return JSON with correct HTTP status codes and an "
        "Access-Control-Allow-Origin: * header.",
        "4. Define a module-level list named ENDPOINTS describing every endpoint, for example:",
        'ENDPOINTS = [{"method": "GET", "path": "/api/books", "description": "List books"}]',
        "5. Importing the file must NOT start the server. Start it only inside "
        f'if __name__ == "__main__": on port {DEFAULT_PORT}.',
        "6. Reply with exactly one ```python code block and nothing else.",
    ]
    if previous_error:
        parts += ["", f"Your previous answer was rejected because: {previous_error}",
                  "Fix this problem and send the complete file again."]
    return "\n".join(p for p in parts if p is not None)


def parse_endpoints(code: str) -> Optional[list]:
    """Koddaki ENDPOINTS listesini (çalıştırmadan) okur; yoksa veya okunamazsa None."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else (
            [node.target] if isinstance(node, ast.AnnAssign) else [])
        if any(isinstance(t, ast.Name) and t.id == "ENDPOINTS" for t in targets) and node.value:
            try:
                value = ast.literal_eval(node.value)
            except (ValueError, SyntaxError, TypeError):
                return None
            return value if isinstance(value, list) else None
    return None


def _endpoint_problem(endpoints: list) -> Optional[str]:
    if not endpoints:
        return "ENDPOINTS listesi boş"
    for ep in endpoints:
        if not isinstance(ep, dict):
            return "ENDPOINTS elemanları sözlük (dict) olmalı"
        method = str(ep.get("method", "")).upper()
        path = str(ep.get("path", ""))
        if method not in HTTP_METHODS:
            return f"geçersiz HTTP metodu: {ep.get('method')!r}"
        if not path.startswith("/"):
            return f"endpoint yolu '/' ile başlamalı: {path!r}"
    return None


def validate(code: str, context: Optional[dict] = None, import_timeout: float = 10) -> Validation:
    """Üretilen backend kodunu kontrol eder. Kontroller ucuzdan pahalıya sıralıdır;
    ilk sorunda durur ve modele geri söylenebilecek bir sebep döndürür."""
    if not code or not code.strip():
        return Validation(False, "boş cevap, kod bulunamadı")
    error = compile_error(code)
    if error:
        return Validation(False, f"kod derlenmiyor ({error})")
    extra = non_stdlib_imports(code)
    if extra:
        return Validation(False, f"standart kütüphane dışı paket kullanıyor: {', '.join(extra)}")
    if not has_main_guard(code):
        return Validation(False, 'if __name__ == "__main__": bloğu yok; import edilince sunucu başlar')
    endpoints = parse_endpoints(code)
    if endpoints is None:
        return Validation(False, "modül seviyesinde okunabilir bir ENDPOINTS listesi yok")
    problem = _endpoint_problem(endpoints)
    if problem:
        return Validation(False, problem)

    tables = schema_tables(_schema(context or {}))
    used = [t for t in tables if re.search(rf"\b{re.escape(t)}\b", code, re.IGNORECASE)]
    if tables and not used:
        return Validation(False, f"şemadaki tabloların hiçbirini kullanmıyor ({', '.join(tables)})")

    error = import_check(code, timeout=import_timeout)
    if error:
        return Validation(False, f"import edilirken hata: {error}")

    return Validation(True, details={
        "endpoints": endpoints,
        "tables_used": used,
        "tables_unused": [t for t in tables if t not in used],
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

        {"status": "done" | "failed", "files": {"backend/app.py": "..."},
         "endpoints": [...], "attempts": n, "error": "...", "summary": "..."}
    """
    previous_error = None
    code = ""
    for attempt in range(1, max_attempts + 1):
        try:
            raw = _generate(llm, build_prompt(task, context, previous_error))
        except Exception as exc:  # Ollama kapalı / zaman aşımı: tekrar denemek fayda etmez
            return {"status": "failed", "files": {}, "endpoints": [], "attempts": attempt,
                    "error": f"LLM çağrısı başarısız: {exc}", "summary": ""}
        code = extract_code(raw)
        check = validate(code, context)
        if check.ok:
            endpoints = check.details["endpoints"]
            return {
                "status": "done",
                "files": {OUTPUT_FILE: code},
                "endpoints": endpoints,
                "attempts": attempt,
                "error": "",
                "summary": f"{len(endpoints)} endpoint, tablolar: "
                           f"{', '.join(check.details['tables_used']) or '-'}",
            }
        previous_error = check.reason
    return {"status": "failed", "files": {OUTPUT_FILE: code} if code else {}, "endpoints": [],
            "attempts": max_attempts,
            "error": f"{max_attempts} denemede geçerli kod üretilemedi; son sebep: {previous_error}",
            "summary": ""}


def main(argv=None) -> int:
    """Backend ajanını Master'a bağlamadan tek başına dener."""
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "master-agent"))
    from shared import config
    from llm_client import OllamaClient

    p = argparse.ArgumentParser(description="Backend Agent'ı tek başına çalıştırır (S3-02).")
    p.add_argument("--model", default="gemma3:4b", help="Ollama modeli (agent_merve: gemma3:4b)")
    p.add_argument("--requirement", default="Online kütüphane sistemi: üyeler kitap arayıp "
                                            "ödünç alabilsin, kütüphaneci iadeleri takip etsin")
    p.add_argument("--schema", default=str(HERE / "examples" / "library_schema.sql"),
                   help="Database ajanının ürettiği şema dosyası")
    p.add_argument("--title", default="API")
    p.add_argument("--description", default="Kitap, üye ve ödünç alma işlemleri için REST API")
    p.add_argument("--out", default=str(ROOT / "projects" / "manual"),
                   help="Üretilen app.py'nin yazılacağı proje klasörü")
    p.add_argument("--attempts", type=int, default=3)
    p.add_argument("--ollama", default=config.OLLAMA_HOST,
                   help="Ollama adresi (Tailscale ile başka makine: http://<cihaz-adı>:11434)")
    args = p.parse_args(argv)

    schema = Path(args.schema).read_text(encoding="utf-8")
    context = {"requirement": args.requirement, "files": {SCHEMA_FILE: schema}}
    task = {"title": args.title, "description": args.description}
    llm = OllamaClient(model=args.model, base_url=args.ollama, timeout=300)
    if not llm.health_check():
        print(f"Ollama'ya ulaşılamadı ({args.ollama}). Ollama açık mı?", file=sys.stderr)
        return 1

    print(f"{args.model} ile backend üretiliyor (en fazla {args.attempts} deneme)...")
    result = run(task, context, llm, max_attempts=args.attempts)
    for rel_path, content in result["files"].items():
        target = Path(args.out) / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        print(f"Yazıldı: {target}")
    if result["status"] == "done":
        print(f"Başarılı ({result['attempts']}. denemede): {result['summary']}")
        for ep in result["endpoints"]:
            print(f"  {ep['method']:<6} {ep['path']:<28} {ep.get('description', '')}")
        print(f"Çalıştırmak için: python3 {Path(args.out) / OUTPUT_FILE}")
        return 0
    print(f"Başarısız: {result['error']}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())

"""
Frontend Agent rolü (S3-01): frontend görevini LLM ile gerçek bir arayüze dönüştürür.

Girdi : gereksinim + frontend görevi + Backend Agent'ın endpoint listesi
        (S3-07 bağımlılığıyla context içinde gelir: backend/app.py içindeki
        ENDPOINTS listesi okunur)
Çıktı : frontend/index.html, tek dosyalık arayüz (HTML + gömülü CSS + JavaScript)
Kontrol: boş değil, geçerli HTML (Python'un html.parser modülü hatasız okuyor,
        etiketler doğru kapanıyor), backend endpoint'lerinden en az birini kullanıyor.

Her ajan rolü aynı arayüzü sunar; S3-05'teki ajan döngüsü (task_runner.py) bunları çağırır:

    CATEGORY, OUTPUT_FILE
    build_prompt(task, context, previous_error=None) -> str
    validate(code, context) -> Validation
    run(task, context, llm, max_attempts=3) -> dict   (TASK_RESULT'a dönüşür)

context biçimi (master-agent/db_writer.py dependency_context):
    {"requirement": "Online kütüphane sistemi ...",
     "files": {"backend/app.py": "import json ... ENDPOINTS = [...]"},
     "outputs": {"backend": {"status": "done", "summary": "...", ...}}}
İsteğe bağlı: "endpoints": [{"method": "GET", "path": "/api/books"}] doğrudan
verilebilir, "api_base": "http://localhost:9000" backend adresini değiştirir.

Tek başına denemek için (Ollama açık olmalı):
    python3 worker-agents/frontend-agent/role.py --model qwen2.5-coder:7b
"""
import argparse
import ast
import inspect
import re
import sys
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Optional

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "worker-agents" / "common"))

import plan_parts  # noqa: E402
import importlib.util as _ilu  # noqa: E402

_fs_spec = _ilu.spec_from_file_location("frontend_scaffold", Path(__file__).resolve().parent / "frontend_scaffold.py")
frontend_scaffold = _ilu.module_from_spec(_fs_spec)
_fs_spec.loader.exec_module(frontend_scaffold)
from codegen import FENCE_RE, GREEDY_FENCE_RE, compile_error  # noqa: E402

CATEGORY = "frontend"
OUTPUT_FILE = "frontend/index.html"
APP_FILE = "backend/app.py"
SCHEMA_FILE = "database/schema.sql"
DEFAULT_API_BASE = "http://localhost:9000"   # backend-agent/role.py DEFAULT_PORT
HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
MAX_CODE_IN_PROMPT = 3000                    # küçük modellerin bağlamını doldurmasın

# Kapanış etiketi olmayan (void) ve HTML5'te kapanışı isteğe bağlı olan etiketler
VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
             "param", "source", "track", "wbr"}
OPTIONAL_CLOSE = {"html", "head", "body", "p", "li", "dt", "dd", "option", "optgroup",
                  "tr", "td", "th", "thead", "tbody", "tfoot", "colgroup", "caption",
                  "rt", "rp"}

TEMPLATE = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>...</title>
  <style>
    /* simple, clean styles */
  </style>
</head>
<body>
  <h1>...</h1>
  <!-- forms and tables for the records -->
  <script>
    const API_BASE = "%s";

    async function api(method, path, body) {
      const res = await fetch(API_BASE + path, {
        method,
        headers: {"Content-Type": "application/json"},
        body: body ? JSON.stringify(body) : undefined,
      });
      const text = await res.text();            // a 204 or empty answer has no JSON body
      const data = text ? JSON.parse(text) : null;
      if (!res.ok) throw new Error((data && data.error) || ("HTTP " + res.status));
      return data;
    }
    // e.g. api("GET", "/api/<table>").then(rows => ...render rows...)
  </script>
</body>
</html>
""" % DEFAULT_API_BASE


@dataclass
class Validation:
    ok: bool
    reason: str = ""
    details: dict = field(default_factory=dict)


# ---------------------------------------------------------------- girdi (context)
def _files(context: dict) -> dict:
    return (context or {}).get("files") or {}


def _app_code(context: dict) -> str:
    """context içindeki Backend Agent çıktısı (backend/app.py)."""
    return _files(context).get(APP_FILE) or ""


def api_base(context: Optional[dict]) -> str:
    return str((context or {}).get("api_base") or DEFAULT_API_BASE).rstrip("/")


def _module_constant(code: str, name: str):
    """Python kodundaki modül seviyesi sabiti çalıştırmadan okur; yoksa None."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else (
            [node.target] if isinstance(node, ast.AnnAssign) else [])
        if any(isinstance(t, ast.Name) and t.id == name for t in targets) and node.value:
            try:
                return ast.literal_eval(node.value)
            except (ValueError, SyntaxError, TypeError):
                return None
    return None


def _normalize(endpoints) -> list:
    """Endpoint listesini [{"method", "path", "description"}] biçimine getirir."""
    out = []
    for ep in endpoints or []:
        if isinstance(ep, str):  # "GET /api/books" ya da "/api/books"
            parts = ep.split()
            method, path = (parts[0], parts[-1]) if len(parts) > 1 else ("GET", parts[0] if parts else "")
            ep = {"method": method, "path": path}
        if not isinstance(ep, dict):
            continue
        path = str(ep.get("path") or "").strip()
        if not path.startswith("/"):
            continue
        method = str(ep.get("method") or "GET").upper()
        out.append({"method": method if method in HTTP_METHODS else "GET",
                    "path": path, "description": str(ep.get("description") or "")})
    return out


def backend_endpoints(context: Optional[dict]) -> list:
    """Frontend'in kullanacağı backend endpoint'leri. Sırayla bakılır:
    context["endpoints"] -> context["outputs"]["backend"]["endpoints"]
    -> backend/app.py içindeki ENDPOINTS listesi -> app.py'deki "/api/..." metinleri."""
    context = context or {}
    direct = context.get("endpoints")
    if isinstance(direct, list) and _normalize(direct):
        return _normalize(direct)
    backend_out = ((context.get("outputs") or {}).get("backend") or {})
    if isinstance(backend_out, dict) and isinstance(backend_out.get("endpoints"), list):
        eps = _normalize(backend_out["endpoints"])
        if eps:
            return eps
    code = _app_code(context)
    if not code:
        return []
    parsed = _module_constant(code, "ENDPOINTS")
    if isinstance(parsed, list) and _normalize(parsed):
        return _normalize(parsed)
    # ENDPOINTS okunamadıysa koddaki yol metinlerinden tahmin et
    paths = []
    for p in re.findall(r"[\"'](/api/[\w/<>{}:.-]*)[\"']", code):
        if p not in paths:
            paths.append(p)
    return [{"method": "GET", "path": p, "description": ""} for p in paths]


def _schema_text(context: dict) -> str:
    """Alan adlarını göstermek için şema: database/schema.sql ya da app.py'deki SCHEMA."""
    schema = _files(context).get(SCHEMA_FILE) or ""
    if not schema:
        value = _module_constant(_app_code(context), "SCHEMA")
        schema = value if isinstance(value, str) else ""
    return schema.strip()


def endpoint_prefix(path: str) -> str:
    """Yolun parametreden önceki sabit kısmı: /api/loans/<id>/return -> /api/loans."""
    static = []
    for seg in path.strip("/").split("/"):
        if not seg or re.search(r"[<{:]", seg):
            break
        static.append(seg)
    return "/" + "/".join(static) if static else ""


# ---------------------------------------------------------------- prompt
def build_prompt(task: dict, context: dict, previous_error: Optional[str] = None,
                 previous_code: Optional[str] = None, focus: Optional[str] = None) -> str:
    """Modele gidecek talimat. Modeller İngilizce talimata daha iyi uyduğu için
    talimat İngilizce; gereksinim ve görev metni olduğu gibi eklenir."""
    context = context or {}
    requirement = context.get("requirement") or task.get("requirement") or ""
    title = task.get("title", "")
    description = task.get("description", "")
    endpoints = backend_endpoints(context)
    base = api_base(context)

    parts = [
        "You are the frontend developer agent in a multi-agent software team.",
        "Write the web user interface for the project below.",
        "",
        f"Project requirement:\n{requirement}" if requirement else "",
        f"Your task: {title}" + (f" - {description}" if description else ""),
        "",
        *plan_parts.spec_block(context, CATEGORY),
    ]
    if endpoints:
        parts += [f"The backend agent already built a JSON REST API running at {base}. "
                  "Use these endpoints:"]
        parts += [f"- {ep['method']} {ep['path']}" + (f"  ({ep['description']})" if ep["description"] else "")
                  for ep in endpoints]
        parts += ["Path parts like <id> or {id} are placeholders for a record id.", ""]
    else:
        code = _app_code(context)
        if code:
            parts += ["The backend agent wrote this API code; use its endpoints:",
                      "```python", code.strip()[:MAX_CODE_IN_PROMPT], "```", ""]
    schema = _schema_text(context)
    if schema:
        parts += ["The records have these fields (database schema):",
                  "```sql", schema[:MAX_CODE_IN_PROMPT], "```", ""]
    parts += [
        "Rules:",
        "1. ONE self-contained HTML5 file: CSS inside <style>, JavaScript inside <script>. "
        "Do NOT use React, Vue, jQuery, npm packages or external CDN files; plain HTML, CSS "
        "and JavaScript only, so the file opens directly in a browser.",
        f'2. Define const API_BASE = "{base}"; and call the backend with '
        "fetch(API_BASE + path). Send and receive JSON "
        '(headers: {"Content-Type": "application/json"}, body: JSON.stringify(data)).',
        "3. Use the endpoints above exactly as written: show the records from the GET list "
        "endpoints in tables or lists, and give a form for every POST endpoint. "
        "Refresh the list after a change.",
        "4. Show a short error message on the page when a request fails (use try/catch); "
        "never use alert() for every result. Call the backend only through the api() helper "
        "of the template: it also handles answers without a body (e.g. after DELETE).",
        "5. Close every tag you open; the file must be valid HTML.",
        "6. Reply with exactly one ```html code block and nothing else.",
    ]
    if focus:
        # Parça parça yapım: bu adımda sayfaya yalnızca bir parça eklenir
        parts += ["", focus]
        if previous_code and not previous_error:
            parts += ["", "Current page (the earlier features are finished and work):",
                      "```html", previous_code.strip()[:16000], "```",
                      "Add ONLY the new feature to this page (a new section, form, button or "
                      "column). Keep everything that is already there exactly as it is and send "
                      "the complete file."]
            return "\n".join(p for p in parts if p is not None)
    parts += [
        "",
        "Start from this template and complete it:",
        "```html", TEMPLATE.strip().replace(DEFAULT_API_BASE, base), "```",
    ]
    revision_files = context.get("revision_files") or {}
    if isinstance(revision_files, dict) and revision_files:
        parts += ["", "Previous files to revise (preserve valid behavior):"]
        for path, content in revision_files.items():
            if isinstance(content, str):
                parts += [str(path), content[:12000]]
        parts += ["Return the complete corrected file, not a diff."]
    if previous_error and previous_code:
        # Hedefli düzeltme: sıfırdan yazınca her denemede başka bir yer bozuluyordu
        # (tam deneme: 3 denemede 3 farklı bozuk HTML)
        parts += ["", "Your previous file:", "```html", previous_code.strip()[:16000], "```",
                  f"It was rejected because: {previous_error}",
                  "Fix ONLY this problem. Keep everything else exactly as it is and send the "
                  "complete corrected file."]
    elif previous_error:
        parts += ["", f"Your previous answer was rejected because: {previous_error}",
                  "Fix this problem and send the complete file again."]
    return "\n".join(p for p in parts if p is not None)


# ---------------------------------------------------------------- çıktı çıkarma
def _looks_like_html(text: str) -> bool:
    return bool(re.search(r"<!DOCTYPE\s+html|<html[\s>]|<body[\s>]", text, re.IGNORECASE))


def extract_html(text: str) -> str:
    """LLM cevabından HTML dosyasını çıkarır.

    Model bazen açıklama + ```html bloğu, bazen HTML/CSS/JS'i ayrı bloklarda,
    bazen de hiç blok kullanmadan düz HTML verir. Tam bir HTML belgesi olan en
    uzun blok seçilir; yoksa en uzun blok; o da yoksa metindeki <html>...</html>."""
    text = text or ""
    candidates = [c.strip() for c in FENCE_RE.findall(text)]
    greedy = GREEDY_FENCE_RE.search(text)
    if greedy:
        candidates.append(greedy.group(1).strip())
    candidates = [c for c in candidates if c]
    html_blocks = [c for c in candidates if _looks_like_html(c) and "```" not in c]
    if html_blocks:
        return max(html_blocks, key=len)
    if candidates:
        return max(candidates, key=len)
    start = re.search(r"<!DOCTYPE\s+html|<html[\s>]", text, re.IGNORECASE)
    if start:
        end = text.lower().rfind("</html>")
        body = text[start.start(): end + len("</html>")] if end > start.start() else text[start.start():]
        return body.strip()
    return text.strip()


# ---------------------------------------------------------------- kontrol
class _HTMLChecker(HTMLParser):
    """html.parser ile belgeyi okur; kapanmayan ve yanlış kapanan etiketleri toplar."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, int]] = []
        self.errors: list[str] = []
        self.tags: set[str] = set()
        self.scripts: list[str] = []
        self.external: list[str] = []
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        attrs = dict(attrs)
        src = attrs.get("src") if tag == "script" else attrs.get("href") if tag == "link" else None
        if src and re.match(r"(https?:)?//", src):
            self.external.append(src)
        if tag == "title":
            self._in_title = True
        if tag not in VOID_TAGS:
            self.stack.append((tag, self.getpos()[0]))

    def handle_startendtag(self, tag, attrs):  # <br/>, <input ... />
        self.tags.add(tag)

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in VOID_TAGS:
            return
        line = self.getpos()[0]
        if tag not in (t for t, _ in self.stack):
            self.errors.append(f"satır {line}: açılmamış bir etiket kapatılıyor (</{tag}>)")
            return
        while self.stack:
            open_tag, open_line = self.stack.pop()
            if open_tag == tag:
                break
            if open_tag not in OPTIONAL_CLOSE:
                self.errors.append(f"satır {open_line}: <{open_tag}> kapatılmamış "
                                   f"(satır {line}'de </{tag}> geldi)")

    def handle_data(self, data):
        if self.stack and self.stack[-1][0] == "script":
            self.scripts.append(data)
        if self._in_title:
            self.title += data

    def finish(self) -> None:
        self.close()
        for tag, line in self.stack:
            if tag not in OPTIONAL_CLOSE:
                self.errors.append(f"satır {line}: <{tag}> kapatılmamış")
        self.stack = []


def parse_html(code: str) -> _HTMLChecker:
    checker = _HTMLChecker()
    try:
        checker.feed(code)
        checker.finish()
    except Exception as exc:  # html.parser çok hoşgörülüdür ama yine de
        checker.errors.append(f"html.parser okuyamadı: {exc}")
    return checker


def _endpoint_used(code: str, path: str) -> bool:
    """Yol kodda geçiyor mu. Parametresiz yol tam eşleşmeli (/api/books, /api/books/1'de
    sayılmaz); parametreli yolda sabit baş kısmın ardından '/' ve varsa sabit son kısım
    (/api/loans/<id>/return -> "/api/loans/" ve "/return") aranır."""
    prefix = endpoint_prefix(path)
    if not prefix or prefix == "/api":
        return False
    segments = path.strip("/").split("/")
    if prefix == "/" + "/".join(segments):  # parametresiz
        return bool(re.search(re.escape(prefix) + r"(?![\w/-])", code))
    tail = []
    for seg in reversed(segments):
        if re.search(r"[<{:]", seg):
            break
        tail.insert(0, seg)
    if not re.search(re.escape(prefix) + "/", code):
        return False
    return not tail or bool(re.search(re.escape("/" + "/".join(tail)) + r"(?![\w-])", code))


def used_endpoints(code: str, endpoints: list) -> list:
    """HTML/JS içinde yolu geçen endpoint'ler."""
    return [ep for ep in endpoints if _endpoint_used(code, ep["path"])]


def validate(code: str, context: Optional[dict] = None) -> Validation:
    """Üretilen arayüzü kontrol eder. Kontroller ucuzdan pahalıya sıralıdır; ilk
    sorunda durur ve modele geri söylenebilecek bir sebep döndürür."""
    if not code or not code.strip():
        return Validation(False, "boş cevap, HTML bulunamadı")
    if "<" not in code or not re.search(r"<[a-zA-Z!]", code):
        if compile_error(code) is None:
            return Validation(False, "cevap HTML değil, Python kodu gibi görünüyor; tek bir HTML dosyası gönder")
        return Validation(False, "cevapta HTML etiketi yok")

    checker = parse_html(code)
    if checker.errors:
        return Validation(False, f"geçerli HTML değil: {checker.errors[0]}")
    if not ({"html", "body"} & checker.tags):
        return Validation(False, "tam bir HTML belgesi değil (<html> ve <body> etiketleri yok)")
    if "script" not in checker.tags:
        return Validation(False, "<script> yok; backend'e istek atan JavaScript kodu gerekli")
    script = "\n".join(checker.scripts)
    if not re.search(r"\bfetch\s*\(|XMLHttpRequest", script):
        return Validation(False, "JavaScript backend'e istek atmıyor; fetch(API_BASE + path) kullan")

    endpoints = backend_endpoints(context)
    used = used_endpoints(code, endpoints)
    checkable = [ep for ep in endpoints if endpoint_prefix(ep["path"]) not in ("", "/api")]
    if checkable and not used:
        listed = ", ".join(f"{ep['method']} {ep['path']}" for ep in endpoints[:6])
        return Validation(False, f"backend endpoint'lerinin hiçbirini kullanmıyor (beklenen: {listed})")

    return Validation(True, details={
        "endpoints_used": [f"{ep['method']} {ep['path']}" for ep in used],
        "endpoints_unused": [f"{ep['method']} {ep['path']}" for ep in endpoints if ep not in used],
        "page_title": checker.title.strip(),
        "external_resources": checker.external,
        "lines": code.count("\n") + 1,
    })


# ---------------------------------------------------------------- çalıştırma
# Bir parçanın fonksiyonları bu kadar token'ı geçmez; geçerse model döngüdedir.
PART_MAX_TOKENS = 800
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
    """Görevi çalıştırır. Kontrolden geçmeyen cevapta sebebi modele söyleyip
    yeniden dener. Dönen sözlük S3-05'te TASK_RESULT mesajına dönüşür:

        {"status": "done" | "failed", "files": {"frontend/index.html": "..."},
         "endpoints_used": [...], "attempts": n, "error": "...", "summary": "..."}
    """
    contract = ((context or {}).get("plan") or {}).get("contract")
    if contract and (context or {}).get("build_mode") == "parca" and \
            context.get("frontend_style", "fonksiyon") == "fonksiyon":
        feedback = ((context.get("review") or {}).get("feedback") or
                    str(task.get("description") or "").partition("S4-07 REVISION:")[2]).strip()
        return run_page_functions(task, context, llm, contract, feedback=feedback)
    if plan_parts.incremental(context):
        return run_parts(task, context, llm)
    previous_error = None
    code = ""
    previous_code = None
    for attempt in range(1, max_attempts + 1):
        try:
            raw = _generate(llm, build_prompt(task, context, previous_error, previous_code))
        except Exception as exc:  # Ollama kapalı / zaman aşımı: tekrar denemek fayda etmez
            return {"status": "failed", "files": {}, "endpoints_used": [], "attempts": attempt,
                    "error": f"LLM çağrısı başarısız: {exc}", "summary": ""}
        code = extract_html(raw)
        check = validate(code, context)
        if check.ok:
            used = check.details["endpoints_used"]
            return {
                "status": "done",
                "files": {OUTPUT_FILE: code},
                "attempts": attempt,
                "error": "",
                "summary": f"index.html ({check.details['lines']} satır), kullanılan endpoint'ler: "
                           f"{', '.join(used) or '-'}",
                **check.details,
            }
        previous_error = check.reason
        previous_code = code if code and code.strip() else previous_code
    return {"status": "failed", "files": {OUTPUT_FILE: code} if code else {}, "endpoints_used": [],
            "attempts": max_attempts,
            "error": f"{max_attempts} denemede geçerli arayüz üretilemedi; son sebep: {previous_error}",
            "summary": ""}


def run_page_functions(task: dict, context: dict, llm: Any, contract: dict, tries_per_part: int = 3,
                       feedback: str = "") -> dict:
    """İskelet + fonksiyon yazımı (Sprint 5): sayfayı, tasarımı ve bütün istekleri sözleşmeden
    kod yazar; model her parçada yalnızca o parçanın küçük fonksiyonlarını (bir kaydı kartta
    gösterme, formu okuma, ayrıntı görünümü) yazar. Fonksiyon gerektirmeyen parça (ör. silme:
    düğmesi ve isteği iskelette) model çağrısı yapmaz. Fonksiyonlar ayrı bir <script>'te
    durduğu için bir hata sayfayı düşürmez; iskelet varsayılan görünümle çalışmaya devam eder."""
    reasons, log, known = [], [], []
    have = _backend_keys(context)
    if have:   # backend'in ekleyemediği parçanın ekranı kurulmaz (tam deneme 123805: sayfa olmayan
        # /api/loans adreslerini çağırdı, entegrasyon başarısız oldu)
        missing = [e for e in contract["endpoints"] if plan_parts.endpoint_key(e) not in have]
        if missing:
            known.append("backend'de olmadığı için ekranda yok: " +
                         ", ".join(f"{e['method']} {e['path']}" for e in missing))
            contract = {**contract, "endpoints": [e for e in contract["endpoints"] if e not in missing]}
    specs = frontend_scaffold.function_specs(contract)
    done_code, done_names = [], []
    attempts = 0
    for part in contract["parts"]:
        names = [sp["name"] for sp in specs if sp["part"] == part["id"]]
        if not names:
            log.append({"no": part["no"], "name": part["name"], "status": "iskelet", "attempts": 0})
            continue
        prompt = frontend_scaffold.prompt_part(contract, part["id"], done_names)
        if feedback:
            prompt += ("\n\nThe review of the earlier version found these problems; make sure your "
                       "functions do not have them:\n" + feedback[:2000])
        error, previous, accepted = None, None, False
        for attempt in range(1, tries_per_part + 1):
            attempts += 1
            text = prompt
            if error:
                text += ("\n\nYour previous answer:\n```javascript\n" + (previous or "")[:4000] +
                         f"\n```\nIt was rejected because: {error}\nFix ONLY this problem.")
            try:
                raw = _generate(llm, text, max_tokens=PART_MAX_TOKENS)
            except Exception as exc:  # Ollama kapalı / zaman aşımı
                error = f"LLM çağrısı başarısız: {exc}"
                break
            funcs, problem = frontend_scaffold.extract_functions(raw, names)
            if problem is None:
                check = validate(frontend_scaffold.assemble(contract, "\n\n".join(done_code + [funcs])), context)
                problem = None if check.ok else check.reason
            if problem is None:
                done_code.append(funcs)
                done_names += names
                accepted = True
                log.append({"no": part["no"], "name": part["name"], "status": "tamam", "attempts": attempt,
                            "lines": len(funcs.splitlines())})
                break
            if problem and getattr(llm, "last_truncated", False) is True:
                problem += TRUNCATED_NOTE
            reasons.append(f"{part['no']}. parça ({part['name']}), {attempt}. deneme: {problem}")
            error, previous = problem, funcs or raw
        if not accepted:
            known.append(f"{part['no']}. parça ({part['name']}) varsayılan görünümle kaldı: {error}")
            log.append({"no": part["no"], "name": part["name"], "status": "varsayılan", "attempts": tries_per_part})
    page = frontend_scaffold.assemble(contract, "\n\n".join(done_code))
    # Backend henüz yoksa (frontend onu beklemeden yazılır; yapım 13) kullanılan endpoint'ler
    # sözleşmeden sayılır: özette '-' görünüyordu, entegrasyon 9/9 çağrıyı doğrulamıştı
    check = validate(page, context if backend_endpoints(context) else {**(context or {}),
                                                                       "endpoints": contract["endpoints"]})
    if not check.ok:  # iskeletin kendisi geçmiyorsa bu bir sistem hatasıdır, gizlenmesin
        return {"status": "failed", "files": {OUTPUT_FILE: page}, "attempts": attempts, "parts": log,
                "error": f"sayfa iskeleti kontrolden geçmedi: {check.reason}", "summary": "",
                **({"attempt_errors": reasons} if reasons else {})}
    written = sum(p.get("lines", 0) for p in log)
    return {
        "status": "done", "files": {OUTPUT_FILE: page}, "attempts": max(1, attempts), "error": "",
        "parts": log, "build_mode": "parca", "frontend_style": "fonksiyon",
        **({"known_issues": known} if known else {}),
        **({"attempt_errors": reasons} if reasons else {}),
        "summary": f"index.html ({check.details['lines']} satır), kullanılan endpoint'ler: "
                   f"{', '.join(check.details['endpoints_used']) or '-'} · iskelet + fonksiyon: modelin yazdığı "
                   f"{written} satır",
        **check.details,
    }


def _backend_keys(context: dict) -> set:
    return {plan_parts.endpoint_key(ep) for ep in backend_endpoints(context)}


def _part_wanted(context: dict, upto: int) -> list:
    """Planın upto. parçaya kadarki endpoint'lerinden backend'de gerçekten olanlar (backend'in
    eksik kalan parçası için frontend'den olmayan adresi çağırması istenmez)."""
    have = _backend_keys(context)
    found = {plan_parts.endpoint_key(ep): ep for ep in backend_endpoints(context)}
    return [found[key] for key in plan_parts.planned_endpoints(context, upto=upto) if key in have]


def run_parts(task: dict, context: dict, llm: Any, tries_per_part: int = 3) -> dict:
    """Parça parça yapım (Sprint 5): sayfa her parçada bir bölüm büyür. Eklenen sayfa hemen
    kontrol edilir (geçerli HTML, script, fetch) ve o ana kadarki parçaların endpoint'lerini
    hâlâ kullanıyor mu diye bakılır. Geçmeyen parça önceki bölümleri bozmadan düzeltilir;
    düzelmezse son çalışan sayfa korunur ve parça 'bilinen sorun' olarak raporlanır."""
    parts = plan_parts.parts(context)
    total = len(parts)
    code, last_check = None, None
    reasons, log, known = [], [], []
    attempts = 0
    for part in parts:
        if not (plan_parts.part_endpoints(part) or part.get("ui")):
            continue
        wanted = _part_wanted(context, part.get("no"))
        focus = "\n".join([
            f"This page is built feature by feature. Now add feature {part.get('no')} of {total}.",
            plan_parts.part_text(part),
            *(["", "After this step the page must call these endpoints (earlier features + this one):",
               *[f"- {ep['method']} {ep['path']}" for ep in wanted]] if wanted else []),
            "Do NOT build later features yet.",
        ])
        previous_error, attempt_code, accepted = None, None, False
        for attempt in range(1, tries_per_part + 1):
            attempts += 1
            base = attempt_code if previous_error and attempt_code else code
            try:
                raw = _generate(llm, build_prompt(task, context, previous_error, base, focus=focus))
            except Exception as exc:  # Ollama kapalı / zaman aşımı
                previous_error = f"LLM çağrısı başarısız: {exc}"
                break
            new = extract_html(raw)
            check = validate(new, context)
            problem = None if check.ok else check.reason
            if problem is None:
                missing = [f"{ep['method']} {ep['path']}" for ep in wanted
                           if not used_endpoints(new, [ep])]
                if missing:
                    problem = ("sayfa şu endpoint'leri kullanmıyor: " + ", ".join(missing) +
                               ". Bu parçanın bölümünü ekle, önceki bölümleri koru")
            if problem is None:
                code, last_check, accepted = new, check, True
                log.append({"no": part.get("no"), "name": part.get("name"), "status": "tamam",
                            "attempts": attempt})
                break
            reasons.append(f"{part.get('no')}. parça ({part.get('name')}), {attempt}. deneme: {problem}")
            previous_error = problem
            attempt_code = new if new and new.strip() else attempt_code
        if not accepted:
            known.append(f"{part.get('no')}. parça ({part.get('name')}) eklenemedi: {previous_error}")
            log.append({"no": part.get("no"), "name": part.get("name"), "status": "eksik",
                        "attempts": tries_per_part})
    if code is None:
        return {"status": "failed", "files": {}, "endpoints_used": [], "attempts": attempts,
                "error": "parça parça yapımda sayfanın hiçbir parçası çalışır hale gelmedi; son sebep: "
                         + (known[-1] if known else "plan boş"),
                "attempt_errors": reasons, "parts": log, "summary": ""}
    used = last_check.details["endpoints_used"]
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
        "summary": f"index.html ({last_check.details['lines']} satır), kullanılan endpoint'ler: "
                   f"{', '.join(used) or '-'} · parça parça: {done}/{len(log)} parça",
        **last_check.details,
    }


def main(argv=None) -> int:
    """Frontend ajanını Master'a bağlamadan tek başına dener."""
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "master-agent"))
    from shared import config
    from llm_client import OllamaClient

    manual_app = ROOT / "projects" / "manual" / "backend" / "app.py"
    default_app = manual_app if manual_app.exists() else HERE / "examples" / "library_app.py"

    p = argparse.ArgumentParser(description="Frontend Agent'ı tek başına çalıştırır (S3-01).")
    p.add_argument("--model", default="qwen2.5-coder:7b",
                   help="Ollama modeli (agent_melisa: qwen2.5-coder:7b)")
    p.add_argument("--requirement", default="Online kütüphane sistemi: üyeler kitap arayıp "
                                            "ödünç alabilsin, kütüphaneci iadeleri takip etsin")
    p.add_argument("--app", default=str(default_app),
                   help="Backend ajanının ürettiği app.py (ENDPOINTS listesi buradan okunur)")
    p.add_argument("--title", default="Arayüz")
    p.add_argument("--description", default="Kitap, üye ve ödünç alma ekranları")
    p.add_argument("--api-base", default=DEFAULT_API_BASE, help="Backend adresi")
    p.add_argument("--out", default=str(ROOT / "projects" / "manual"),
                   help="Üretilen index.html'in yazılacağı proje klasörü")
    p.add_argument("--attempts", type=int, default=3)
    p.add_argument("--ollama", default=config.OLLAMA_HOST,
                   help="Ollama adresi (Tailscale ile başka makine: http://<cihaz-adı>:11434)")
    args = p.parse_args(argv)

    app_path = Path(args.app)
    if not app_path.exists():
        print(f"Backend app.py bulunamadı: {app_path}", file=sys.stderr)
        return 1
    context = {"requirement": args.requirement, "api_base": args.api_base,
               "files": {APP_FILE: app_path.read_text(encoding="utf-8")}}
    task = {"title": args.title, "description": args.description}
    llm = OllamaClient(model=args.model, base_url=args.ollama, timeout=300)
    if not llm.health_check():
        print(f"Ollama'ya ulaşılamadı ({args.ollama}). Ollama açık mı?", file=sys.stderr)
        return 1

    endpoints = backend_endpoints(context)
    print(f"Backend endpoint'leri ({len(endpoints)}): "
          + ", ".join(f"{e['method']} {e['path']}" for e in endpoints))
    print(f"{args.model} ile arayüz üretiliyor (en fazla {args.attempts} deneme)...")
    result = run(task, context, llm, max_attempts=args.attempts)
    for rel_path, content in result["files"].items():
        target = Path(args.out) / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        print(f"Yazıldı: {target}")
    if result["status"] == "done":
        print(f"Başarılı ({result['attempts']}. denemede): {result['summary']}")
        print(f"Backend'i başlatın: python3 {app_path}")
        print(f"Sonra tarayıcıda açın: {Path(args.out) / OUTPUT_FILE}")
        return 0
    print(f"Başarısız: {result['error']}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())

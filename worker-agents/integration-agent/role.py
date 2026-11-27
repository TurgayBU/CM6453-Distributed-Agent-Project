"""
Integration Agent rolü (S4-02): diğer ajanların ürettiği dosyaların birbirine
uyup uymadığını kontrol eder ve integration/report.md raporunu üretir.

Girdi : integration görevi + bağımlılık zinciriyle gelen tüm çıktılar (context["files"]):
        database/schema.sql, backend/app.py, frontend/index.html, testing/test_app.py
Çıktı : integration/report.md, neyin geçip neyin geçmediğini listeleyen rapor

Kontroller
----------
Statik (kod çalıştırılmadan):
    endpoints  frontend'in çağırdığı her endpoint backend'in ENDPOINTS listesinde var mı
    tables     backend'in SQL'de kullandığı her tablo schema.sql'de var mı
    port       frontend'in API_BASE adresindeki port backend'in dinlediği port mu
Çalışma zamanı:
    get        backend geçici bir klasörde başlatılır, her GET endpoint'i çağrılır
    tests      üretilen testler (testing/test_app.py) backend'e karşı çalıştırılır

Kontrollerin hepsi deterministiktir: uyumsuzluğu model değil kod bulur. Model yalnızca
uyumsuzluk varsa rapora "Önerilen düzeltmeler" bölümünü yazar; cevap veremezse rapor
yine üretilir.

Sonuç: her kontrol geçerse "done". Uyumsuzluk varsa "failed" olur ve error alanında somut
uyumsuzluklar yazar, ör. "frontend GET /api/authors çağırıyor, backend'de böyle bir
endpoint yok". Rapor iki durumda da gönderilir (proje klasörüne de yazılır).

Her ajan rolü aynı arayüzü sunar; S3-05'teki ajan döngüsü (task_runner.py) bunları çağırır:

    CATEGORY, OUTPUT_FILE
    build_prompt(task, context, previous_error=None) -> str
    validate(text, context) -> Validation
    run(task, context, llm, max_attempts=2) -> dict   (TASK_RESULT'a dönüşür)

Tek başına denemek için (üretilmiş bir proje klasörü üzerinde, model gerekmez):
    python3 worker-agents/integration-agent/role.py --project projects/1
"""
import argparse
import ast
import inspect
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "worker-agents" / "common"))

from codegen import extract_code  # noqa: E402

CATEGORY = "integration"
OUTPUT_FILE = "integration/report.md"
SCHEMA_FILE = "database/schema.sql"
APP_FILE = "backend/app.py"
FRONTEND_FILE = "frontend/index.html"
TEST_FILE = "testing/test_app.py"
RUN_PORT = 9000   # project_writer.py RUN_PY ve backend-agent DEFAULT_PORT ile aynı
HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
MAX_NOTES_CHARS = 3000

TABLE_RE = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"\[]?(\w+)", re.IGNORECASE)
SQL_START_RE = re.compile(r"^\s*(SELECT|INSERT|UPDATE|DELETE|CREATE|DROP|ALTER|REPLACE|WITH)\b",
                          re.IGNORECASE)
SQL_TABLE_RE = re.compile(
    r"\b(?:FROM|JOIN|INTO|UPDATE|TABLE(?:\s+IF\s+NOT\s+EXISTS)?)\s+[`\"\[]?(\w+)", re.IGNORECASE)
SQL_NOT_TABLES = {"sqlite_master", "sqlite_sequence", "sqlite_schema", "select", "values", "set"}
# Cümle değil SQL olduğunu gösteren yapı. "Update a book by ID" gibi bir endpoint açıklaması
# UPDATE ile başlıyor diye SQL sayılıp 'a' tablo sanılıyordu (tam deneme, 27 Kasım).
SQL_SHAPE_RE = re.compile(
    r"^\s*(?:SELECT\b.*\bFROM\b|INSERT\s+(?:OR\s+\w+\s+)?INTO\b|UPDATE\s+[`\"\[]?\w+[`\"\]]?\s+SET\b|"
    r"DELETE\s+FROM\b|CREATE\s+(?:TABLE|INDEX|UNIQUE|VIEW|TRIGGER)\b|DROP\s+\w+|ALTER\s+TABLE\b|"
    r"REPLACE\s+INTO\b|WITH\b.*\bSELECT\b)", re.IGNORECASE | re.DOTALL)
SCRIPT_RE = re.compile(r"<script\b[^>]*>(.*?)</script\s*>", re.IGNORECASE | re.DOTALL)
API_BASE_RE = re.compile(r"\bAPI_BASE\s*[=:]\s*([\"'`])(.*?)\1", re.DOTALL)
PARAM_SEGMENT_RE = re.compile(r"^(<[^>]*>|\{[^}]*\}|:\w+|\*)$")

STATUS_ICON = {"pass": "✅ geçti", "fail": "❌ geçmedi", "skip": "➖ atlandı"}


@dataclass
class Validation:
    ok: bool
    reason: str = ""
    details: dict = field(default_factory=dict)


@dataclass
class Check:
    """Tek bir entegrasyon kontrolünün sonucu."""
    key: str                 # endpoints | tables | port | get | tests
    kind: str                # static | runtime
    title: str
    status: str = "pass"     # pass | fail | skip
    detail: str = ""
    problems: list = field(default_factory=list)   # somut uyumsuzluklar (rapora ve error'a)
    notes: list = field(default_factory=list)      # bilgi amaçlı satırlar (hata sayılmaz)

    def fail(self, problem: str) -> None:
        self.status = "fail"
        self.problems.append(problem)


# ---------------------------------------------------------------- girdi (context)
def _files(context: Optional[dict]) -> dict:
    return (context or {}).get("files") or {}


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


def backend_endpoints(app_code: str) -> Optional[list]:
    """backend/app.py içindeki ENDPOINTS listesi [{"method", "path"}]; okunamazsa None."""
    value = _module_constant(app_code, "ENDPOINTS")
    if not isinstance(value, list):
        return None
    out = []
    for ep in value:
        if not isinstance(ep, dict):
            continue
        path = str(ep.get("path") or "").strip()
        if not path.startswith("/"):
            continue
        method = str(ep.get("method") or "GET").upper()
        out.append({"method": method, "path": path})
    return out


def segments(path: str) -> list:
    """Yolu parçalara böler; parametre parçaları (<id>, {id}, :id, *) "*" olur."""
    path = path.split("?", 1)[0].split("#", 1)[0].strip()
    parts = [p for p in path.strip("/").split("/") if p != ""]
    return ["*" if PARAM_SEGMENT_RE.match(p) or "*" in p else p for p in parts]


def paths_match(frontend_path: str, backend_path: str) -> bool:
    a, b = segments(frontend_path), segments(backend_path)
    return len(a) == len(b) and all(x == y or "*" in (x, y) for x, y in zip(a, b))


# ---------------------------------------------------------------- frontend çağrıları
def _scripts(html: str) -> str:
    blocks = SCRIPT_RE.findall(html or "")
    return "\n".join(blocks) if blocks else (html or "")


def _read_string(js: str, pos: int) -> tuple[Optional[str], int, bool]:
    """js[pos] tırnaksa string'i okur: (içerik, bittiği yer, template mi)."""
    quote = js[pos]
    i, out = pos + 1, []
    while i < len(js):
        ch = js[i]
        if ch == "\\" and i + 1 < len(js):
            out.append(js[i + 1])
            i += 2
            continue
        if ch == quote:
            return "".join(out), i + 1, quote == "`"
        if quote == "`" and ch == "$" and js.startswith("${", i):
            depth, j = 1, i + 2
            while j < len(js) and depth:
                depth += {"{": 1, "}": -1}.get(js[j], 0)
                j += 1
            out.append("*")  # ${id} -> parametre
            i = j
            continue
        if ch == "\n" and quote != "`":
            return None, i, False  # kapanmamış string
        out.append(ch)
        i += 1
    return None, i, False


_EXPR_RE = re.compile(r"[\w$.]+(?:\([^()]*\))?(?:\[[^\]]*\])?")


def _concat_tail(js: str, pos: int) -> tuple[str, int]:
    """String'den sonra gelen `+ id + "/return"` zincirini yola çevirir (değişken -> *)."""
    tail = ""
    while True:
        j = pos
        while j < len(js) and js[j] in " \t\r\n":
            j += 1
        if j >= len(js) or js[j] != "+":
            return tail, pos
        j += 1
        while j < len(js) and js[j] in " \t\r\n":
            j += 1
        if j < len(js) and js[j] in "\"'`":
            text, end, _ = _read_string(js, j)
            if text is None:
                return tail, pos
            tail += text
            pos = end
            continue
        m = _EXPR_RE.match(js, j)
        if not m:
            return tail, pos
        tail += "*"
        pos = m.end()


def _options_after(js: str, pos: int) -> tuple[Optional[str], Optional[str]]:
    """Yoldan sonra çağrı kapanana kadar olan kısmı okur: (açık metot, seçenek türü).
    fetch(url, {method: "POST"}) -> ("POST", "object"); fetch(url) -> (None, None);
    fetch(url, {headers: ...}) -> (None, "object"); fetch(url, opts) -> (None, "other")."""
    depth, i = 0, pos
    while i < len(js) and i - pos < 600:
        ch = js[i]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif ch == ";" and depth == 0:
            break
        i += 1
    segment = js[pos:i]
    m = re.search(r"\bmethod\s*:\s*[\"'`](\w+)[\"'`]", segment)
    rest = segment.strip()
    if not rest.startswith(","):
        return (m.group(1).upper() if m else None), None
    rest = rest[1:].strip()
    kind = "object" if rest.startswith("{") else ("other" if rest else None)
    return (m.group(1).upper() if m else None), kind


def _normalize_path(raw: str) -> str:
    path = raw.split("?", 1)[0].split("#", 1)[0]
    path = re.sub(r"\*+", "*", path)
    path = re.sub(r"/{2,}", "/", path)
    if len(path) > 1:
        path = path.rstrip("/")
    return path


def frontend_calls(html: str) -> list:
    """Arayüzün backend'e attığı istekler [{"method", "path"}].

    "/api" içeren her JavaScript string'i bir istek yolu sayılır. Yolun sonuna eklenen
    değişkenler (+ id, ${id}) parametre ("*") olur. Metot sırayla şuradan okunur:
    api("POST", "/api/...") gibi yardımcı çağrının ilk argümanı, fetch(..., {method: ...})
    seçenekleri; fetch'te metot yoksa GET. Metodu anlaşılamayan yol için method "?" olur
    ve yalnızca yolu karşılaştırılır."""
    js = _scripts(html)
    calls, seen = [], set()
    i = 0
    while i < len(js):
        ch = js[i]
        if ch == "/" and js.startswith("//", i) and (i == 0 or js[i - 1] != ":"):
            nl = js.find("\n", i)          # // yorum satırı
            i = len(js) if nl < 0 else nl
            continue
        if ch == "/" and js.startswith("/*", i):
            end = js.find("*/", i + 2)     # /* yorum */
            i = len(js) if end < 0 else end + 2
            continue
        if ch not in "\"'`":
            i += 1
            continue
        start = i
        text, end, _ = _read_string(js, i)
        if text is None:
            i = end + 1
            continue
        i = end
        idx = text.find("/api")
        if idx < 0 or (idx + 4 < len(text) and text[idx + 4] not in "/?*"):
            continue
        before = js[max(0, start - 120):start]
        if re.search(r"\bAPI_BASE\s*[=:]\s*$", before):
            continue  # const API_BASE = "http://localhost:9000/api" bir istek değil
        tail, end = _concat_tail(js, end)
        path = _normalize_path(text[idx:] + tail)
        if path == "/api":
            continue
        m = re.search(r"\b\w+\s*\(\s*([\"'`])(GET|POST|PUT|PATCH|DELETE)\1\s*,\s*"
                      r"(?:API_BASE\s*\+\s*)?$", before, re.IGNORECASE)
        explicit, options = _options_after(js, end)
        fetch_like = re.search(r"\bfetch\s*\(\s*(?:API_BASE\s*\+\s*)?$", before)
        if m:
            method = m.group(2).upper()
        elif explicit:
            method = explicit
        elif fetch_like and options != "other":
            method = "GET"   # fetch'in varsayılan metodu
        else:
            method = "?"     # seçenekler bir değişkende ya da çağrı tanınmadı
        key = (method, path)
        if key not in seen:
            seen.add(key)
            calls.append({"method": method, "path": path})
    # metodu bilinen bir çağrı aynı yolu zaten kapsıyorsa "?" kaydı gereksiz
    known = {c["path"] for c in calls if c["method"] != "?"}
    return [c for c in calls if c["method"] != "?" or c["path"] not in known]


# ---------------------------------------------------------------- backend analizi
def backend_tables(app_code: str) -> list:
    """Backend'in SQL string'lerinde geçen tablo adları (yazıldıkları sırayla).
    Docstring ve yorum string'leri (tek başına duran ifadeler) atlanır."""
    try:
        tree = ast.parse(app_code)
    except SyntaxError:
        return []
    docstrings = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}
    # ENDPOINTS açıklamaları gibi metin alanları SQL değildir ("Delete from the list")
    prose_keys = {"description", "summary", "title", "message", "error", "detail", "name", "label"}
    for n in ast.walk(tree):
        if isinstance(n, ast.Dict):
            for k, v in zip(n.keys, n.values):
                if isinstance(k, ast.Constant) and str(k.value).lower() in prose_keys:
                    docstrings.add(id(v))
        elif isinstance(n, ast.keyword) and n.arg and n.arg.lower() in prose_keys:
            docstrings.add(id(n.value))
    tables = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        if id(node) in docstrings or not SQL_START_RE.match(node.value) \
                or not SQL_SHAPE_RE.match(node.value):
            continue
        ctes = {c.lower() for c in re.findall(r"(?:\bWITH|,)\s+(\w+)\s+AS\s*\(", node.value, re.IGNORECASE)}
        for name in SQL_TABLE_RE.findall(node.value):
            if name.lower() in SQL_NOT_TABLES or name.isdigit() or name.lower() in ctes:
                continue
            if name.lower() not in (t.lower() for t in tables):
                tables.append(name)
    return tables


def schema_tables(schema_sql: str) -> list:
    return TABLE_RE.findall(schema_sql or "")


def _first_int(node) -> Optional[int]:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, int) \
                and not isinstance(sub.value, bool) and 0 < sub.value < 65536:
            return sub.value
    return None


def backend_port(app_code: str) -> Optional[int]:
    """Backend'in dinlediği port: HTTPServer((host, PORT), ...) çağrısından,
    o yoksa modül seviyesi PORT sabitinden. Okunamazsa None."""
    try:
        tree = ast.parse(app_code)
    except SyntaxError:
        return None
    assigned = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and isinstance(node.targets[0], ast.Name):
            assigned.setdefault(node.targets[0].id, node.value)

    def resolve(expr, depth=0):
        if isinstance(expr, ast.Name) and expr.id in assigned and depth < 3:
            return resolve(assigned[expr.id], depth + 1)
        return expr

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        if not name.endswith("Server"):
            continue
        address = resolve(node.args[0])
        if isinstance(address, ast.Tuple) and len(address.elts) == 2:
            port = _first_int(resolve(address.elts[1]))
            if port:
                return port
    if "PORT" in assigned:
        return _first_int(resolve(assigned["PORT"]))
    return None


def frontend_api_base(html: str) -> Optional[str]:
    """Arayüzdeki API_BASE değeri; yoksa fetch'teki ilk mutlak http adresinin kökü."""
    js = _scripts(html)
    m = API_BASE_RE.search(js)
    if m:
        return re.sub(r"\$\{[^}]*\}", "*", m.group(2)).strip()
    m = re.search(r"[\"'`](https?://[^/\"'`\s]+)/api", js)
    return m.group(1) if m else None


def url_port(url: str) -> Optional[int]:
    m = re.match(r"^\s*(https?)://[^/:\s]+(?::(\d+))?", url or "", re.IGNORECASE)
    if not m:
        m2 = re.search(r":(\d{2,5})(?:/|$)", url or "")
        return int(m2.group(1)) if m2 else None
    if m.group(2):
        return int(m.group(2))
    return 443 if m.group(1).lower() == "https" else 80


# ---------------------------------------------------------------- statik kontroller
def check_endpoints(context: dict) -> Check:
    check = Check("endpoints", "static", "Frontend çağrıları ↔ backend ENDPOINTS")
    files = _files(context)
    html, app = files.get(FRONTEND_FILE), files.get(APP_FILE)
    if not html or not app:
        check.status = "skip"
        check.detail = f"{FRONTEND_FILE if not html else APP_FILE} yok"
        return check
    endpoints = backend_endpoints(app)
    if endpoints is None:
        check.fail(f"{APP_FILE} içinde okunabilir bir ENDPOINTS listesi yok; "
                   "frontend çağrıları karşılaştırılamadı")
        return check
    calls = frontend_calls(html)
    if not calls:
        check.fail("frontend backend'e hiç istek atmıyor (\"/api/...\" yolu bulunamadı)")
        return check
    matched_backend = set()
    ok = 0
    for call in calls:
        same_path = [ep for ep in endpoints if paths_match(call["path"], ep["path"])]
        label = call["path"] if call["method"] == "?" else f"{call['method']} {call['path']}"
        if not same_path:
            check.fail(f"frontend {label} çağırıyor, backend'de böyle bir endpoint yok")
            continue
        if call["method"] != "?":
            same_method = [ep for ep in same_path if ep["method"] == call["method"]]
            if not same_method:
                methods = ", ".join(sorted({ep["method"] for ep in same_path}))
                check.fail(f"frontend {label} çağırıyor, backend {same_path[0]['path']} "
                           f"yolunda yalnızca {methods} kabul ediyor")
                continue
            same_path = same_method
        matched_backend.update((ep["method"], ep["path"]) for ep in same_path)
        ok += 1
    check.detail = f"{len(calls)} çağrı, {ok} tanesi backend'de karşılığını buldu"
    unused = [f"{ep['method']} {ep['path']}" for ep in endpoints
              if (ep["method"], ep["path"]) not in matched_backend]
    if unused:
        check.notes.append("Arayüzün kullanmadığı backend endpoint'leri: " + ", ".join(unused))
    return check


def check_tables(context: dict) -> Check:
    check = Check("tables", "static", "Backend tabloları ↔ schema.sql")
    files = _files(context)
    app, schema = files.get(APP_FILE), files.get(SCHEMA_FILE)
    if not app or not schema:
        check.status = "skip"
        check.detail = f"{SCHEMA_FILE if not schema else APP_FILE} yok"
        return check
    defined = schema_tables(schema)
    used = backend_tables(app)
    if not defined:
        check.fail(f"{SCHEMA_FILE} içinde CREATE TABLE yok")
        return check
    lower = {t.lower() for t in defined}
    for table in used:
        if table.lower() not in lower:
            check.fail(f"backend '{table}' tablosunu kullanıyor, schema.sql'de böyle bir tablo yok "
                       f"(şemadaki tablolar: {', '.join(defined)})")
    for problem in missing_columns(app, schema):
        check.fail(problem)
    check.detail = (f"backend'in kullandığı tablolar: {', '.join(used)}" if used
                    else "backend'in SQL'inde tablo adı bulunamadı")
    unused = [t for t in defined if t.lower() not in {u.lower() for u in used}]
    if unused:
        check.notes.append("Backend'in kullanmadığı şema tabloları: " + ", ".join(unused))
    return check


def missing_columns(app, schema):
    problems = []
    try:
        tree = ast.parse(app)
    except SyntaxError:
        return problems
    # Prepare literal queries against an in-memory schema; do not execute backend queries.
    with sqlite3.connect(':memory:') as conn:
        conn.set_authorizer(lambda action, a, b, db, src: sqlite3.SQLITE_DENY
                            if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH,
                                          sqlite3.SQLITE_PRAGMA)
                            else sqlite3.SQLITE_OK)
        schema = re.sub(r'/\*.*?\*/|--[^\n]*', '', schema, flags=re.S)
        for statement in schema.split(';'):
            if not re.match(r'^\s*CREATE\s+TABLE\b', statement, re.I) or re.search(r'\bAS\s+SELECT\b', statement, re.I):
                continue
            try:
                conn.execute(statement)
            except sqlite3.Error:
                continue
        conn.set_authorizer(None)
        docstrings = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str) or id(node) in docstrings:
                continue
            sql = node.value
            if not re.match(r'^\s*(SELECT|INSERT|UPDATE|DELETE|REPLACE|WITH)\b', sql, re.I):
                continue
            try:
                conn.execute('EXPLAIN ' + sql)
            except sqlite3.Error as exc:
                msg = str(exc)
                if ('no such column:' in msg or 'has no column named' in msg) and msg not in problems:
                    problems.append(msg)
    return [f'backend SQL/schema.sql column mismatch: {p}' for p in problems]


def check_port(context: dict) -> Check:
    check = Check("port", "static", "API_BASE ↔ backend portu")
    files = _files(context)
    html, app = files.get(FRONTEND_FILE), files.get(APP_FILE)
    if not html or not app:
        check.status = "skip"
        check.detail = f"{FRONTEND_FILE if not html else APP_FILE} yok"
        return check
    port = backend_port(app)
    base = frontend_api_base(html)
    if base is None:
        check.fail("frontend'de backend adresi (API_BASE) bulunamadı")
    elif base == "" or base.startswith("/"):
        check.fail(f"API_BASE = {base!r}: arayüz istekleri kendi adresine gider; run.py arayüzü "
                   f"dosya olarak açtığı için http://localhost:{port or RUN_PORT} olmalı")
    else:
        base_port = url_port(base)
        if port is None:
            check.status = "skip"
            check.detail = f"API_BASE = {base}; backend'in portu koddan okunamadı"
        elif base_port != port:
            check.fail(f"frontend API_BASE = {base} (port {base_port}), backend {port} portunda "
                       "dinliyor")
        else:
            check.detail = f"API_BASE = {base}, backend {port} portunda dinliyor"
    if port is not None and port != RUN_PORT:
        check.fail(f"backend {port} portunda dinliyor; run.py backend'i {RUN_PORT} portunda bekliyor")
    return check


def static_checks(context: dict) -> list:
    return [check_endpoints(context), check_tables(context), check_port(context)]


# ---------------------------------------------------------------- çalışma zamanı
# Üretilen app.py'yi __main__ olarak çalıştırır; hangi portu yazarsa yazsın sunucuyu
# bizim seçtiğimiz boş porta bağlar (backend-agent/role.py smoke_test ile aynı yöntem).
_LAUNCHER = """
import runpy, socketserver, sys
PORT = int(sys.argv[2])
_bind = socketserver.TCPServer.server_bind
def server_bind(self):
    self.server_address = ("127.0.0.1", PORT)
    _bind(self)
socketserver.TCPServer.server_bind = server_bind
sys.argv = [sys.argv[1]]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _last_line(text: str) -> str:
    lines = [ln for ln in (text or "").strip().splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def _fill_params(path: str) -> str:
    return "/" + "/".join("1" if s == "*" else s for s in segments(path))


def _write_project(tmp: Path, files: dict) -> None:
    for rel in (SCHEMA_FILE, APP_FILE, FRONTEND_FILE, TEST_FILE):
        if files.get(rel):
            dest = tmp / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(files[rel], encoding="utf-8")


def check_get_endpoints(context: dict, startup_timeout: float = 10) -> Check:
    """Birleştirilmiş backend'i başlatır ve ENDPOINTS'teki her GET endpoint'ini çağırır.
    Parametresiz yol 200 + JSON dönmeli; parametreli yolda (/api/books/1) kayıt olmayabilir,
    500'den küçük bir durum kodu ve JSON gövde yeterli."""
    check = Check("get", "runtime", "Backend çalışıyor, GET endpoint'leri cevap veriyor")
    files = _files(context)
    app = files.get(APP_FILE)
    if not app:
        check.status, check.detail = "skip", f"{APP_FILE} yok"
        return check
    endpoints = [ep for ep in (backend_endpoints(app) or []) if ep["method"] == "GET"]
    if not endpoints:
        check.status, check.detail = "skip", "ENDPOINTS içinde GET endpoint'i yok"
        return check

    # ignore_cleanup_errors: Windows'ta kapatılan süreç app.db'yi bir an kilitli tutabilir
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp)
        _write_project(tmp, files)
        backend_dir = tmp / "backend"
        port = _free_port()
        proc = subprocess.Popen([sys.executable, "-I", "-c", _LAUNCHER, str(backend_dir / "app.py"),
                                 str(port)], cwd=backend_dir, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + startup_timeout
            while True:
                if proc.poll() is not None:
                    err = _last_line(proc.stderr.read())
                    check.fail(f"backend başlatılamadı: {err or f'çıkış kodu {proc.returncode}'}")
                    return check
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                        break
                except OSError:
                    if time.monotonic() > deadline:
                        check.fail(f"backend {startup_timeout:.0f} sn içinde istek kabul etmedi")
                        return check
                    time.sleep(0.2)

            ok = 0
            for ep in endpoints:
                path = _fill_params(ep["path"])
                param = path != ep["path"]
                label = f"GET {path}" + (f" ({ep['path']})" if param else "")
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as resp:
                        status, body = resp.status, resp.read()
                except urllib.error.HTTPError as exc:
                    status, body = exc.code, exc.read()
                except (urllib.error.URLError, OSError) as exc:
                    crashed = proc.poll() is not None
                    check.fail(f"{label} cevap vermedi"
                               + (f", backend çöktü: {_last_line(proc.stderr.read())}" if crashed
                                  else f" ({exc})"))
                    if crashed:
                        break
                    continue
                try:
                    json.loads(body or b"")
                    is_json = True
                except ValueError:
                    is_json = False
                if (status != 200 and not param) or status >= 500:
                    check.fail(f"{label} {status} döndü" + ("" if param else ", 200 bekleniyordu"))
                elif not is_json:
                    check.fail(f"{label} JSON döndürmedi")
                else:
                    ok += 1
            check.detail = f"{len(endpoints)} GET endpoint'inden {ok} tanesi doğru cevap verdi"
        finally:
            proc.kill()
            proc.wait()
    return check


_RAN_RE = re.compile(r"^Ran (\d+) tests?", re.MULTILINE)
_FAILED_RE = re.compile(r"^FAILED \((.*)\)", re.MULTILINE)
_BLOCK_RE = re.compile(r"^(FAIL|ERROR): (\S+)[^\n]*\n(?:[^\n]*\n)??-{20,}\n(.*?)(?=^={20,}|^-{20,}\nRan |\Z)",
                       re.MULTILINE | re.DOTALL)


def parse_unittest_output(output: str) -> dict:
    """unittest -v çıktısından toplam, başarısız testler ve sebepleri."""
    ran = _RAN_RE.search(output or "")
    failures = []
    for kind, name, body in _BLOCK_RE.findall(output or ""):
        failures.append({"name": name, "kind": kind, "reason": _last_line(body)})
    return {"total": int(ran.group(1)) if ran else 0, "failures": failures,
            "failed_line": (_FAILED_RE.search(output or "") or [None, ""])[1]}


def test_contract_problems(app_code, test_code):
    """Find literal calls to absent endpoints and directly imported missing symbols."""
    try:
        app_tree, tests = ast.parse(app_code), ast.parse(test_code)
    except SyntaxError:
        return []  # runtime check reports the syntax error
    names = set()
    for node in app_tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update(alias.asname or alias.name.split('.')[0] for alias in node.names)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(n.id for target in targets for n in ast.walk(target) if isinstance(n, ast.Name))
    endpoints = backend_endpoints(app_code)
    problems = []
    app_aliases = {a.asname or 'app' for n in ast.walk(tests) if isinstance(n, ast.Import)
                   for a in n.names if a.name == 'app'}
    for node in ast.walk(tests):
        if isinstance(node, ast.ImportFrom) and node.module == 'app':
            for alias in node.names:
                if alias.name != '*' and alias.name not in names:
                    problems.append(f'testing missing app symbol: {alias.name}')
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) and fn.value.id in app_aliases and fn.attr not in names:
            problems.append(f'testing missing function: app.{fn.attr}')
        call_name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ''
        if endpoints is None or call_name.lower() not in ('urlopen', 'request', 'get', 'post', 'put', 'patch', 'delete', 'api'):
            continue
        # Only complete literal API paths are checked. Dynamic paths are covered at runtime.
        for arg in node.args[:2]:
            # self.base + "/api/books" is the generated agents' common HTTP idiom.
            literal = arg.right if isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Add) else arg
            if not isinstance(literal, ast.Constant) or not isinstance(literal.value, str):
                continue
            match = re.search(r'/api/[A-Za-z0-9_/-]+', literal.value)
            if not match:
                continue
            path = match.group(0)
            candidates = [ep for ep in endpoints if paths_match(path, ep['path']) or
                          (len(segments(path)) == len(segments(ep['path'])) and all(
                           a == b or PARAM_SEGMENT_RE.fullmatch(b) for a, b in zip(segments(path), segments(ep['path']))))]
            if not candidates:
                problems.append(f'testing missing endpoint: {path}; backend endpoints: ' + ', '.join(f"{ep['method']} {ep['path']}" for ep in endpoints))
                continue
            method = next((kw.value.value.upper() for kw in node.keywords if kw.arg == 'method' and
                           isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str)), None)
            if call_name.upper() in HTTP_METHODS:
                method = call_name.upper()
            if node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value in HTTP_METHODS:
                method = node.args[0].value
            if method and all(ep['method'] != method for ep in candidates):
                problems.append(f'testing wrong HTTP method: {method} {path}; backend accepts ' + ', '.join(sorted({ep['method'] for ep in candidates})))
    return list(dict.fromkeys(problems))


_CREATE_TABLES = ("import sqlite3, app\n"
                  "schema = getattr(app, 'SCHEMA', None)\n"
                  "if isinstance(schema, str) and schema.strip():\n"
                  "    with sqlite3.connect(getattr(app, 'DB', 'app.db')) as conn:\n"
                  "        conn.executescript(schema)\n")


def check_tests(context: dict, timeout: float = 60) -> Check:
    """Üretilen testleri birleştirilmiş backend'e karşı çalıştırır. Proje README'sindeki
    komutla aynı: backend klasöründe PYTHONPATH=. python -m unittest discover -s ../testing"""
    check = Check("tests", "runtime", "Üretilen testler backend'e karşı geçiyor")
    files = _files(context)
    if not files.get(APP_FILE) or not files.get(TEST_FILE):
        check.status = "skip"
        check.detail = f"{TEST_FILE if files.get(APP_FILE) else APP_FILE} yok"
        return check
    contract_problems = test_contract_problems(files[APP_FILE], files[TEST_FILE])
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp)
        _write_project(tmp, files)
        backend_dir = tmp / "backend"
        env = dict(os.environ)
        env["PYTHONPATH"] = str(backend_dir) + os.pathsep + env.get("PYTHONPATH", "")
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        # Backend tablolarını yalnızca doğrudan başlatılınca kurar; testler app'i import eder.
        # Uygulama (run.py → app.py) nasıl çalışıyorsa testler de tablolar kurulmuş çalışsın
        # (tam deneme: tablo yokken doğru backend 0/3 test geçti, suç backend'e yazıldı).
        try:
            subprocess.run([sys.executable, "-c", _CREATE_TABLES], cwd=backend_dir, env=env,
                           capture_output=True, timeout=10, stdin=subprocess.DEVNULL)
        except (subprocess.SubprocessError, OSError):
            pass
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", str(tmp / "testing"), "-v"],
                cwd=backend_dir, env=env, capture_output=True, text=True, timeout=timeout,
                stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            check.fail(f"testler {timeout:.0f} sn içinde bitmedi (kapanmayan sunucu ya da sonsuz döngü)")
            return check
    output = (proc.stderr or "") + "\n" + (proc.stdout or "")
    result = parse_unittest_output(output)
    if "_FailedTest" in output or "Failed to import test module" in output or proc.returncode >= 2:
        reason = result["failures"][0]["reason"] if result["failures"] else _last_line(output)
        check.fail(f"test dosyası çalıştırılamadı: {reason}")
        return check
    total = result["total"]
    if total == 0:
        check.fail("hiç test çalışmadı (test_* metodu bulunamadı)")
        return check
    failed = result["failures"]
    passed = total - len(failed)
    for f in failed:
        check.fail(f"test {f['name']} geçmedi: {f['reason']}" if f["reason"]
                   else f"test {f['name']} geçmedi ({f['kind']})")
    if proc.returncode != 0 and not failed:
        check.fail(f"testler başarısız bitti ({result['failed_line'] or f'çıkış kodu {proc.returncode}'})")
    check.detail = f"{total} testten {passed} tanesi geçti"
    for problem in contract_problems:
        check.fail(problem)
    return check


def runtime_checks(context: dict) -> list:
    return [check_get_endpoints(context), check_tests(context)]


def run_checks(context: dict, runtime: bool = True) -> list:
    checks = static_checks(context)
    if runtime:
        checks += runtime_checks(context)
    return checks


def mismatches(checks: list) -> list:
    return [p for c in checks for p in c.problems]


# ---------------------------------------------------------------- rapor
def build_report(checks: list, notes: str = "", model: Optional[str] = None,
                 notes_error: str = "", requirement: str = "") -> str:
    counted = [c for c in checks if c.status != "skip"]
    passed = sum(1 for c in counted if c.status == "pass")
    problems = mismatches(checks)
    lines = ["# Entegrasyon raporu", ""]
    if requirement:
        lines += [f"Gereksinim: {requirement}", ""]
    verdict = ("✅ Tüm kontroller geçti" if not problems
               else f"❌ {len(problems)} uyumsuzluk bulundu")
    lines += [f"**Sonuç:** {verdict} ({passed}/{len(counted)} kontrol geçti"
              + (f", {len(checks) - len(counted)} atlandı" if len(counted) != len(checks) else "")
              + ")", ""]
    for kind, heading in (("static", "Statik kontroller"), ("runtime", "Çalışma zamanı kontrolleri")):
        group = [c for c in checks if c.kind == kind]
        if not group:
            continue
        lines += [f"## {heading}", "", "| Kontrol | Durum | Ayrıntı |", "| --- | --- | --- |"]
        for c in group:
            lines.append(f"| {c.title} | {STATUS_ICON[c.status]} | {c.detail.replace('|', '/') or '-'} |")
        lines.append("")
    lines += ["## Uyumsuzluklar", ""]
    lines += [f"- {p}" for p in problems] if problems else ["Uyumsuzluk bulunmadı."]
    info = [n for c in checks for n in c.notes]
    if info:
        lines += ["", "## Bilgi", ""] + [f"- {n}" for n in info]
    if notes:
        lines += ["", "## Önerilen düzeltmeler" + (f" ({model})" if model else ""), "", notes.strip()]
    elif notes_error:
        lines += ["", f"> Model notları eklenemedi: {notes_error}"]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- model (düzeltme önerileri)
def _subjects(problem: str) -> list:
    """Bir uyumsuzluk satırında modelin değinmesi beklenen somut şeyler (yol, tablo, port)."""
    found = re.findall(r"/api[\w/<>{}:*.-]*", problem)
    found += re.findall(r"'(\w+)'", problem)
    found += re.findall(r"\b(test_\w+)", problem)
    found += re.findall(r"\b(\d{4,5})\b", problem)   # port numaraları
    return found


def build_prompt(task: dict, context: dict, previous_error: Optional[str] = None) -> str:
    """Modele gidecek talimat. Kontroller kod tarafından zaten yapıldı; model yalnızca
    bulunan uyumsuzlukların nasıl düzeltileceğini kısa maddelerle yazar."""
    context = context or {}
    checks = context.get("integration_checks")
    if checks is None:
        checks = static_checks(context)
    problems = mismatches(checks)
    requirement = context.get("requirement") or ""
    parts = [
        "You are the integration agent in a multi-agent software team.",
        "Other agents wrote these files: database/schema.sql, backend/app.py (Python http.server "
        "REST API with an ENDPOINTS list), frontend/index.html (calls the API with "
        "fetch(API_BASE + path)) and testing/test_app.py (unittest).",
        "",
        f"Project requirement:\n{requirement}" if requirement else "",
        "",
        "Automatic integration checks found these problems:",
        *[f"- {p}" for p in problems],
        "",
        "For each problem write one short bullet: which file must change and what exactly to change "
        "(name the endpoint path, table name or port). Do not repeat the problem text only.",
        "Rules:",
        "1. Reply in Turkish with a Markdown bullet list only, at most 8 bullets.",
        "2. Do not write whole files; a code snippet of at most 2 lines inside a bullet is fine.",
    ]
    if previous_error:
        parts += ["", f"Your previous answer was rejected because: {previous_error}",
                  "Fix this and answer again."]
    return "\n".join(p for p in parts if p is not None)


def clean_notes(raw: str) -> str:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = extract_code(text, language="markdown")
    return text.strip()


def validate(text: str, context: Optional[dict] = None) -> Validation:
    """Modelin yazdığı düzeltme önerilerini kontrol eder."""
    text = (text or "").strip()
    if not text:
        return Validation(False, "boş cevap")
    if len(text) > MAX_NOTES_CHARS:
        return Validation(False, f"cevap çok uzun ({len(text)} karakter); en fazla 8 kısa madde yaz")
    bullets = [ln for ln in text.splitlines() if re.match(r"^\s*([-*•]|\d+[.)])\s+\S", ln)]
    if not bullets:
        return Validation(False, "madde listesi yok; her öneriyi '- ' ile başlayan bir satıra yaz")
    checks = (context or {}).get("integration_checks")
    problems = mismatches(checks) if checks is not None else []
    subjects = [s for p in problems for s in _subjects(p)]
    if subjects and not any(s.lower() in text.lower() for s in subjects):
        return Validation(False, "öneriler bulunan uyumsuzluklara değinmiyor; şunlardan bahset: "
                                 + ", ".join(dict.fromkeys(subjects[:5])))
    return Validation(True, details={"bullets": len(bullets)})


def _generate(llm: Any, prompt: str) -> str:
    """Düz metin cevap istenir; istemci destekliyorsa JSON zorlaması kapatılır."""
    try:
        params = inspect.signature(llm.generate).parameters
    except (TypeError, ValueError):
        params = {}
    if "json_mode" in params:
        return llm.generate(prompt, json_mode=False)
    return llm.generate(prompt)


# ---------------------------------------------------------------- görev
def run(task: dict, context: dict, llm: Any, max_attempts: int = 2, runtime: bool = True) -> dict:
    """Görevi çalıştırır. Dönen sözlük S3-05'te TASK_RESULT mesajına dönüşür:

        {"status": "done" | "failed", "files": {"integration/report.md": "..."},
         "summary": "4/5 kontrol geçti, 2 uyumsuzluk", "error": "<somut uyumsuzluklar>",
         "checks": [...], "mismatches": [...], "attempts": n}
    """
    context = dict(context or {})
    checks = run_checks(context, runtime=runtime)
    problems = mismatches(checks)
    counted = [c for c in checks if c.status != "skip"]
    passed = sum(1 for c in counted if c.status == "pass")

    notes, notes_error, attempts = "", "", 1
    model = getattr(llm, "model", None) if llm is not None else None
    if problems and llm is not None:
        ctx = dict(context, integration_checks=checks)
        previous_error = None
        for attempt in range(1, max_attempts + 1):
            attempts = attempt
            try:
                text = clean_notes(_generate(llm, build_prompt(task, ctx, previous_error)))
            except Exception as exc:  # Ollama kapalı / zaman aşımı: rapor modelsiz yazılır
                notes_error = f"model çağrılamadı ({exc})"
                break
            check = validate(text, ctx)
            if check.ok:
                notes = text
                break
            previous_error = check.reason
            notes_error = f"{max_attempts} denemede geçerli öneri yazılamadı; son sebep: {check.reason}"
        if notes:
            notes_error = ""

    report = build_report(checks, notes=notes, model=model, notes_error=notes_error,
                          requirement=context.get("requirement") or "")
    summary = f"{passed}/{len(counted)} kontrol geçti"
    if problems:
        summary += f", {len(problems)} uyumsuzluk"
    skipped = len(checks) - len(counted)
    if skipped:
        summary += f", {skipped} atlandı"
    result = {
        "files": {OUTPUT_FILE: report},
        "summary": summary,
        "attempts": attempts,
        "checks": [asdict(c) for c in checks],
        "mismatches": problems,
        "file_collisions": context.get("file_collisions", []),
    }
    if not counted:
        return {**result, "status": "failed",
                "error": "kontrol edilecek dosya yok (önceki adımlar dosya üretmedi)"}
    if problems:
        shown = "; ".join(problems[:3])
        more = f" (+{len(problems) - 3} uyumsuzluk daha, bkz. {OUTPUT_FILE})" if len(problems) > 3 else ""
        return {**result, "status": "failed", "error": shown + more}
    return {**result, "status": "done", "error": ""}


# ---------------------------------------------------------------- komut satırı
def load_project(project: Path) -> dict:
    files = {}
    for rel in (SCHEMA_FILE, APP_FILE, FRONTEND_FILE, TEST_FILE):
        path = Path(project) / rel
        if path.is_file():
            files[rel] = path.read_text(encoding="utf-8")
    return files


def main(argv=None) -> int:
    """Integration ajanını Master'a bağlamadan, üretilmiş bir proje klasörü üzerinde dener."""
    p = argparse.ArgumentParser(description="Integration Agent'ı tek başına çalıştırır (S4-02).")
    p.add_argument("--project", default=str(ROOT / "projects" / "manual"),
                   help="Üretilmiş proje klasörü (database/, backend/, frontend/, testing/)")
    p.add_argument("--model", default=None,
                   help="Uyumsuzluk varsa düzeltme önerilerini yazacak Ollama modeli (ör. gemma3:4b)")
    p.add_argument("--ollama", default=None, help="Ollama adresi (varsayılan config.OLLAMA_HOST)")
    p.add_argument("--no-runtime", action="store_true", help="Yalnızca statik kontroller")
    args = p.parse_args(argv)

    project = Path(args.project)
    files = load_project(project)
    if not files:
        print(f"Proje dosyası bulunamadı: {project}", file=sys.stderr)
        return 1
    llm = None
    if args.model:
        sys.path.insert(0, str(ROOT))
        sys.path.insert(0, str(ROOT / "master-agent"))
        from shared import config
        from llm_client import OllamaClient
        llm = OllamaClient(model=args.model, base_url=args.ollama or config.OLLAMA_HOST, timeout=300)
        if not llm.health_check():
            print("Ollama'ya ulaşılamadı; rapor model notları olmadan yazılacak.", file=sys.stderr)
            llm = None

    print(f"Kontrol edilen dosyalar: {', '.join(sorted(files))}")
    result = run({"title": "Entegrasyon"}, {"files": files}, llm, runtime=not args.no_runtime)
    target = project / OUTPUT_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(result["files"][OUTPUT_FILE], encoding="utf-8")
    print(f"Rapor yazıldı: {target}")
    print(("Başarılı: " if result["status"] == "done" else "Uyumsuzluk var: ") + result["summary"])
    for problem in result["mismatches"]:
        print(f"  - {problem}")
    return 0 if result["status"] == "done" else 2


if __name__ == "__main__":
    sys.exit(main())

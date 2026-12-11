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
import http.client
import ast
import inspect
import json
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "worker-agents" / "common"))

import plan_parts  # noqa: E402
import importlib.util as _ilu  # noqa: E402

_scaffold_spec = _ilu.spec_from_file_location("backend_scaffold", HERE / "scaffold.py")
scaffold = _ilu.module_from_spec(_scaffold_spec)
_scaffold_spec.loader.exec_module(scaffold)
from codegen import (  # noqa: E402
    calls_builtin, compile_error, defines_method, extract_code, has_main_guard, import_check,
    non_stdlib_imports,
)

CATEGORY = "backend"
OUTPUT_FILE = "backend/app.py"
SCHEMA_FILE = "database/schema.sql"
DEFAULT_PORT = 9000
HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")

TABLE_RE = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"\[]?(\w+)", re.IGNORECASE)


SKELETON = """
import json
import sqlite3
from http.server import BaseHTTPRequestHandler, HTTPServer

DB = "app.db"
SCHEMA = \"\"\"...the schema above...\"\"\"

ENDPOINTS = [
    {"method": "GET", "path": "/api/books", "description": "List books"},
    {"method": "POST", "path": "/api/books", "description": "Create a book"},
]


def db():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    return conn


class Handler(BaseHTTPRequestHandler):
    def send_json(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):  # browser CORS preflight before POST/PUT/DELETE with JSON
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return None  # invalid JSON: the caller answers 400
        return data if isinstance(data, dict) else None

    def do_GET(self):
        parts = self.path.split("?")[0].strip("/").split("/")  # ["api", "books", "<id>"]
        try:
            ...  # check the longer path first: /api/books/<id> (len(parts) == 3, 404 if no row),
                 # then /api/books: rows = db().execute("SELECT * FROM books").fetchall()
                 # self.send_json(200, [dict(r) for r in rows])
        except sqlite3.Error as exc:
            self.send_json(500, {"error": str(exc)})

    def do_POST(self):
        data = self.read_json()
        if data is None:
            return self.send_json(400, {"error": "Invalid JSON"})
        try:
            ...  # validate required fields (400), then INSERT with ? placeholders;
                 # conn = db(); cur = conn.execute(...); conn.commit()  (same connection!)
                 # self.send_json(201, {"id": cur.lastrowid, ...})
        except (KeyError, TypeError, ValueError) as exc:  # missing or wrong field
            self.send_json(400, {"error": f"invalid field: {exc}"})
        except sqlite3.IntegrityError as exc:
            self.send_json(400, {"error": str(exc)})
        except sqlite3.Error as exc:
            self.send_json(500, {"error": str(exc)})

    # do_PUT and do_DELETE follow the same pattern as do_POST: conn = db();
    # cur = conn.execute(...); conn.commit() on ONE connection (db().commit() opens a new one
    # and the change is lost)


if __name__ == "__main__":
    db().executescript(SCHEMA)
    HTTPServer(("0.0.0.0", %d), Handler).serve_forever()
""" % DEFAULT_PORT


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


def build_prompt(task: dict, context: dict, previous_error: Optional[str] = None,
                 previous_code: Optional[str] = None, focus: Optional[str] = None) -> str:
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
        *plan_parts.spec_block(context, CATEGORY),
    ]
    if schema:
        parts += [
            "The database agent already designed this SQLite schema. Use it as is:",
            "```sql", schema.strip(), "```",
            f"Tables: {', '.join(tables)}" if tables else "",
            (f"Write endpoints for EVERY table above ({', '.join(tables)}): at least "
             "GET /api/<table> (list) and POST /api/<table> (create), plus GET/PUT/DELETE "
             "/api/<table>/<id> where it makes sense. The frontend will call all of them."
             if tables and not focus else ""),
            "",
        ]
    parts += [
        "Rules:",
        "1. One Python 3 file. Use ONLY the standard library (http.server, sqlite3, json, urllib). "
        "Do NOT use Flask, FastAPI, Django or any package that needs pip install.",
        "2. Store data in a SQLite file named app.db. At startup create the tables: keep the schema "
        "in a SCHEMA string constant and run it with conn.executescript(SCHEMA). "
        "cursor.execute() runs only ONE statement, so never use it for the schema.",
        "3. Write a class that extends http.server.BaseHTTPRequestHandler with do_GET, do_POST, "
        "do_PUT and do_DELETE methods that route self.path to your functions. Do NOT use "
        "SimpleHTTPRequestHandler: it serves files, not your API.",
        "4. Provide JSON REST endpoints under /api/ that cover the task: list, create and update "
        "the main records. Read request data from the JSON body "
        "(self.rfile.read(int(self.headers['Content-Length']))), never with input(). "
        "Every response is JSON with a correct HTTP status code and an "
        "Access-Control-Allow-Origin: * header. GET on a list path returns 200 and a JSON list.",
        "5. Define a module-level list named ENDPOINTS describing every endpoint, for example:",
        'ENDPOINTS = [{"method": "GET", "path": "/api/books", "description": "List books"}]',
        "   Write one concrete path per resource (GET /api/products, GET /api/cart, ...). "
        "Do NOT write generic paths such as /api/<table> or /api/{resource}, and never take a "
        "table name from the URL: that is SQL injection. Only an id may be a path parameter "
        "(/api/products/<id>).",
        "6. Importing the file must NOT start the server. Create the tables and start "
        f'http.server.HTTPServer(("0.0.0.0", {DEFAULT_PORT}), Handler) only inside '
        'if __name__ == "__main__":.',
        "7. Reply with exactly one ```python code block and nothing else.",
    ]
    if focus:
        # Parça parça yapım: bu adımda yalnızca bir parça; önceki parçalar çalışıyor
        parts += ["", focus]
        if previous_code and not previous_error:
            parts += ["", "Current code (the earlier features are finished and tested):",
                      "```python", previous_code.strip()[:16000], "```",
                      "Add ONLY the new feature to this code. Keep every existing endpoint, "
                      "ENDPOINTS entry and function exactly as it is; add the new endpoints to "
                      "ENDPOINTS and route them in the do_* methods. Send the complete file."]
            return "\n".join(p for p in parts if p is not None)
    skeleton = SKELETON.strip()
    if focus:
        # Parça modunda iskeletteki örnek (books) yerine bu adımın endpoint'leri: model örneği
        # kopyalayıp 3 denemede de GET /api/books yazdı (tam deneme, katmanlı plan 1. tur)
        wanted = plan_parts.planned_endpoints(context, upto=_focus_no(focus))
        if wanted:
            lines = ",\n".join(f'    {{"method": "{m}", "path": "{p}", "description": "..."}}' for m, p in wanted)
            skeleton = re.sub(r"ENDPOINTS = \[.*?\n\]", "ENDPOINTS = [\n" + lines + ",\n]", skeleton,
                              count=1, flags=re.S)
            res = wanted[0][1].split("/")[2]
            skeleton = skeleton.replace("books", res)
    parts += ["", "Start from this skeleton and complete it:", "```python", skeleton, "```"]
    revision_files = context.get("revision_files") or {}
    if isinstance(revision_files, dict) and revision_files:
        parts += ["", "Previous files to revise (preserve valid behavior):"]
        for path, content in revision_files.items():
            if isinstance(content, str):
                parts += [str(path), content[:12000]]
        parts += ["Return the complete corrected file, not a diff."]
    if previous_error and previous_code:
        # Hedefli düzeltme: model 250 satırlık dosyayı her denemede sıfırdan yazınca bir
        # hatayı düzeltirken başka yeri bozuyordu (tam deneme: 3 denemede de farklı 404'ler)
        parts += ["", "Your previous code:", "```python", previous_code.strip()[:16000], "```",
                  f"It was rejected because: {previous_error}",
                  "Fix ONLY this problem. Keep everything else in the code exactly as it is "
                  "and send the complete corrected file."]
    elif previous_error:
        parts += ["", f"Your previous answer was rejected because: {previous_error}",
                  "Fix this problem and send the complete file again."]
    return "\n".join(p for p in parts if p is not None)


OPTIONS_METHOD = '''def do_OPTIONS(self):  # tarayıcının CORS ön kontrolü (POST/PUT/DELETE + JSON)
    self.send_response(204)
    self.send_header("Access-Control-Allow-Origin", "*")
    self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
    self.send_header("Access-Control-Allow-Headers", "Content-Type")
    self.end_headers()
'''
HANDLER_CLASS = re.compile(r"^class\s+\w+\s*\([^)]*BaseHTTPRequestHandler[^)]*\)\s*:\s*$", re.M)


def ensure_cors(code: str) -> str:
    """Tarayıcı JSON gönderen POST/PUT/DELETE'ten önce OPTIONS (CORS ön kontrolü) yollar;
    handler'da do_OPTIONS yoksa sunucu 501 döner, tarayıcı isteği hiç göndermez ve sayfa
    'Not eklenirken hata oluştu' der (Turgay'ın açtığı not uygulaması). Python testleri ön
    kontrol yapmadığı için bu hiç yakalanmıyordu. Model unutursa kod buraya kendisi ekler."""
    if not code or "do_OPTIONS" in code:
        return code
    m = HANDLER_CLASS.search(code)
    if not m:
        return code
    rest = code[m.end():].lstrip("\n")
    indent = re.match(r"[ \t]*", rest).group(0) or "    "
    method = "".join(indent + line if line.strip() else line
                     for line in OPTIONS_METHOD.splitlines(keepends=True))
    patched = code[:m.end()] + "\n" + method + "\n" + rest
    return patched if compile_error(patched) is None else code


NO_BODY_204 = re.compile(r"(\b\w+\(\s*)204(\s*,)")


def browser_fixes(code: str) -> str:
    """Tarayıcıda çalışması için iki düzeltme (Turgay'ın açtığı not uygulaması, gerçek
    tarayıcıyla denendi):
    - do_OPTIONS yoksa eklenir (CORS ön kontrolü, bkz. ensure_cors);
    - gövdeli 204 cevabı (send_json(204, {})) 200 olur: 204'ün gövdesi olmaz, tarayıcıda
      res.json() hata verir, sayfa silmeden sonra listeyi yenilemez (not silinir ama
      ekranda kalır). send_response(204) (gövdesiz) olduğu gibi kalır."""
    if not code:
        return code
    patched = NO_BODY_204.sub(r"\g<1>200\2", ensure_cors(code))
    return patched if compile_error(patched) is None else ensure_cors(code)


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


# Üretilen app.py'yi __main__ olarak çalıştırır, ama hangi portu yazarsa yazsın
# sunucuyu bizim seçtiğimiz boş porta bağlar (9000 doluysa da test çalışsın diye).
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


MISSING_ID = "999999"
ID_PATH = re.compile(r"^(/api/[^<>{}:]+?)/(?:<[^/>]+>|\{[^/}]+\}|:[^/]+)$")


def _request(port: int, method: str, path: str, body: Optional[bytes] = None):
    """(durum, gövde) ya da sunucu cevap vermeden bağlantıyı kapattıysa None."""
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, OSError, http.client.HTTPException):
        return None


def _advice(detail: str) -> str:
    """500'ün gerçek sebebine göre modele somut öneri (tam deneme 153207: 'conn.fetchone',
    'datetime tanımlı değil' hatalarına hep 'olmayan sütun' denmişti, model üç kez aynı hatayı yaptı)."""
    d = detail or ""
    if "sqlite3.Connection" in d and "attribute" in d:
        return ("conn bir bağlantıdır, imleç değil: cur = conn.execute(sql, params) yaz, sonra "
                "cur.lastrowid / cur.rowcount / cur.fetchone() / cur.fetchall() kullan")
    # proje 10: 'datetime tanımlı değil' -> öneri 'import datetime' idi; model onu yazınca
    # datetime.now() bu kez "module 'datetime' has no attribute 'now'" verdi ve parça düştü
    if "'datetime'" in d and ("is not defined" in d or "has no attribute" in d):
        return ("tarih için: from datetime import datetime yaz (fonksiyonun içinde), sonra "
                "datetime.now(); ya da hazır now() fonksiyonunu kullan. created_at'i INSERT'e koyma, "
                "veritabanı doldurur")
    m = re.search(r"name '(\w+)' is not defined", d)
    if m:
        return (f"{m.group(1)} tanımlı değil: modül ise fonksiyonun İÇİNDE import et "
                f"(ör. import {m.group(1)}); değişkense önce tanımla")
    if "no such column" in d or "has no column" in d or "no such table" in d:
        return "tabloda olmayan bir sütun/tablo kullanıyor; yalnızca şemadaki sütunları kullan"
    if "has no attribute" in d:
        return "olmayan bir özelliği kullanıyor (hata metnine bak); yalnızca bilinen API'leri kullan"
    return "kod çöküyor; hata metnine göre düzelt, yalnızca şemadaki sütunları kullan"


def _detail(got) -> str:
    """500 cevabındaki 'detail' (iskelet yakalanan hatayı yazar: hangi fonksiyon, hangi hata).
    Modele 'çöküyor' yerine gerçek sebebi söyleyebilmek için."""
    try:
        data = json.loads(got[1] or b"{}") or {}
        detail = data.get("detail") or (data.get("error") if data.get("error") not in (None, "Server error") else None)
    except (ValueError, TypeError, AttributeError, IndexError):
        return ""
    return f" (hata: {str(detail)[:200]})" if detail else ""


def _check_routes(port: int, endpoints: list, proc) -> Optional[str]:
    """Modellerin sık yaptığı iki hatayı gerçek isteklerle yakalar:
    - GET /api/books/<id> önce /api/books'a eşleşip tek kayıt yerine liste döndürüyor
      (olmayan id için 404 beklenir);
    - POST/PUT eksik alanlı gövdede ({}) KeyError ile çöküp cevap vermeden kapanıyor
      (400 beklenir; 500 de kabul edilmez)."""
    def crashed(what):
        if proc.poll() is not None:
            return f"{what} isteğinde sunucu çöktü: {_last_line(proc.stderr.read())}"
        return None

    # Liste ?q= ile de cevap vermeli: arama yoksa parametre yok sayılır (200), varsa SQL'i kayıt
    # olmadan da çalışmalı. Proje 9 (spor salonu): "... ORDER BY id DESC WHERE name LIKE ?" -> 500;
    # arama testi kayıt eklemeyi beklediği için hata ancak integration'da görüldü.
    for ep in endpoints:
        method, path = str(ep.get("method", "")).upper(), str(ep.get("path", ""))
        if method != "GET" or re.search(r"[<{:]", path):
            continue
        url = f"{path}?q=zq"
        got = _request(port, "GET", url)
        if got is None:
            return crashed(f"GET {url}") or f"GET {url} isteğine cevap gelmedi"
        status, body = got
        if status >= 500:
            try:
                detail = (json.loads(body or b"{}") or {}).get("detail", "")
            except ValueError:
                detail = ""
            return (f"GET {url} {status} döndü (hata: {detail}): arama parametresi (query['q']) "
                    "verildiğinde liste çöküyor. SQL'i parça parça kur: SELECT ... FROM tablo, varsa "
                    "WHERE ... LIKE ?, en sonda ORDER BY id DESC")

    for ep in endpoints:
        method, path = str(ep.get("method", "")).upper(), str(ep.get("path", ""))
        m = ID_PATH.match(path)
        if method != "GET" or not m:
            continue
        url = f"{m.group(1)}/{MISSING_ID}"
        got = _request(port, "GET", url)
        if got is None:
            return crashed(f"GET {url}") or (
                f"GET {url} isteğine cevap gelmedi: do_GET içinde yakalanmayan hata var")
        status, body = got
        if status == 200:
            try:
                is_list = isinstance(json.loads(body or b"null"), list)
            except ValueError:
                is_list = False
            if is_list:
                return (f"GET {path} tek kayıt yerine liste döndürdü ({url} için): do_GET'te "
                        f"önce {m.group(1)}/<id> yolunu (path parçası sayısıyla) kontrol et, "
                        f"sonra {m.group(1)} listesini")
            return f"GET {url} olmayan kayıt için 200 döndü; 404 ve JSON hata dönmeli"

    for ep in endpoints:
        method, path = str(ep.get("method", "")).upper(), str(ep.get("path", ""))
        if method not in ("POST", "PUT"):
            continue
        m = ID_PATH.match(path)
        if re.search(r"[<{:]", path) and not m:
            continue  # iç içe yollar (ör. /api/books/<id>/loans) denenmez
        url = f"{m.group(1)}/{MISSING_ID}" if m else path
        got = _request(port, method, url, b"{}")
        if got is None:
            return crashed(f"{method} {url} ({{}} gövdeyle)") or (
                f"{method} {path} eksik alanlı istekte ({{}}) cevap vermeden kapandı: KeyError/"
                "TypeError yakalanmıyor; zorunlu alanları kontrol edip 400 ve JSON hata dön")
        if got[0] == 501:
            return (f"ENDPOINTS'te {method} {path} var ama do_{method} yazılmamış (501 Not "
                    f"Implemented): ya do_{method} ekle ya da ENDPOINTS'ten çıkar")
        if got[0] >= 500:
            return (f"{method} {path} eksik alanlı istekte ({{}}) {got[0]} döndü{_detail(got)}; zorunlu alan "
                    "eksikse 400 ve JSON hata dönmeli")
    return None


SAMPLE = {"INTEGER": 1, "INT": 1, "REAL": 1.5, "NUMERIC": 1, "BOOLEAN": True}


def _sample_body(code: str, table: str, refs: Optional[dict] = None,
                 variant: int = 0) -> Optional[dict]:
    """Koddaki SCHEMA'dan tablonun sütunları için geçerli görünen bir gövde (id, created_at ve
    başka tabloya bağlanan *_id sütunları olan tablolar için None: geçerli kayıt kurulamaz).
    variant > 0: metin değerleri farklı olur (deneme1@example.com); aynı tabloya ikinci kayıt
    UNIQUE sütunlara takılmasın."""
    m = re.search(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`\[]?" + re.escape(table) +
                  r"[\"`\]]?\s*\((.*?)\)\s*;", code, flags=re.I | re.S)
    if not m:
        return None
    declared, limits = {}, {}
    lim = re.search(r"^FIELD_LIMITS = (\{.*\})$", code, flags=re.M)
    if lim:   # sözleşmedeki en fazla uzunluklar (tam deneme 20261202-125901: "time" en fazla 10 karakter,
        try:   # örnek 19 karakterlik tarih-saat gönderdi; doğru backend 3 kez reddedildi)
            limits = (json.loads(lim.group(1)) or {}).get(table) or {}
        except ValueError:
            limits = {}
    t = re.search(r"^FIELD_TYPES = (\{.*\})$", code, flags=re.M)
    if t:   # iskeletin yazdığı sözleşme türleri (tam deneme 113519: tablo "return_date TEXT", sözleşme
        try:  # DATETIME; tarihsiz saat gönderildi ve doğru backend 3 kez reddedildi)
            declared = (json.loads(t.group(1)) or {}).get(table) or {}
        except ValueError:
            declared = {}
    body, items, depth, cur = {}, [], 0, ""
    for ch in m.group(1):  # üst düzey virgüllerden böl (CHECK (...) içindekiler hariç)
        depth += (ch == "(") - (ch == ")")
        if ch == "," and depth == 0:
            items.append(cur)
            cur = ""
        else:
            cur += ch
    items.append(cur)
    for line in items:
        parts = line.strip().split()
        if len(parts) < 2 or parts[0].upper() in ("FOREIGN", "PRIMARY", "UNIQUE", "CHECK", "CONSTRAINT"):
            continue
        name, kind = parts[0].strip('"`[]'), parts[1].upper().split("(")[0]
        kind = str(declared.get(name) or kind).upper()
        if name.lower() in ("id", "created_at", "updated_at") or "PRIMARY" in line.upper():
            continue
        if name.lower().endswith("_id"):
            if refs and refs.get(name) is not None:
                body[name] = refs[name]
                continue
            return None
        low = name.lower()
        if kind in ("DATETIME", "TIMESTAMP"):   # tür addan önce (tam deneme 192241: return_date DATETIME
            body[name] = "2026-01-31 10:00:00"   # iken yalnızca tarih gönderildi, doğru backend reddetti)
        elif kind == "DATE":
            body[name] = "2026-01-31"
        elif kind in SAMPLE:
            body[name] = SAMPLE[kind]
        elif "time" in low or low.endswith("_at"):
            body[name] = "2026-01-31 10:00:00"
        elif "date" in low or "day" in low:
            body[name] = "2026-01-31"
        elif "mail" in low:
            body[name] = f"deneme{variant or ''}@example.com"
        else:
            body[name] = "Deneme çğış" + (f" {variant}" if variant else "")  # Türkçe harf: isascii() gibi uydurma kontroller yakalansın
        limit = limits.get(name)
        if isinstance(body.get(name), str) and isinstance(limit, int) and len(body[name]) > limit:
            short = {"time": "10:00", "date": "2026-01-31"}
            body[name] = next((v for k, v in short.items() if k in low and len(v) <= limit), body[name][:limit])
    return body or None


def _ref_ids(port: int, code: str, table: str, posts: set) -> dict:
    """Tablonun *_id sütunları için bağlandığı tabloda birer kayıt oluşturur: {book_id: 3}.
    Ödünç gibi başka tablolara bağlı tablolar da canlı denensin (tam deneme 162326: ödünç
    ve iade hiç denenmedi, iade sayıya .strip() uyguladığı için her çağrıda 500 verecekti)."""
    m = re.search(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`\[]?" + re.escape(table) +
                  r"[\"`\]]?\s*\((.*?)\)\s*;", code, flags=re.I | re.S)
    refs = {}
    for name in re.findall(r"(\w+_id)\b", m.group(1) if m else ""):
        stem = name[:-3]
        target = next((p for p in sorted(posts) if p.rstrip("/").split("/")[-1] in (stem + "s", stem + "es", stem)),
                      None)
        if target is None and not any(t.startswith(stem) for t in re.findall(
                r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`\[]?(\w+)", code, flags=re.I)):
            refs[name] = 1   # bağlanacak tablo planda yok (borrower_id): düz sayı alanı gibi denenir
            continue
        # variant=1: bağlantı için eklenen kayıt, tablonun kendi denemesiyle çakışmasın (inceleme
        # demosu 20261202: aynı e-postayla ikinci üye; UNIQUE'de 400 döndüren DOĞRU backend reddedildi)
        body = _sample_body(code, target.rstrip("/").split("/")[-1], variant=1) if target else None
        got = _request(port, "POST", target, json.dumps(body).encode()) if body else None
        try:
            refs[name] = json.loads(got[1] or b"{}").get("id") if got and got[0] < 300 else None
        except (ValueError, AttributeError):
            refs[name] = None
    return refs


def _rows(value):
    """Liste cevabındaki kayıtlar: düz dizi ya da sözleşmenin sarmalayıcısı ({"count": n, "books": [...]})."""
    if isinstance(value, dict):
        lists = [v for v in value.values() if isinstance(v, list)]
        return lists[0] if len(lists) == 1 else []
    return value


def _check_roundtrip(port: int, code: str, endpoints: list) -> Optional[str]:
    """Eklenen kayıt listede görünüyor mu? Tam denemede (belge setiyle ilk tur) POST 201 döndü
    ama liste boş kaldı: kayıt bir bağlantıyla eklenip commit başka bir bağlantıda yapılmıştı
    (db().execute(...); db().commit()). Tarayıcıda 'not ekledim, görünmüyor' demekti."""
    posts = {ep["path"] for ep in endpoints if str(ep.get("method", "")).upper() == "POST"
             and not re.search(r"[<{:]", str(ep.get("path", "")))}
    lists = {ep["path"] for ep in endpoints if str(ep.get("method", "")).upper() == "GET"}
    for path in sorted(posts & lists):
        table = path.rstrip("/").split("/")[-1]
        body = _sample_body(code, table)
        if body is None and re.search(r"\w+_id\b", code):
            body = _sample_body(code, table, _ref_ids(port, code, table, posts))
        if body is None:
            continue
        before = _request(port, "GET", path)
        got = _request(port, "POST", path, json.dumps(body).encode())
        after = _request(port, "GET", path)
        if got and got[0] >= 500:
            return (f"POST {path} geçerli bir kayıtla ({json.dumps(body, ensure_ascii=False)}) {got[0]} "
                    f"döndü{_detail(got)}: {_advice(_detail(got))}")
        if got and got[0] == 400 and any(isinstance(v, str) for v in body.values()):
            try:
                said = (json.loads(got[1] or b"{}") or {}).get("error")
            except (ValueError, AttributeError):
                said = None
            return (f"POST {path} geçerli bir kayıtla ({json.dumps(body, ensure_ascii=False)}) 400 döndü"
                    + (f" (\"{said}\")" if said else "") +
                    ": geçerli veriyi reddediyor. Bu gövde belgelerdeki kurallara uyuyor; denetimi buna göre "
                    "düzelt (ör. Türkçe harfli metni reddetme, gerekmeyen alan isteme, tarih YYYY-MM-DD, "
                    "tarih-saat YYYY-MM-DD HH:MM:SS)")
        if not (before and got and after) or not (200 <= got[0] < 300):
            continue  # geçerli gövde kurulamadı (ör. ek kural): bu kontrol karar vermez
        try:
            created = json.loads(got[1] or b"null")
        except ValueError:
            created = None
        if not (isinstance(created, dict) and created.get("id") is not None):
            # tam deneme 162326: INSERT'ten sonra cur.fetchone() → None; 201 ama gövde boş,
            # testlerin create_ yardımcısı ve sayfa kaydın id'sini alamıyordu
            return (f"POST {path} {got[0]} döndü ama oluşturulan kaydı döndürmüyor (gövde: "
                    f"{json.dumps(created, ensure_ascii=False)[:80]}). INSERT satır döndürmez: "
                    "cur = conn.execute(INSERT ...); sonra conn.execute(\"SELECT ... WHERE id = ?\", "
                    "(cur.lastrowid,)).fetchone() ile kaydı al ve row_to_dict ile döndür")
        try:
            n_before, n_after = len(_rows(json.loads(before[1] or b"[]"))), len(_rows(json.loads(after[1] or b"[]")))
        except (ValueError, TypeError):
            continue
        if n_after <= n_before:
            return (f"POST {path} {got[0]} döndü ama kayıt GET {path} listesinde yok: INSERT ile commit "
                    "aynı bağlantıda yapılmalı (conn = db(); cur = conn.execute(...); conn.commit()). "
                    "db().execute(...) ve db().commit() iki ayrı bağlantıdır, kayıt kaybolur")
        # güncelleme: aynı geçerli gövdeyle PUT çökmemeli (tam deneme 162326: iade sayıya .strip())
        puts = [ep["path"] for ep in endpoints if str(ep.get("method", "")).upper() in ("PUT", "PATCH")
                and ID_PATH.match(str(ep.get("path", ""))) and ID_PATH.match(ep["path"]).group(1) == path]
        if puts and isinstance(created.get("id"), int):
            upd = _request(port, "PUT", f"{path}/{created['id']}", json.dumps(body).encode())
            if upd and upd[0] >= 500:
                return (f"PUT {path}/<id> geçerli bir gövdeyle ({json.dumps(body, ensure_ascii=False)}) "
                        f"{upd[0]} döndü{_detail(upd)}: {_advice(_detail(upd))}")
        # silme: aynı hata DELETE'te de (tam deneme: 200 döndü, not listede kaldı)
        deletes = [ep["path"] for ep in endpoints if str(ep.get("method", "")).upper() == "DELETE"
                   and ID_PATH.match(str(ep.get("path", ""))) and ID_PATH.match(ep["path"]).group(1) == path]
        try:
            new_id = (json.loads(got[1] or b"{}") or {}).get("id")
        except (ValueError, AttributeError):
            new_id = None
        if deletes and isinstance(new_id, int):
            gone = _request(port, "DELETE", f"{path}/{new_id}")
            final = _request(port, "GET", path)
            if gone and gone[0] == 404:   # tam deneme 113519: önce silip sonra sayıyor, var olanda 404
                return (f"DELETE {path}/<id> VAR OLAN bir kayıtta 404 döndü: kayıt var mı diye silmeden ÖNCE bak "
                        "ya da cur = conn.execute(\"DELETE ...\"); if cur.rowcount == 0: return fail(404, ...)")
            if gone and gone[0] >= 500:   # tam deneme 192241: conn.rowcount, her silme 500
                return (f"DELETE {path}/<id> var olan bir kayıtta {gone[0]} döndü{_detail(gone)}: "
                        f"{_advice(_detail(gone))}")
            missing = _request(port, "DELETE", f"{path}/999999")
            if missing and missing[0] >= 500:
                return (f"DELETE {path}/999999 (olmayan kayıt) {missing[0]} döndü{_detail(missing)}; 404 "
                        f"olmalı: {_advice(_detail(missing))}")
            if gone and final and 200 <= gone[0] < 300:
                try:
                    ids = [r.get("id") for r in json.loads(final[1] or b"[]") if isinstance(r, dict)]
                except (ValueError, TypeError):
                    continue
                if new_id in ids:
                    return (f"DELETE {path}/{new_id} {gone[0]} döndü ama kayıt GET {path} listesinde hâlâ var: "
                            "DELETE ile commit aynı bağlantıda yapılmalı (conn = db(); cur = conn.execute(...); "
                            "conn.commit()). db().execute(...) ve db().commit() iki ayrı bağlantıdır")
    return None


def _check_unknown_paths(port: int) -> Optional[str]:
    """Tarayıcı backend adresini açınca "/" ve "/favicon.ico" ister. Tam denemede do_GET
    parts[1]'e bakıp IndexError ile çöktü; her istekte terminale traceback düştü ve sayfa
    cevap alamadı. Bilinmeyen yol 404 (JSON) dönmeli, çökmemeli."""
    for path in ("/", "/favicon.ico", "/api/__yok__"):
        got = _request(port, "GET", path)
        if got is None:
            return (f"GET {path} isteğine cevap gelmedi: do_GET bilinmeyen yolda çöküyor "
                    "(ör. parts[1] IndexError). Yolu len(parts) ile kontrol et; tanımadığın her "
                    "yol için 404 ve JSON hata dön")
        if got[0] >= 500:
            return f"GET {path} {got[0]} döndü; bilinmeyen yol için 404 ve JSON hata dönmeli"
    return None


def _check_cors(port: int, path: str) -> Optional[str]:
    """Tarayıcı gibi CORS ön kontrolü (OPTIONS) yapar; sayfa ancak buna 2xx ve
    Access-Control-Allow-Origin dönen backend'e JSON gönderebilir."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("OPTIONS", path, headers={"Origin": "null", "Access-Control-Request-Method": "POST",
                                               "Access-Control-Request-Headers": "content-type"})
        resp = conn.getresponse()
        resp.read()
        status, origin = resp.status, resp.getheader("Access-Control-Allow-Origin")
    except (OSError, http.client.HTTPException):
        return None  # cevap gelmeyen istekler zaten ayrıca yakalanır
    finally:
        conn.close()
    if status >= 300 or not origin:
        return (f"OPTIONS {path} (tarayıcının CORS ön kontrolü) {status} döndü"
                + ("" if origin else ", Access-Control-Allow-Origin yok")
                + ": tarayıcı POST/PUT/DELETE isteklerini göndermez. do_OPTIONS ekle: 204, "
                  "Access-Control-Allow-Origin: *, Access-Control-Allow-Methods ve "
                  "Access-Control-Allow-Headers: Content-Type")
    return None


def smoke_test(code: str, endpoints: list, startup_timeout: float = 10) -> Optional[str]:
    """Sunucuyu boş bir klasörde gerçekten başlatır ve parametresiz GET
    endpoint'lerine istek atar. Sorun yoksa None, varsa modele söylenecek sebep."""
    list_paths = [ep["path"] for ep in endpoints
                  if str(ep.get("method", "")).upper() == "GET"
                  and not re.search(r"[<{:]", ep["path"])]
    if not list_paths:
        generic = [ep["path"] for ep in endpoints if re.match(r"^/api/[<{:]", str(ep.get("path", "")))]
        if generic:
            return (f"ENDPOINTS'te genel yol var ({generic[0]}): tablo adını URL'den alma. Her "
                    "kaynak için ayrı, somut yollar yaz: GET /api/products, POST /api/products, "
                    "PUT /api/products/<id> (yalnızca id parametre olabilir)")
        return "ENDPOINTS içinde parametresiz bir GET endpoint'i yok (ör. GET /api/books)"

    # Windows'ta venv'in python.exe'si gerçek yorumlayıcıyı alt süreç olarak başlatır;
    # kill() sonrası o süreç app.db'yi bir an daha açık tutabilir ve klasör silinemez
    # (WinError 32). Silinemeyen geçici klasör sonucu etkilemesin.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        app = Path(tmp) / "app.py"
        app.write_text(code, encoding="utf-8")
        port = _free_port()
        proc = subprocess.Popen([sys.executable, "-I", "-c", _LAUNCHER, str(app), str(port)],
                                cwd=tmp, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + startup_timeout
            while True:
                if proc.poll() is not None:
                    err = _last_line(proc.stderr.read())
                    if err or proc.returncode:
                        return f"sunucu başlarken çöktü: {err or f'çıkış kodu {proc.returncode}'}"
                    return ("program sunucu başlatmadan bitti; __main__ bloğunda "
                            "HTTPServer(...).serve_forever() çağrılmalı")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                        break
                except OSError:
                    if time.monotonic() > deadline:
                        return (f"sunucu {startup_timeout:.0f} sn içinde istek kabul etmedi; "
                                "HTTPServer(...).serve_forever() __main__ bloğunda çağrılmalı")
                    time.sleep(0.2)

            for path in list_paths:
                url = f"http://127.0.0.1:{port}{path}"
                try:
                    with urllib.request.urlopen(url, timeout=5) as resp:
                        status, body = resp.status, resp.read()
                except urllib.error.HTTPError as exc:
                    status, body = exc.code, exc.read()
                except (urllib.error.URLError, OSError) as exc:
                    if proc.poll() is not None:
                        return f"GET {path} isteğinde sunucu çöktü: {_last_line(proc.stderr.read())}"
                    return (f"GET {path} isteğine cevap gelmedi ({exc}); do_GET içinde hata olabilir, "
                            "her istekte send_response + JSON gövde yazılmalı")
                if status != 200:
                    return f"GET {path} {status} döndü, 200 ve JSON liste bekleniyordu"
                try:
                    json.loads(body or b"")
                except ValueError:
                    return (f"GET {path} JSON döndürmedi (gelen: {body[:60]!r}); "
                            "cevabı json.dumps ile yaz")
            error = (_check_routes(port, endpoints, proc) or _check_cors(port, list_paths[0])
                     or _check_unknown_paths(port) or _check_roundtrip(port, code, endpoints))
            if error:
                return error
        finally:
            proc.kill()
            proc.wait()
    return None


def validate(code: str, context: Optional[dict] = None, import_timeout: float = 10,
             run_server: bool = True) -> Validation:
    """Üretilen backend kodunu kontrol eder. Kontroller ucuzdan pahalıya sıralıdır;
    ilk sorunda durur ve modele geri söylenebilecek bir sebep döndürür. Son adımda
    sunucu gerçekten başlatılıp GET endpoint'leri denenir (run_server=False ile kapatılır)."""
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

    if "SimpleHTTPRequestHandler" in code:
        return Validation(False, "SimpleHTTPRequestHandler dosya servis eder, API'ye istek ulaşmaz; "
                                 "BaseHTTPRequestHandler'dan türeyen bir sınıf yaz")
    if not defines_method(code, "do_GET"):
        return Validation(False, "istekleri karşılayan do_GET metodu olan bir handler sınıfı yok")
    if calls_builtin(code, "input"):
        return Validation(False, "input() kullanıyor; sunucu terminalden veri bekleyemez, "
                                 "veriyi isteğin JSON gövdesinden oku")

    tables = schema_tables(_schema(context or {}))
    used = [t for t in tables if re.search(rf"\b{re.escape(t)}\b", code, re.IGNORECASE)]
    if tables and not used:
        return Validation(False, f"şemadaki tabloların hiçbirini kullanmıyor ({', '.join(tables)})")

    error = import_check(code, timeout=import_timeout)
    if error:
        return Validation(False, f"import edilirken hata: {error}")

    details = {
        "endpoints": endpoints,
        "tables_used": used,
        "tables_unused": [t for t in tables if t not in used],
    }
    if run_server:
        error = smoke_test(code, endpoints)
        if error:
            # Kod derleniyor, import ediliyor; sorun belli bir endpoint'in davranışında (404,
            # liste yerine tek kayıt, eksik alanda 500...). "Yumuşak" hata: son denemede kod
            # bilinen sorunlarıyla gönderilebilir (bkz. run).
            # Sunucu hiç çalışmıyor ya da bir istekte bağlantıyı cevapsız kapatıyor (handler'da
            # yakalanmayan hata: istemci RemoteDisconnected alır, testler de hep bununla düşer)
            # → "bilinen sorun" diye gönderilemez.
            hard = ("çöktü", "başlatmadan bitti", "istek kabul etmedi", "cevap gelmedi")
            started = not any(h in error for h in hard)
            return Validation(False, error, details={**details, "soft": started})

    return Validation(True, details=details)


# Bir parçanın fonksiyonları/testleri bu kadar token'ı geçmez; geçerse model döngüdedir.
PART_MAX_TOKENS = 1200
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


_REVIEW = None


def self_review(code: str, limit: int = 4) -> list:
    """Kod incelemesi ajanının (review-agent) otomatik kurallarından ciddi olanlar:
    ["backend/app.py:74 do_POST içinde hata yönetimi yok ... → <öneri>", ...].
    İnceleme ajanı yüklenemezse boş liste (kontrol atlanır)."""
    global _REVIEW
    try:
        if _REVIEW is None:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "review_agent_role", ROOT / "worker-agents" / "review-agent" / "role.py")
            _REVIEW = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(_REVIEW)
        found = _REVIEW.blocking(_REVIEW.static_review({OUTPUT_FILE: code}))
    except Exception:  # noqa: BLE001
        return []
    return [f"{f.file}:{f.line} {f.message} → {f.fix}" for f in found[:limit]]


def _resource_name(name: str) -> str:
    """Tablo / yol adını karşılaştırılabilir hale getirir: Members, member, uyeler → member, uye."""
    name = re.sub(r"[^a-z0-9]", "", str(name).lower())
    for suffix in ("ler", "lar", "es", "s"):
        if name.endswith(suffix) and len(name) > len(suffix) + 2:
            return name[: -len(suffix)]
    return name


def coverage_issues(endpoints: list, schema_sql: str) -> list:
    """Şemadaki her tablo için en az bir endpoint var mı? Kütüphane denemesinde backend 4
    tablodan yalnızca books için endpoint yazdı; frontend /api/members ve /api/loans çağırınca
    yapım integration'da düştü. Ara (bağlantı) tablolar (ör. book_authors: iki tablonun adı)
    zorunlu değil."""
    tables = schema_tables(schema_sql)
    if not tables:
        return []
    names = {_resource_name(t) for t in tables}
    covered = set()
    for ep in endpoints or []:
        parts = str(ep.get("path", "")).split("/")
        if len(parts) > 2 and parts[1] == "api":
            covered.add(_resource_name(parts[2]))
    missing = []
    for table in tables:
        key = _resource_name(table)
        pieces = [_resource_name(x) for x in table.split("_") if x]
        is_join = len(pieces) >= 2 and all(x in names for x in pieces)
        if key not in covered and not is_join:
            missing.append(table)
    if not missing:
        return []
    example = missing[0].lower()
    return [f"şemadaki şu tablolar için hiç endpoint yok: {', '.join(missing)}. Her tablo için en "
            f"az GET /api/{example} (liste) ve POST /api/{example} (ekleme) yaz ve ENDPOINTS'e ekle"]


def run(task: dict, context: dict, llm: Any, max_attempts: int = 3,
        on_attempt: Optional[Any] = None) -> dict:
    """Görevi çalıştırır. Kontrolden geçmeyen cevapta sebebi modele söyleyip
    yeniden dener. Dönen sözlük S3-05'te TASK_RESULT mesajına dönüşür:

        {"status": "done" | "failed", "files": {"backend/app.py": "..."},
         "endpoints": [...], "attempts": n, "error": "...", "summary": "..."}
    """
    contract = ((context or {}).get("plan") or {}).get("contract")
    function_style = (bool(contract) and (context or {}).get("build_mode") == "parca"
                      and context.get("backend_style", "fonksiyon") == "fonksiyon")
    if function_style and not plan_parts.incremental(context):
        # Düzeltme turu (kod incelemesi ya da S4-07): bütün dosyayı yeniden yazdırmak yerine
        # fonksiyonlar bulunan sorunlar söylenerek yeniden yazılır; iskelet korunur.
        # (Tam deneme: düzeltme eski yoldan yapıldı, iskelet kayboldu, 26 sn'lik iş 249 sn sürdü.)
        feedback = ((context.get("review") or {}).get("feedback") or
                    str(task.get("description") or "").partition("S4-07 REVISION:")[2]).strip()
        previous = ((context.get("revision_files") or {}).get(OUTPUT_FILE) or "")
        return run_functions(task, context, llm, contract, on_attempt=on_attempt,
                             feedback=feedback, previous_app=previous)
    if plan_parts.incremental(context):
        if function_style:
            return run_functions(task, context, llm, contract, on_attempt=on_attempt)
        return run_parts(task, context, llm, on_attempt=on_attempt)
    previous_error = None
    code = ""
    previous_code = None
    soft = None  # (kod, doğrulama, sebep): sunucu çalışıyor, sorun bir endpoint'in davranışında
    reasons = []  # her geri çevrilen denemenin sebebi (raporda görünsün)

    def rejected(attempt_no, why):
        reasons.append(f"{attempt_no}. deneme: {why}")
        if on_attempt:
            on_attempt(attempt_no, why)
    for attempt in range(1, max_attempts + 1):
        try:
            raw = _generate(llm, build_prompt(task, context, previous_error, previous_code))
        except Exception as exc:  # Ollama kapalı / zaman aşımı: tekrar denemek fayda etmez
            return {"status": "failed", "files": {}, "endpoints": [], "attempts": attempt,
                    "error": f"LLM çağrısı başarısız: {exc}", "summary": ""}
        code = browser_fixes(extract_code(raw))
        check = validate(code, context)
        if check.ok:
            # S4-04 ile uyum: kod incelemesinin otomatik kurallarını burada da çalıştır. Ciddi
            # sorun varsa (ör. do_POST'ta hata yönetimi yok) inceleme turunu beklemeden düzelt.
            # Son denemede sorun kalsa da kodu gönder: kararı kod incelemesi verir.
            # Şemadaki her tablo için endpoint (eksik backend, integration'da frontend'i de düşürür)
            missing = coverage_issues(check.details["endpoints"], _schema(context))
            issues = missing or self_review(code)
            previous_code = code
            if issues and attempt < max_attempts:
                previous_error = (("; ".join(issues)) if missing else
                                  "kod incelemesinin otomatik kontrolleri ciddi sorun buldu, "
                                  "düzelt: " + "; ".join(issues))
                rejected(attempt, previous_error)
                continue
            endpoints = check.details["endpoints"]
            return {
                "status": "done",
                "files": {OUTPUT_FILE: code},
                "endpoints": endpoints,
                "attempts": attempt,
                "error": "",
                "summary": f"{len(endpoints)} endpoint, tablolar: "
                           f"{', '.join(check.details['tables_used']) or '-'}",
                **({"attempt_errors": reasons} if reasons else {}),
            }
        previous_error = check.reason
        if check.details.get("soft"):
            soft = (code, check)
            previous_code = code      # sunucu çalışıyor: sonraki deneme bu kodu düzeltsin
        rejected(attempt, previous_error)
    if soft is not None:
        # Son denemede de bir endpoint davranışı hatalı ama sunucu çalışıyor: yapımı burada
        # düşürmek yerine kodu bilinen sorunuyla gönder. Kod incelemesi, testler ve integration
        # aynı sorunu görür; S4-07 backend'e düzeltme şansı daha verir. (Tam denemede tek bir
        # GET /api/members 404'ü yüzünden 4 adım birden kayboldu.)
        soft_code, soft_check = soft
        endpoints = soft_check.details["endpoints"]
        return {
            "status": "done",
            "files": {OUTPUT_FILE: soft_code},
            "endpoints": endpoints,
            "attempts": max_attempts,
            "error": "",
            "known_issues": [soft_check.reason],
            "attempt_errors": reasons,
            "summary": f"{len(endpoints)} endpoint, tablolar: "
                       f"{', '.join(soft_check.details['tables_used']) or '-'} "
                       f"(bilinen sorun: {soft_check.reason[:120]})",
        }
    return {"status": "failed", "files": {OUTPUT_FILE: code} if code else {}, "endpoints": [],
            "attempts": max_attempts,
            "error": f"{max_attempts} denemede geçerli kod üretilemedi; son sebep: {previous_error}",
            "attempt_errors": reasons, "summary": ""}


def _focus_no(focus: str) -> Optional[int]:
    m = re.search(r"Now build feature (\d+) of", focus or "")
    return int(m.group(1)) if m else None


def part_focus(context: dict, part: dict, total: int) -> str:
    wanted = plan_parts.planned_endpoints(context, upto=part.get("no"))
    return "\n".join([
        f"This project is built feature by feature. Now build feature {part.get('no')} of {total}.",
        plan_parts.part_text(part),
        "",
        "After this step ENDPOINTS must contain exactly these endpoints (earlier features + this one):",
        *[f"- {m} {p}" for m, p in wanted],
        "Do NOT add endpoints of later features yet; they are built in the next steps.",
    ])


def _previous_functions(app: str, names: list) -> str:
    """Önceki app.py'nin FEATURES bölümünden istenen fonksiyonların kodu (yoksa boş)."""
    if "# ==== FEATURES" not in (app or ""):
        return ""
    section = app.split("# ==== FEATURES", 1)[1].split("# ==== END FEATURES", 1)[0]
    try:
        tree = ast.parse(section.split("\n", 1)[1] if "\n" in section else section)
    except SyntaxError:
        return ""
    lines = (section.split("\n", 1)[1] if "\n" in section else section).splitlines()
    return "\n\n".join("\n".join(lines[n.lineno - 1:n.end_lineno]) for n in tree.body
                       if isinstance(n, ast.FunctionDef) and n.name in names)


def _failure_hints(lines) -> str:
    """Sözleşme testlerinin hata satırlarına göre somut öneriler (tam deneme 20261202-113330:
    model yalnızca hata satırını görünce üç denemede de FOREIGN KEY / NoneType hatasını yaptı)."""
    text = " ".join(lines)
    hints = []
    if "ValueError" in text:
        hints.append("tarih/sayı dönüştürmeyi try/except ValueError içine al ve hatada return fail(400, "
                     "<belgedeki mesaj>) yaz")
    if "FOREIGN KEY constraint failed" in text or "NoneType" in text:
        hints.append("bağlı kayıt için INSERT/UPDATE'ten ÖNCE bak: row = conn.execute(\"SELECT id FROM <tablo> "
                     "WHERE id = ?\", (x,)).fetchone(); if row is None: return fail(400, <belgedeki \"... does "
                     "not exist\" mesajı>). fetchone() kayıt yoksa None döner, row[0] yazmadan önce denetle")
    if "is not" in text and "must be" in text:
        hints.append("türü denetle: isinstance(x, int) and not isinstance(x, bool) gibi; yanlış türde 400")
    return ("; " + "; ".join(hints)) if hints else ""


_TESTING = None


def _testing_role():
    global _TESTING
    if _TESTING is None:
        import importlib.util as ilu
        spec = ilu.spec_from_file_location("testing_role_for_backend",
                                           Path(__file__).resolve().parent.parent / "testing-agent" / "role.py")
        mod = ilu.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _TESTING = mod
    return _TESTING


def _contract_test_failures(contract: dict, part_id: str, app_code: str) -> dict:
    """Bu parçanın endpoint'lerine ait sözleşme testlerinden geçmeyenler: {test: hata satırı}."""
    try:
        t = _testing_role()
        ts = t.test_scaffold
        ctx = {"files": {OUTPUT_FILE: app_code}}
        have = set(t._backend_endpoint_keys(ctx))
        c = {**contract, "endpoints": [e for e in contract["endpoints"] if (e["method"], e["path"]) in have]}
        mine = {(e["method"], e["path"]) for e in c["endpoints"] if e["part"] == part_id}
        owners = {name: ep for name, (ep, _src) in ts._fixed(c).items()}
        check = t.validate(ts.assemble(c, [], have), ctx)
        lines = check.details.get("failure_lines") or {}
        out = {}
        for full in check.details.get("failing_tests") or []:
            name = full.split(".")[-1]
            if owners.get(name) and tuple(owners[name]) in mine:
                out[name] = (lines.get(full) or lines.get(name) or "başarısız")[:300]
        return out
    except Exception:  # noqa: BLE001 — test altyapısı sorunu parçayı düşürmesin
        return {}


def run_functions(task: dict, context: dict, llm: Any, contract: dict, tries_per_part: int = 3,
                  on_attempt: Optional[Any] = None, feedback: str = "", previous_app: str = "") -> dict:
    """Fonksiyon fonksiyon yazım (Sprint 5): iskeleti (sunucu, yönlendirme, JSON, CORS, 404,
    commit) sözleşmeden kod yazar; model her parçada yalnızca o parçanın fonksiyonlarını
    yazar, önceki fonksiyonlar ona yalnızca imza olarak gider. Fonksiyonlar cevaptan kodla
    ayıklanır (imza, dönüş biçimi, ayrı bağlantı açmama), iskeletle birleştirilir ve bütün
    dosya her parçada çalıştırılıp denenir. Geçmeyen parça yalnızca kendi fonksiyonlarıyla
    düzeltilir; önceki parçaların koduna model hiç dokunmaz."""
    specs = scaffold.function_specs(contract)
    done_code, done_names = [], []
    code, endpoints = None, []
    reasons, log, known = [], [], []
    attempts = 0
    for part in contract["parts"]:
        names = [sp["name"] for sp in specs if sp["part"] == part["id"]]
        if not names:
            continue
        base_prompt = scaffold.prompt_part(contract, part["id"], done_names)
        if feedback:
            earlier = _previous_functions(previous_app, names)
            base_prompt += ("\n\nThe review of the earlier version found these problems; make sure your "
                            "functions do not have them:\n" + feedback[:2000])
            if earlier:
                base_prompt += "\n\nEarlier version of these functions:\n```python\n" + earlier[:4000] + "\n```"
        previous, error, accepted = None, None, False
        for attempt in range(1, tries_per_part + 1):
            attempts += 1
            prompt = base_prompt
            if error:
                prompt += ("\n\nYour previous answer:\n```python\n" + (previous or "")[:6000] +
                           f"\n```\nIt was rejected because: {error}\nFix ONLY this problem and send the "
                           "functions again.")
            try:
                raw = _generate(llm, prompt, max_tokens=PART_MAX_TOKENS)
            except Exception as exc:  # Ollama kapalı / zaman aşımı
                error = f"LLM çağrısı başarısız: {exc}"
                break
            funcs, problem = scaffold.extract_functions(raw, names, specs)
            candidate = None
            if problem is None:
                bad_sql = scaffold.sql_problems(funcs, contract.get("schema_sql", ""))
                if bad_sql:
                    problem = ("SQL şemaya uymuyor: " + "; ".join(bad_sql) +
                               ". Yalnızca Tables altında yazan sütunları kullan")
            if problem is None:
                candidate = scaffold.assemble(contract, part["id"], "\n\n\n".join(done_code + [funcs]))
                check = validate(candidate, context)
                problem = None if check.ok else check.reason
            if problem is None:
                # Sözleşme testleri (kodla üretilir) bu parçanın endpoint'lerine karşı: geçersiz
                # veride 500, var olanda 404 gibi hatalar parça yazılırken düzeltilsin (tam deneme
                # 125321: geçersiz tarihte 500, ancak backend bittikten sonra testlerde görüldü).
                # Son denemede geçmeyen test parçayı düşürmez; bulgu olarak testing'e kalır.
                failing = _contract_test_failures(contract, part["id"], candidate)
                if failing and attempt < tries_per_part:
                    shown = list(failing.items())[:3]
                    problem = ("sözleşme testleri geçmedi (" + str(len(failing)) + "): " +
                               "; ".join(f"{n}: {why[:220]}" for n, why in shown) +
                               ". Belgelerdeki hata durumlarını tam uygula: geçersiz veride çökme (500) değil "
                               "400 ve belgedeki mesaj; olmayan kayıtta 404" +
                               _failure_hints(failing.values()))
                elif failing:
                    known.append(f"{part['no']}. parça ({part['name']}): {len(failing)} sözleşme testi geçmiyor "
                                 f"({', '.join(failing)})")
            if problem is None:
                done_code.append(funcs)
                done_names += names
                code, endpoints, accepted = candidate, check.details["endpoints"], True
                log.append({"no": part["no"], "name": part["name"], "status": "tamam", "attempts": attempt,
                            "lines": len(funcs.splitlines())})
                break
            if problem and getattr(llm, "last_truncated", False) is True:
                problem += TRUNCATED_NOTE
            reasons.append(f"{part['no']}. parça ({part['name']}), {attempt}. deneme: {problem}")
            if on_attempt:
                on_attempt(attempts, problem)
            error, previous = problem, funcs or extract_code(raw)
        if not accepted:
            known.append(f"{part['no']}. parça ({part['name']}) eklenemedi: {error}")
            log.append({"no": part["no"], "name": part["name"], "status": "eksik", "attempts": tries_per_part})
    if code is None:
        return {"status": "failed", "files": {}, "endpoints": [], "attempts": attempts,
                "error": "fonksiyon fonksiyon yazımda hiçbir parça çalışır hale gelmedi; son sebep: "
                         + (known[-1] if known else "plan boş"),
                "attempt_errors": reasons, "parts": log, "summary": ""}
    done = sum(1 for p in log if p["status"] == "tamam")
    written = sum(p.get("lines", 0) for p in log)
    return {
        "status": "done",
        "files": {OUTPUT_FILE: code},
        "endpoints": endpoints,
        "attempts": attempts,
        "error": "",
        "parts": log,
        "build_mode": "parca",
        "backend_style": "fonksiyon",
        **({"known_issues": known} if known else {}),
        **({"attempt_errors": reasons} if reasons else {}),
        "summary": f"{len(endpoints)} endpoint · fonksiyon fonksiyon: {done}/{len(log)} parça, modelin "
                   f"yazdığı {written} satır (dosya {len(code.splitlines())} satır)"
                   + (f" (eksik: {len(known)})" if known else ""),
    }


def run_parts(task: dict, context: dict, llm: Any, tries_per_part: int = 3,
              on_attempt: Optional[Any] = None) -> dict:
    """Parça parça yapım (Sprint 5): her parçada model yalnızca o parçanın endpoint'lerini
    mevcut koda ekler. Eklenen kod hemen denenir (derleme, import, sunucuyu gerçekten
    başlatıp bütün endpoint'leri deneme) ve planın o ana kadarki bütün endpoint'leri hâlâ
    yerinde mi diye bakılır. Geçmeyen parça, önceki parçalar bozulmadan yalnızca kendisi
    düzeltilir; düzelmezse son çalışan kod korunur ve parça 'bilinen sorun' olarak raporlanır."""
    parts = plan_parts.parts(context)
    total = len(parts)
    code = None            # son kabul edilen (bütün kontrollerden geçen) kod
    endpoints = []
    reasons, log, known = [], [], []
    attempts = 0
    for part in parts:
        if not plan_parts.part_endpoints(part):
            log.append({"no": part.get("no"), "name": part.get("name"), "status": "ekran",
                        "attempts": 0})
            continue
        wanted = plan_parts.planned_endpoints(context, upto=part.get("no"))
        focus = part_focus(context, part, total)
        previous_error, attempt_code = None, None
        accepted = False
        for attempt in range(1, tries_per_part + 1):
            attempts += 1
            base = attempt_code if previous_error and attempt_code else code
            try:
                raw = _generate(llm, build_prompt(task, context, previous_error, base, focus=focus))
            except Exception as exc:  # Ollama kapalı / zaman aşımı
                previous_error = f"LLM çağrısı başarısız: {exc}"
                break
            new = browser_fixes(extract_code(raw))
            check = validate(new, context)
            problem = None if check.ok else check.reason
            if problem is None:
                missing = plan_parts.missing_endpoints(check.details["endpoints"], wanted)
                lost = [f"{m} {p}" for m, p in map(plan_parts.endpoint_key, endpoints)
                        if (m, p) not in {plan_parts.endpoint_key(e) for e in check.details["endpoints"]}]
                if lost:
                    problem = ("önceki parçaların endpoint'leri silinmiş: " + ", ".join(lost) +
                               ". Mevcut kodu koru, yalnızca yeni parçayı ekle")
                elif missing:
                    problem = ("bu parçanın endpoint'leri ENDPOINTS'te yok: " + ", ".join(missing) +
                               ". ENDPOINTS'e ekle ve do_* metotlarında karşıla")
            if problem is None:
                code, endpoints, accepted = new, check.details["endpoints"], True
                log.append({"no": part.get("no"), "name": part.get("name"), "status": "tamam",
                            "attempts": attempt})
                break
            reasons.append(f"{part.get('no')}. parça ({part.get('name')}), {attempt}. deneme: {problem}")
            if on_attempt:
                on_attempt(attempts, problem)
            previous_error = problem
            attempt_code = new if new and new.strip() else attempt_code
        if not accepted:
            known.append(f"{part.get('no')}. parça ({part.get('name')}) eklenemedi: {previous_error}")
            log.append({"no": part.get("no"), "name": part.get("name"), "status": "eksik",
                        "attempts": tries_per_part})
    if code is None:
        return {"status": "failed", "files": {}, "endpoints": [], "attempts": attempts,
                "error": "parça parça yapımda hiçbir parça çalışır hale gelmedi; son sebep: "
                         + (known[-1] if known else "plan boş"),
                "attempt_errors": reasons, "parts": log, "summary": ""}
    # Kod incelemesinin otomatik kuralları bütün dosyaya bir kez (S4-04 ile uyum)
    issues = self_review(code)
    if issues:
        attempts += 1
        error = "kod incelemesinin otomatik kontrolleri ciddi sorun buldu, düzelt: " + "; ".join(issues)
        try:
            fixed = browser_fixes(extract_code(_generate(llm, build_prompt(task, context, error, code))))
            check = validate(fixed, context)
            keys = {plan_parts.endpoint_key(e) for e in endpoints}
            if check.ok and keys <= {plan_parts.endpoint_key(e) for e in check.details["endpoints"]}:
                code, endpoints = fixed, check.details["endpoints"]
            else:
                reasons.append(f"inceleme düzeltmesi: {check.reason or 'endpoint kayboldu'}")
        except Exception as exc:  # noqa: BLE001
            reasons.append(f"inceleme düzeltmesi: LLM çağrısı başarısız: {exc}")
    tables = schema_tables(_schema(context))
    used = [t for t in tables if re.search(rf"\b{re.escape(t)}\b", code, re.IGNORECASE)]
    done = sum(1 for p in log if p["status"] == "tamam")
    with_eps = sum(1 for p in log if p["status"] != "ekran")
    return {
        "status": "done",
        "files": {OUTPUT_FILE: code},
        "endpoints": endpoints,
        "attempts": attempts,
        "error": "",
        "parts": log,
        "build_mode": "parca",
        **({"known_issues": known} if known else {}),
        **({"attempt_errors": reasons} if reasons else {}),
        "summary": f"{len(endpoints)} endpoint, tablolar: {', '.join(used) or '-'} · parça parça: "
                   f"{done}/{with_eps} parça" + (f" (eksik: {len(known)})" if known else ""),
    }


def main(argv=None) -> int:
    """Backend ajanını Master'a bağlamadan tek başına dener."""
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "master-agent"))
    from shared import config
    from llm_client import OllamaClient

    p = argparse.ArgumentParser(description="Backend Agent'ı tek başına çalıştırır (S3-02).")
    p.add_argument("--model", default="qwen2.5-coder:7b", help="Ollama modeli (agent_merve: qwen2.5-coder:7b)")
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
    llm = OllamaClient(model=args.model, base_url=args.ollama, timeout=300,
                       think=getattr(config, "OLLAMA_THINK", None))
    if not llm.health_check():
        print(f"Ollama'ya ulaşılamadı ({args.ollama}). Ollama açık mı?", file=sys.stderr)
        return 1

    print(f"{args.model} ile backend üretiliyor (en fazla {args.attempts} deneme)...")
    started = time.monotonic()
    result = run(task, context, llm, max_attempts=args.attempts,
                 on_attempt=lambda n, why: print(f"  {n}. deneme geri çevrildi ({time.monotonic() - started:.0f} sn): {why}"))
    print(f"Süre: {time.monotonic() - started:.0f} sn")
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

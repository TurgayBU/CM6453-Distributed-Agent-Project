"""
Backend'in fonksiyon fonksiyon yazımı (Sprint 5).

Model her parçada bütün app.py'yi baştan yazınca (1) önceki parçaları her seferinde yeniden
yazıyordu: yazdığı satırların yarıdan fazlası kopyaydı ve süre bundan geliyordu; (2) her
projede aynı olan kalıbı (sunucu, yönlendirme, CORS ön kontrolü, bilinmeyen adres, commit)
tekrar tekrar yazıp bozuyordu. Burada kalıbı (iskelet) sözleşmeden KOD yazar; model yalnızca
o parçanın fonksiyonlarını yazar (C'deki .h/.c ayrımı gibi: önceki fonksiyonlar modele
yalnızca imza + açıklama olarak gider).

    funcs = function_specs(contract)                  # endpoint başına {name, args, doc, ...}
    prompt_part(contract, part_id, done_names)        # modele gidecek parça açıklaması
    code, problem = extract_functions(raw, names)     # cevaptan yalnızca fonksiyonları al
    app = assemble(contract, upto_part, functions)    # iskelet + fonksiyonlar = app.py

Fonksiyon sözleşmesi: fonksiyon (status, body) döndürür; hata için fail(status, mesaj).
İskelet JSON'u ayrıştırır, id'yi sayıya çevirir, bağlantıyı açar, status < 400 ise commit,
değilse rollback yapar; bilinmeyen adres, geçersiz JSON ve sunucu hatası iskeletin işidir.
"""
import ast
import json
import re
from typing import Optional

PORT = 9000

ARGS = {"list": ["conn", "query"], "create": ["conn", "data"], "view": ["conn", "id"],
        "update": ["conn", "id", "data"], "delete": ["conn", "id"]}
FRAMEWORK = ("db", "fail", "row_to_dict", "Handler", "ROUTES", "ENDPOINTS", "SCHEMA", "DB",
             "MESSAGES", "check_body", "VALIDATION", "now", "shape_list", "LIST_SHAPES", "Connection")
# Alan denetimleri sözleşmede alan + kontrol türüyle yazılı; iskelet bunları kodla yapar.
# Tam deneme 20261204-152631 (DGX planı + qwen2.5-coder:7b): model 'Name is required' yerine
# 'Name cannot be empty' yazdı, 3 denemede de düzeltemedi; 39 testten 2'si bu yüzden düştü.
BODY_CHECKS = ("required", "max", "type", "ref")


def function_name(endpoint: dict, entity: dict) -> str:
    noun = entity["singular"] if endpoint["action"] != "list" else entity["name"]
    verb = {"list": "list", "create": "create", "view": "get", "update": "update",
            "delete": "delete"}[endpoint["action"]]
    return f"{verb}_{noun}"


def _err(contract: dict, hid: str) -> dict:
    return next(e for e in contract["errors"] if e["id"] == hid)


def function_specs(contract: dict) -> list:
    """Her endpoint için modelin yazacağı fonksiyonun tarifi (sözleşmeden)."""
    ents = {e["name"]: e for e in contract["entities"]}
    out = []
    for ep in contract["endpoints"]:
        if ep.get("reuse"):
            continue   # aynı tablonun ek liste adresi: aynı liste fonksiyonu kullanılır (iskelet yönlendirir)
        ent = ents[ep["entity"]]
        name = function_name(ep, ent)
        cols = "id, " + ", ".join(f["name"] for f in ent["fields"]) + ", created_at"
        lines = [f"{ep['id']} {ep['method']} {ep['path']} -> {ep['ok'].replace('**', '')}"]
        handled = {contract.get("json_error"), contract.get("server_error"), contract.get("unknown_error")}
        checks = [_err(contract, h) for h in ep["errors"] if h not in handled]
        if ep["action"] == "list" and ep.get("shape"):
            lines = [f"{ep['id']} {ep['method']} {ep['path']}: return ALL rows; the framework then searches, "
                     "sorts, limits and shapes the answer as the contract says.",
                     f"Return 200, [row_to_dict(r) for r in rows] of SELECT {cols} FROM {ent['name']} "
                     "ORDER BY id DESC (no WHERE, no LIMIT)."]
        elif ep["action"] == "list":
            lines.append(f"Return 200, [row_to_dict(r) for r in rows] of SELECT {cols} FROM {ent['name']} "
                         "ORDER BY id DESC.")
            if ep.get("search"):
                lines.append(f"query is a dict of the URL parameters. If query.get('q') is given, add "
                             f"WHERE {' OR '.join(t + ' LIKE ?' for t in ep['search'])} with '%' + q + '%'.")
        if ep["action"] in ("create", "update"):
            lines.append("data is the JSON body (a dict). The framework has ALREADY checked it (required "
                         "fields, lengths, types, linked records exist) and stripped spaces of text; do NOT "
                         "check these again. Optional fields may be missing: use data.get(name).")
            rest = [e for e in checks if e["status"] != 404 and e.get("check") not in BODY_CHECKS]
            if rest:
                lines.append("Then check in this order and return at the first failure:")
            for n, e in enumerate(rest, 1):
                lines.append(f"  {n}. {e['when']} -> return fail({e['status']}, \"{e['message']}\")")
        if ep["action"] in ("view", "update", "delete"):
            nf = next(e for e in checks if e["status"] == 404)
            lines.append(f"id is an int. No row with this id -> return fail(404, \"{nf['message']}\").")
        if ep["action"] == "create":
            lines.append(f"INSERT INTO {ent['name']} with ? placeholders, then read the new row back "
                         f"(SELECT {cols} FROM {ent['name']} WHERE id = ?) and return 201, row_to_dict(row).")
        if ep["action"] == "update":
            lines.append(f"UPDATE {ent['name']} ... WHERE id = ?, read the row back and return 200, row_to_dict(row).")
        if ep["action"] == "view":
            lines.append(f"SELECT {cols} FROM {ent['name']} WHERE id = ?; return 200, row_to_dict(row).")
        if ep["action"] == "delete":
            lines.append(f"DELETE FROM {ent['name']} WHERE id = ?; return 200, {{\"deleted\": id}}.")
        for r in contract.get("rules") or []:
            if r["entity"] == ep["entity"] and r["action"] == ep["action"]:
                e = _err(contract, r["error_id"])
                lines.append(f"Rule {r['id']}: {r['rule']} -> check with a SELECT before writing; if broken "
                             f"return fail({e['status']}, \"{e['message']}\").")
        out.append({"name": name, "args": ARGS[ep["action"]], "endpoint": ep, "entity": ent["name"],
                    "part": ep["part"], "doc": lines})
    return out


def body_rules(contract: dict) -> dict:
    """{"POST books": [[alan, kontrol, tür, sınır, bağlı kayıt sorgusu, mesaj], ...]}: sözleşmedeki alan
    denetimleri, endpoint'teki sırasıyla. type için sınır yerine 'zorunlu mu' (1/0) yazılır."""
    ents = {e["name"]: e for e in contract["entities"]}
    errors = {e["id"]: e for e in contract.get("errors") or []}
    out = {}
    for ep in contract["endpoints"]:
        if ep["method"] not in ("POST", "PUT"):
            continue
        fields = {f["name"]: f for f in ents[ep["entity"]]["fields"]}
        rules = []
        for hid in ep.get("errors", []):
            e = errors.get(hid) or {}
            f = fields.get(e.get("field"))
            if e.get("check") not in BODY_CHECKS or f is None:
                continue
            limit = int(e.get("limit") or 0) if e["check"] == "max" else \
                int(bool(f.get("required", True))) if e["check"] == "type" else 0
            # bağlı kaydın sorgusu hazır yazılır: kod incelemesi uygulamada birleştirilen SQL görmesin
            link_sql = f"SELECT 1 FROM {f['references']} WHERE id = ?" if f.get("references") else ""
            rules.append([f["name"], e["check"], f["type"], limit, link_sql, e["message"]])
        out[f"{ep['method']} {ep['entity']}"] = rules
    return out


def signature(spec: dict) -> str:
    return f"def {spec['name']}({', '.join(spec['args'])}):"


def header(spec: dict) -> str:
    """Başlık (.h gibi): imza ve tek satır açıklama."""
    return f"{signature(spec)}  # {spec['doc'][0]}"


def prompt_part(contract: dict, part_id: str, done: list) -> str:
    specs = function_specs(contract)
    mine = [s for s in specs if s["part"] == part_id]
    before = [s for s in specs if s["name"] in done]
    tables = []
    first_field = next((f["name"] for e in contract["entities"] if e["name"] == (mine[0]["entity"] if mine else "")
                        for f in e["fields"]), "id")
    for ent in contract["entities"]:
        cols = ", ".join(f"{f['name']} {f['type']}" for f in ent["fields"])
        tables.append(f"- {ent['name']}(id INTEGER, {cols}, created_at TEXT)")
    lines = [
        "You write ONE part of a Python backend. The framework is ALREADY written: HTTP server, routing, "
        "JSON parsing, the database connection, commit/rollback, CORS and the answers for unknown "
        "addresses, invalid JSON and server errors. Do NOT write any of that.",
        "",
        "Write only these functions:", "",
    ]
    for s in mine:
        lines.append(signature(s))
        lines.append('    """' + s["doc"][0])
        lines += [f"    {d}" for d in s["doc"][1:]]
        lines += ['    """', ""]
    lines += [
        "Available inside the functions:",
        f"- conn: an open sqlite3 connection; rows are sqlite3.Row (row['{first_field}']). Use ONLY conn, "
        "never open another connection and never call conn.commit() (the framework commits when status < 400).",
        "- conn.execute(sql, params) returns a cursor: cur = conn.execute(...); then cur.lastrowid, "
        "cur.fetchone(), cur.fetchall(), cur.rowcount. conn has NO lastrowid/fetchone/fetchall.",
        "- Use ONLY the columns listed under Tables; do not invent columns or fields (there is no "
        "updated_at; created_at is filled by the database).",
        "- If you need a module (datetime ...), import it INSIDE the function that uses it.",
        "- Text can contain any language (e.g. Turkish letters); do not reject non-ASCII text.",
        "- row_to_dict(row) -> dict or None",
        "- now() -> the current time as text 'YYYY-MM-DD HH:MM:SS' (datetime is also available). "
        "Do NOT put created_at in an INSERT: the database fills it.",
        "- fail(status, message) -> (status, {\"error\": message})",
        "- Every function returns a tuple (status, body).",
        "",
        "Tables:", *tables, "",
    ]
    if before:
        lines += ["Functions that already exist (do not write them again):",
                  *[header(s) for s in before], ""]
    lines += ["Reply with exactly one ```python code block that contains only these functions "
              "(standard library imports are allowed; put them inside the function that uses them)."]
    return "\n".join(lines)


FENCE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.S)


def _with_local_imports(lines: list, node: ast.FunctionDef, imports: list) -> str:
    """Fonksiyonun kaynağı; modelin üst düzeyde yazdığı import'lar fonksiyonun içine taşınır.
    Tam deneme 123805: 2. parça "import datetime" + datetime.datetime.now() yazdı, 7. parça
    "from datetime import datetime" yazınca dosyanın üstündeki ortak ad değişti ve çalışan
    create_book çöktü; 7. ve 8. parça bu yüzden hiç eklenemedi. İçeride her fonksiyon kendi
    adını görür."""
    start = node.lineno - 1 - len(node.decorator_list)
    if not imports:
        return "\n".join(lines[start:node.end_lineno])
    first = node.body[0].lineno - 1
    indent = re.match(r"\s*", lines[first]).group(0) or "    "
    head = lines[start:first]
    if first == node.lineno - 1:   # "def f(): return ..." tek satırda: değiştirme
        return "\n".join(lines[start:node.end_lineno])
    local = [indent + ln for imp in imports for ln in imp.splitlines()]
    return "\n".join(head + local + lines[first:node.end_lineno])


def extract_functions(raw: str, names: list, specs: Optional[list] = None) -> tuple:
    """Cevaptan yalnızca üst düzey fonksiyonları (ve standart kütüphane import'larını) alır.
    Döner: (kod, sorun) — sorun None ise kod kullanılabilir."""
    text = str(raw or "")
    blocks = FENCE.findall(text)
    source = max(blocks, key=len) if blocks else text
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return "", f"kod derlenmiyor (satır {exc.lineno}: {exc.msg})"
    lines = source.splitlines()
    imports = [ast.get_source_segment(source, n) for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    keep, found = [], {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            if node.name in FRAMEWORK:
                continue  # iskeletin parçasını yeniden yazmış: atılır
            found[node.name] = node
            keep.append(_with_local_imports(lines, node, imports))
    missing = [n for n in names if n not in found]
    if missing:
        return "", ("istenen fonksiyon yok: " + ", ".join(f"{n}()" for n in missing)
                    + ". Yalnızca bu fonksiyonları, verilen imzayla yaz")
    by_name = {s["name"]: s for s in specs or []}
    for name in names:
        node, spec = found[name], by_name.get(name)
        args = [a.arg for a in node.args.args]
        if spec and args != spec["args"]:
            return "", f"{name}() imzası yanlış: ({', '.join(args)}) yazılmış, {signature(spec)} olmalı"
        for sub in ast.walk(node):
            if isinstance(sub, ast.Return) and isinstance(sub.value, ast.Tuple) and len(sub.value.elts) == 2 \
                    and isinstance(sub.value.elts[1], ast.Call) and getattr(sub.value.elts[1].func, "id", "") == "fail":
                return "", (f"{name}() satır {sub.lineno}: 'return 500, fail(...)' iç içe; hata için yalnızca "
                            "'return fail(status, mesaj)' yaz")
            if isinstance(sub, ast.Return) and not (
                    isinstance(sub.value, ast.Tuple) and len(sub.value.elts) == 2
                    or isinstance(sub.value, ast.Call) and getattr(sub.value.func, "id", "") == "fail"):
                return "", (f"{name}() satır {sub.lineno}: her return (status, body) ya da fail(status, mesaj) "
                            "döndürmeli")
            if isinstance(sub, ast.Call) and getattr(sub.func, "id", "") in ("db", "connect") or (
                    isinstance(sub, ast.Call) and getattr(sub.func, "attr", "") == "connect"):
                return "", (f"{name}() satır {sub.lineno}: yeni veritabanı bağlantısı açıyor; yalnızca verilen "
                            "conn'u kullan (iskelet commit eder)")
    return "\n\n\n".join(keep), None


def sql_problems(functions: str, schema_sql: str) -> list:
    """Fonksiyonlardaki SQL metinlerini şemaya karşı hazırlar (çalıştırmaz): olmayan sütun ya da
    tablo. Canlı deneme yalnızca listeyi ve eklemeyi dener; tam deneme 153207'de iade fonksiyonu
    olmayan updated_at sütununu kullandı ve bunu ancak entegrasyon yakaladı."""
    import sqlite3
    try:
        tree = ast.parse(functions or "")
    except SyntaxError:
        return []
    problems = []
    with sqlite3.connect(":memory:") as conn:
        try:
            conn.executescript(schema_sql or "")
        except sqlite3.Error:
            return []
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            sql = node.value
            if not re.match(r"^\s*(SELECT|INSERT|UPDATE|DELETE|WITH)\b", sql, re.I) or "{" in sql:
                continue
            try:
                conn.execute("EXPLAIN " + sql)
            except sqlite3.Error as exc:
                msg = str(exc)
                if ("no such column" in msg or "has no column named" in msg or "no such table" in msg) \
                        and msg not in problems:
                    problems.append(msg)
    return problems


def assemble(contract: dict, upto: Optional[str], functions: str) -> str:
    """İskelet + modelin fonksiyonları = çalışan app.py. upto: o parçaya kadar (P2 gibi)."""
    order = [p["id"] for p in contract["parts"]]
    limit = order.index(upto) + 1 if upto in order else len(order)
    allowed = set(order[:limit])
    # Yalnızca kodu yazılmış fonksiyonlar yönlendirilir: bir parça eklenemediyse onun yolları
    # ENDPOINTS'e girmez (yoksa sonraki parçalar olmayan fonksiyon yüzünden 500 alıyordu)
    written = {n.name for n in ast.walk(ast.parse(functions or "")) if isinstance(n, ast.FunctionDef)} \
        if functions and functions.strip() else set()
    specs = [s for s in function_specs(contract) if s["part"] in allowed and s["name"] in written]
    # ek liste adresleri (ör. /api/books/recent) ana liste fonksiyonu yazıldıysa yönlendirilir
    base_fn = {s["endpoint"]["id"]: s["name"] for s in specs}
    routed = [(s["endpoint"], s["name"]) for s in specs]
    for ep in contract["endpoints"]:
        if ep.get("reuse") in base_fn:
            routed.append((ep, base_fn[ep["reuse"]]))
    routed.sort(key=lambda r: int(r[0]["id"][1:]))
    eps = [e for e, _ in routed]
    endpoints = ",\n".join(f'    {{"method": "{e["method"]}", "path": "{e["path"]}", '
                           f'"description": "{e["action"]} {e["entity"]} ({e["id"]})"}}' for e in eps)

    def sub(path):   # /api/books/recent -> "recent"; /api/books ve /api/books/<id> -> ""
        rest = [p for p in path.split("/")[3:] if p != "<id>"]
        return rest[0] if rest else ""
    routes = ",\n".join(f'    ("{e["method"]}", "{e["entity"]}", "{sub(e["path"])}", '
                        f'{"<id>" in e["path"]}, "{e["action"]}", "{name}")' for e, name in routed)
    shapes = {f'{e["entity"]}/{sub(e["path"])}'.rstrip("/"): e["shape"] for e in eps if e.get("shape")}
    msg = {e["id"]: e["message"] for e in contract["errors"]}
    # sözleşmedeki alan türleri: tablo "return_date TEXT" yazsa da canlı deneme doğru biçimle denesin
    field_types = {e["name"]: {f["name"]: f["type"] for f in e["fields"]} for e in contract["entities"]}
    field_limits = {e["name"]: {f["name"]: f["max_length"] for f in e["fields"] if f.get("max_length")}
                    for e in contract["entities"]}
    messages = {"json": msg.get(contract.get("json_error"), "Invalid JSON"),
                "unknown": msg.get(contract.get("unknown_error"), "Not found"),
                "server": msg.get(contract.get("server_error"), "Server error"),
                "not_found": {t: msg.get(h, "Not found") for t, h in (contract.get("not_found") or {}).items()}}
    schema = contract.get("schema_sql", "")
    validation = body_rules(contract)
    return f'''"""{contract.get("app_name", "App")} backend: the framework below is generated from the
contract; the functions in the FEATURES section are written by the backend agent."""
import datetime as _dt
import json
import sqlite3
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

DB = "app.db"
SCHEMA = """{schema}"""

ENDPOINTS = [
{endpoints},
]

MESSAGES = {json.dumps(messages, ensure_ascii=False)}
FIELD_TYPES = {json.dumps(field_types, ensure_ascii=False)}
FIELD_LIMITS = {json.dumps(field_limits, ensure_ascii=False)}
VALIDATION = {json.dumps(validation, ensure_ascii=False)}  # "METHOD table": [field, check, type, limit, query for the linked record, message]
LIST_SHAPES = {shapes!r}  # "table[/sub]": search param, order, limit, answer shape


class Connection(sqlite3.Connection):
    """conn.lastrowid / conn.rowcount da çalışsın (son execute'un imlecinden). Yapım 22: model
    create_member ve delete_enrollment'ta conn.lastrowid / conn.rowcount yazdı, üç denemede de 500."""
    _last = None

    def execute(self, *args):
        self._last = super().execute(*args)
        return self._last

    @property
    def lastrowid(self):
        return self._last.lastrowid if self._last is not None else None

    @property
    def rowcount(self):
        return self._last.rowcount if self._last is not None else -1


def db():
    conn = sqlite3.connect(DB, factory=Connection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def row_to_dict(row):
    return dict(row) if row is not None else None


def fail(status, message):
    return status, {{"error": message}}


class datetime(_dt.datetime):
    """datetime.now() and datetime.datetime.now() both work without an import."""
    datetime, date, time, timedelta, timezone = _dt.datetime, _dt.date, _dt.time, _dt.timedelta, _dt.timezone


def now():
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _valid_type(value, kind):
    import datetime
    if kind == "INTEGER":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "REAL":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "BOOLEAN":
        return isinstance(value, bool)
    if kind in ("DATE", "DATETIME"):
        if not isinstance(value, str) or len(value) < (10 if kind == "DATE" else 16):
            return False
        try:
            if kind == "DATE":
                datetime.date.fromisoformat(value)
            else:
                datetime.datetime.fromisoformat(value)
        except ValueError:
            return False
        return kind == "DATETIME" or len(value) == 10
    return True


def check_body(conn, method, table, data):
    """The contract's field checks, in the contract's order; the first failure is answered."""
    for field, check, kind, limit, link_sql, message in VALIDATION.get(method + " " + table, []):
        value = data.get(field)
        if check == "required" and (not isinstance(value, str) or not value.strip()):
            return fail(400, message)
        if check == "max" and isinstance(value, str) and len(value.strip()) > limit:
            return fail(400, message)
        if check == "max" and value is not None and not isinstance(value, str):
            return fail(400, message)
        if check == "type" and not (value is None and not limit) and not _valid_type(value, kind):
            return fail(400, message)
        if check == "ref" and value is not None and conn.execute(link_sql, (value,)).fetchone() is None:
            return fail(400, message)
    for key, value in list(data.items()):
        if isinstance(value, str):
            data[key] = value.strip()
    return None


# ==== FEATURES (written by the backend agent) ====

{functions.strip()}

# ==== END FEATURES ====


def shape_list(rows, shape, query):
    """The contract's list options: search parameter, order, limit and the answer's shape."""
    text = str(query.get(shape["param"]) or "").strip().lower() if shape.get("param") else ""
    if text:
        rows = [r for r in rows if any(text in str(r.get(f) or "").lower() for f in shape.get("fields") or [])]
    field, direction = shape.get("order") or ["id", "desc"]
    rows = sorted(rows, key=lambda r: (r.get(field) is None, str(r.get(field) or "").lower()
                                      if field != "id" else int(r.get("id") or 0)),
                  reverse=(direction == "desc"))
    if shape.get("limit"):
        rows = rows[:int(shape["limit"])]
    if shape.get("wrap"):
        return {{shape["wrap"][0]: len(rows), shape["wrap"][1]: rows}}
    return rows


ROUTES = [  # (method, table, sub path, with id, action, function)
{routes},
]


class Handler(BaseHTTPRequestHandler):
    def send_json(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):  # browser CORS preflight before POST/PUT/DELETE with JSON
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def read_json(self):
        try:
            data = json.loads(self.raw_body)  # empty body is not a JSON object either
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def dispatch(self, method):
        # Read the whole body before any answer: replying early (404 for "abc") and closing with
        # unread bytes makes macOS reset the connection (build 15: ConnectionResetError).
        length = int(self.headers.get("Content-Length") or 0)
        self.raw_body = self.rfile.read(length) if length > 0 else b""
        url = urllib.parse.urlsplit(self.path)
        parts = url.path.strip("/").split("/")
        query = {{k: v[-1] for k, v in urllib.parse.parse_qs(url.query).items()}}
        for route_method, table, sub, with_id, action, name in ROUTES:
            head = ["api", table] + ([sub] if sub else [])
            if route_method != method or len(parts) != len(head) + (1 if with_id else 0) or parts[:len(head)] != head:
                continue
            if with_id and not sub and not parts[2].isdigit() and any(
                    r[1] == table and r[2] == parts[2] and r[0] == method for r in ROUTES):
                continue   # /api/books/recent bir alt yol, id değil
            args, data = [], None
            if with_id:
                if not parts[-1].isdigit():
                    return self.send_json(404, {{"error": MESSAGES["not_found"].get(table, MESSAGES["unknown"])}})
                args.append(int(parts[-1]))
            if method in ("POST", "PUT"):
                data = self.read_json()
                if data is None:
                    return self.send_json(400, {{"error": MESSAGES["json"]}})
                args.append(data)
            if action == "list":
                args.append(query)
            conn = db()
            try:
                result = None
                if data is not None:
                    result = check_body(conn, method, table, data)
                if result is None:
                    result = globals()[name](conn, *args)
                status, body = result
                status = int(status)
                shape = LIST_SHAPES.get((table + "/" + sub).rstrip("/")) if action == "list" else None
                if shape and status == 200 and isinstance(body, list):
                    body = shape_list(body, shape, query)
                if status < 400:
                    conn.commit()
                else:
                    conn.rollback()
            except Exception as exc:  # noqa: BLE001  the server must always answer
                conn.rollback()
                print(f"{{name}} failed: {{exc!r}}", file=sys.stderr)
                status, body = 500, {{"error": MESSAGES["server"], "detail": f"{{name}}: {{exc!r}}"}}
            finally:
                conn.close()
            return self.send_json(200 if status == 204 else status, body)
        return self.send_json(404, {{"error": MESSAGES["unknown"]}})

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch("DELETE")


if __name__ == "__main__":
    with db() as conn:
        conn.executescript(SCHEMA)
    HTTPServer(("0.0.0.0", {PORT}), Handler).serve_forever()
'''

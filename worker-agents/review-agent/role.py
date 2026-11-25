"""
Code Review Agent rolü (S4-04): bir ajanın ürettiği kodu okur, güvenlik açıkları ve eksik
hata yönetimi için yorum yazar. Ciddi sorun bulursa sonucu "changes_requested" olur ve
Master görevi, yorumlarla birlikte kodu yazan ajana düzeltmesi için geri gönderir.

Girdi : incelenecek görevin ürettiği dosyalar (context["files"]) ve hangi adımın çıktısı
        olduğu (context["reviewed_category"]: database / backend / frontend / testing)
Çıktı : review/<kategori>.md raporu ve TASK_RESULT.details içinde:
            verdict   "approved" | "changes_requested"
            findings  [{file, line, severity, rule, message, fix, source}]
            serious / warnings  sayılar
            feedback  kodu yazan ajana gönderilecek düzeltme talimatı (ciddi sorun varsa)

Kontroller
----------
Ciddi sorunları kod bulur (kurallar aşağıda); sonuç her seferinde aynıdır ve ajana geri
gönderme kararı modelin yanılmasına bağlı değildir. Model (LLM) kodu okuyup ek inceleme
yorumları yazar; bu yorumlar rapora ve geri bildirime eklenir ama tek başına görevi geri
göndermez. Model cevap veremezse inceleme yine yapılır.

    Python (backend/app.py, testing/test_app.py)
        ciddi  SQL'e değer f-string / + / % / .format ile ekleniyor (SQL injection)
        ciddi  eval / exec, os.system, shell=True
        ciddi  koda gömülü parola / anahtar / token (test dosyası hariç)
        ciddi  POST/PUT/PATCH/DELETE handler'ında hiç hata yönetimi yok
        ciddi  istek gövdesi json.loads ile try/except olmadan okunuyor
        uyarı  çıplak except, hatayı sessizce yutan except, dinamik tablo/sütun adı,
               self.headers["Content-Length"] (başlık yoksa KeyError), do_GET'te try yok
    HTML/JavaScript (frontend/index.html)
        ciddi  sunucudan gelen veri escape edilmeden innerHTML'e yazılıyor (XSS)
        ciddi  fetch hataları yakalanmıyor (try/catch ya da .catch yok)
        ciddi  eval / new Function / setTimeout("metin"), koda gömülü anahtar
        uyarı  res.ok / status kontrol edilmiyor, integrity'siz harici script
    SQL (database/*.sql)
        ciddi  schema.sql içinde DROP TABLE (backend her başlangıçta çalıştırır, veri silinir)
        uyarı  parola düz metin sütunda, REFERENCES'sız *_id sütunu, PRIMARY KEY'siz tablo

Her ajan rolü aynı arayüzü sunar; S3-05'teki ajan döngüsü (task_runner.py) bunları çağırır:

    CATEGORY, OUTPUT_FILE
    build_prompt(task, context, previous_error=None) -> str
    validate(text, context) -> Validation
    run(task, context, llm, max_attempts=2) -> dict   (TASK_RESULT'a dönüşür)

Tek başına denemek için (üretilmiş bir proje klasörü üzerinde):
    python3 worker-agents/review-agent/role.py --project projects/1 --category backend
    python3 worker-agents/review-agent/role.py --project projects/1 --category backend --model qwen2.5-coder:7b
"""
import argparse
import ast
import inspect
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent

CATEGORY = "review"
OUTPUT_FILE = "review/report.md"      # gerçek ad: review/<incelenen kategori>.md
SERIOUS = "ciddi"
WARNING = "uyarı"
SEVERITIES = (SERIOUS, WARNING)
REVIEWABLE = (".py", ".html", ".htm", ".js", ".sql")
MAX_CODE_IN_PROMPT = 6000              # dosya başına; küçük modellerin bağlamını doldurmasın
MAX_MODEL_COMMENTS = 5
MAX_FEEDBACK_ITEMS = 8

APPROVED = "approved"
CHANGES_REQUESTED = "changes_requested"


@dataclass
class Validation:
    ok: bool
    reason: str = ""
    details: dict = field(default_factory=dict)


@dataclass
class Finding:
    file: str
    line: Optional[int]
    severity: str          # "ciddi" | "uyarı"
    rule: str              # ör. "sql-injection"
    message: str           # sorun (Türkçe, panelde ve raporda görünür)
    fix: str = ""          # nasıl düzeltilir
    source: str = "kontrol"  # "kontrol" (kural) | "model" (LLM yorumu)
    snippet: str = ""      # sorunlu satır (geri bildirimde modele gösterilir)


def _line_text(code: str, line: Optional[int]) -> str:
    if not line:
        return ""
    lines = code.splitlines()
    return lines[line - 1].strip()[:160] if 0 < line <= len(lines) else ""


def _finding(path: str, code: str, line: Optional[int], severity: str, rule: str,
             message: str, fix: str) -> Finding:
    return Finding(path, line, severity, rule, message, fix, snippet=_line_text(code, line))


# ================================================================ Python
JSON_ERRORS = {"Exception", "BaseException", "ValueError", "JSONDecodeError", "TypeError"}
ANY_ERROR = {"Exception", "BaseException"}
WRITE_HANDLERS = ("do_POST", "do_PUT", "do_PATCH", "do_DELETE")
SQL_START_RE = re.compile(r"^\s*(SELECT|INSERT|UPDATE|DELETE|REPLACE|CREATE|DROP|ALTER|WITH)\b",
                          re.IGNORECASE)
VALUE_POSITION_RE = re.compile(r"(['\"]|(=|<|>|\bLIKE|\bIS|\bGLOB)\s*)$", re.IGNORECASE)
SECRET_NAME_RE = re.compile(r"(^|_)(password|passwd|pwd|secret|secret_?key|api_?key|token|"
                            r"private_?key|access_?key)($|_)", re.IGNORECASE)
PERCENT_RE = re.compile(r"%(\([^)]*\))?[sdrif]")
FORMAT_RE = re.compile(r"\{[^{}]*\}")


def _set_parents(tree: ast.AST) -> None:
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            child._parent = node  # type: ignore[attr-defined]


def _parent(node):
    return getattr(node, "_parent", None)


def _enclosing_function(node):
    cur = _parent(node)
    while cur is not None and not isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
        cur = _parent(cur)
    return cur


def _handler_names(handler: ast.ExceptHandler) -> set:
    if handler.type is None:
        return {"BaseException"}
    nodes = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    names = set()
    for n in nodes:
        if isinstance(n, ast.Name):
            names.add(n.id)
        elif isinstance(n, ast.Attribute):
            names.add(n.attr)
    return names


def _inside_try(node, catches: set) -> bool:
    """Düğüm, fonksiyonu içinde `catches`ten birini yakalayan bir try bloğunun içinde mi?"""
    child, cur = node, _parent(node)
    while cur is not None and not isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef,
                                                   ast.Lambda, ast.Module, ast.ClassDef)):
        if isinstance(cur, ast.Try) and child in cur.body:
            if any(_handler_names(h) & catches for h in cur.handlers):
                return True
        child, cur = cur, _parent(cur)
    return False


def _call_name(call: ast.Call) -> str:
    f = call.func
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute):
        return f.attr
    return ""


def _dotted(node) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return ""


def _template(node) -> list:
    """Bir string ifadesini sabit parçalar (str) ve dinamik parçalar (ast düğümü) listesine
    çevirir: f"SELECT * FROM t WHERE id = {x}" -> ["SELECT ... id = ", <x>]."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        parts = []
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                parts.append(v.value)
            elif isinstance(v, ast.FormattedValue):
                parts.append(v.value)
        return parts
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _template(node.left) + _template(node.right)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod) and \
            isinstance(node.left, ast.Constant) and isinstance(node.left.value, str):
        pieces = PERCENT_RE.split(node.left.value)
        # split, grup yakaladığı için araya grup değerlerini de koyar; yalnız metinleri al
        texts = [p for i, p in enumerate(pieces) if i % 2 == 0]
        out = []
        for i, text in enumerate(texts):
            out.append(text)
            if i < len(texts) - 1:
                out.append(node.right)
        return out
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and \
            node.func.attr == "format" and isinstance(node.func.value, ast.Constant) and \
            isinstance(node.func.value.value, str):
        texts = FORMAT_RE.split(node.func.value.value)
        out = []
        for i, text in enumerate(texts):
            out.append(text)
            if i < len(texts) - 1:
                out.append(node)
        return out
    return [node]


def _is_placeholder_expr(node, fn=None) -> bool:
    """", ".join("?" for _ in x) gibi yalnızca ? üreten parça güvenlidir. Değişkense
    (placeholders = ", ".join(...)) fonksiyondaki atamalarına bakılır."""
    if isinstance(node, ast.Name) and fn is not None:
        values = _sql_values(node, fn)
        return bool(values) and values != [node] and all(_is_placeholder_expr(v) for v in values)
    try:
        text = ast.unparse(node)
    except Exception:  # noqa: BLE001
        return False
    return "'?'" in text or '"?"' in text or "'?, '" in text or '"?, "' in text


def _sql_values(node, fn) -> list:
    """execute()'a verilen ilk argüman; değişkense fonksiyondaki atamaları."""
    if not isinstance(node, ast.Name) or fn is None:
        return [node]
    values = []
    for sub in ast.walk(fn):
        if isinstance(sub, ast.Assign) and any(isinstance(t, ast.Name) and t.id == node.id
                                               for t in sub.targets):
            values.append(sub.value)
        elif isinstance(sub, ast.AugAssign) and isinstance(sub.target, ast.Name) and \
                sub.target.id == node.id:
            values.append(sub.value)
    return values or [node]


def _check_sql_injection(path, code, tree) -> list:
    out = []
    seen = set()
    for call in ast.walk(tree):
        if not (isinstance(call, ast.Call) and _call_name(call) in ("execute", "executemany")
                and call.args):
            continue
        fn = _enclosing_function(call)
        for value in _sql_values(call.args[0], fn):
            parts = _template(value)
            dynamic = [i for i, p in enumerate(parts) if not isinstance(p, str)]
            if not dynamic:
                continue
            first_text = next((p for p in parts if isinstance(p, str) and p.strip()), "")
            if not SQL_START_RE.match(first_text):
                continue
            value_pos, ident_pos = False, False
            for i in dynamic:
                if _is_placeholder_expr(parts[i], fn):
                    continue
                before = "".join(p if isinstance(p, str) else "X" for p in parts[:i])
                # açık bir SQL metninin içinde ('%{q}%') ya da =, <, LIKE gibi bir işleçten sonra
                in_quotes = before.count("'") % 2 == 1 or before.count('"') % 2 == 1
                if in_quotes or VALUE_POSITION_RE.search(before):
                    value_pos = True
                else:
                    ident_pos = True
            key = (call.lineno, value_pos, ident_pos)
            if key in seen:
                continue
            seen.add(key)
            if value_pos:
                out.append(_finding(
                    path, code, call.lineno, SERIOUS, "sql-injection",
                    "SQL sorgusuna değer metin birleştirme ile ekleniyor (f-string / + / % / "
                    ".format); kullanıcı girdisiyle SQL injection yapılabilir.",
                    "Değerleri ? parametresiyle ver: cur.execute(\"... WHERE id = ?\", (book_id,))"))
            elif ident_pos:
                out.append(_finding(
                    path, code, call.lineno, WARNING, "dynamic-sql",
                    "SQL'de tablo/sütun adı dinamik olarak ekleniyor.",
                    "Adı izin verilen sabit bir listeyle karşılaştırmadan SQL'e koyma."))
    return out


def _check_dangerous_calls(path, code, tree) -> list:
    out = []
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        name, dotted = _call_name(call), _dotted(call.func)
        if isinstance(call.func, ast.Name) and name in ("eval", "exec"):
            out.append(_finding(path, code, call.lineno, SERIOUS, "eval",
                                f"{name}() ile dinamik kod çalıştırılıyor; girdi koda dönüşebilir.",
                                "eval/exec kullanma; json.loads ya da açık bir eşleme kullan."))
        elif dotted in ("os.system", "os.popen"):
            out.append(_finding(path, code, call.lineno, SERIOUS, "shell",
                                f"{dotted}() kabukta komut çalıştırıyor (komut enjeksiyonu riski).",
                                "subprocess.run([...]) ile argüman listesi ver, shell kullanma."))
        elif any(k.arg == "shell" and isinstance(k.value, ast.Constant) and k.value.value is True
                 for k in call.keywords):
            out.append(_finding(path, code, call.lineno, SERIOUS, "shell",
                                "shell=True ile komut çalıştırılıyor (komut enjeksiyonu riski).",
                                "shell=True kaldır, komutu argüman listesi olarak ver."))
    return out


def _check_secrets_python(path, code, tree) -> list:
    if path.startswith("testing/") or "/test" in path:
        return []
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if not (isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
                and len(node.value.value) >= 4):
            continue
        for t in node.targets:
            name = t.id if isinstance(t, ast.Name) else t.attr if isinstance(t, ast.Attribute) else ""
            if name and SECRET_NAME_RE.search(name) and not re.search(
                    r"(path|file|field|column|header|hash|type|url)$", name, re.IGNORECASE):
                out.append(_finding(path, code, node.lineno, SERIOUS, "hardcoded-secret",
                                    f"'{name}' koda gömülü (parola/anahtar kaynak kodda açıkta).",
                                    "Değeri ortam değişkeninden oku: os.environ.get(...)"))
                break
    return out


def _check_except_blocks(path, code, tree) -> list:
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        names = _handler_names(node)
        if "KeyboardInterrupt" in names or "SystemExit" in names:
            continue
        swallow = all(isinstance(s, ast.Pass) or
                      (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))
                      for s in node.body)
        if node.type is None:
            out.append(_finding(path, code, node.lineno, WARNING, "bare-except",
                                "Çıplak except: tüm hataları (KeyboardInterrupt dahil) yakalıyor.",
                                "Beklenen hatayı yakala: except (ValueError, sqlite3.Error) as exc:"))
        elif swallow:
            out.append(_finding(path, code, node.lineno, WARNING, "swallowed-error",
                                "Hata yakalanıp sessizce yutuluyor (pass); sorun fark edilmez.",
                                "Hatayı logla ya da istemciye hata yanıtı dön."))
    return out


def _methods(tree) -> dict:
    """Sınıf ve modül fonksiyonları: ad -> FunctionDef (aynı ad varsa ilki)."""
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.setdefault(node.name, node)
    return out


def _has_try(fn) -> bool:
    return any(isinstance(n, ast.Try) and n.handlers for n in ast.walk(fn))


def _called_names(fn) -> set:
    names = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            if isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name) and \
                    n.func.value.id == "self":
                names.add(n.func.attr)
            elif isinstance(n.func, ast.Name):
                names.add(n.func.id)
    return names


def _protected(fn, methods: dict, depth: int = 2) -> bool:
    """Fonksiyon ya da çağırdığı yardımcılar (depth seviye) try/except içeriyor mu?"""
    if _has_try(fn):
        return True
    if depth <= 0:
        return False
    return any(_protected(methods[name], methods, depth - 1)
               for name in _called_names(fn) if name in methods and methods[name] is not fn)


def _does_io(fn, methods: dict, depth: int = 2) -> bool:
    """Fonksiyon (ya da yardımcıları) veritabanına yazıyor ya da istek gövdesi okuyor mu?"""
    for n in ast.walk(fn):
        if isinstance(n, ast.Call) and _call_name(n) in ("execute", "executemany", "executescript",
                                                         "loads", "commit"):
            return True
    if depth <= 0:
        return False
    return any(_does_io(methods[name], methods, depth - 1)
               for name in _called_names(fn) if name in methods and methods[name] is not fn)


def _check_handlers(path, code, tree) -> list:
    """http.server handler'larında hata yönetimi."""
    methods = _methods(tree)
    handlers = {name: fn for name, fn in methods.items() if name.startswith("do_")}
    if not handlers:
        return []
    out = []
    unprotected = set()
    for name in WRITE_HANDLERS:
        fn = handlers.get(name)
        if fn is None or _protected(fn, methods) or not _does_io(fn, methods):
            continue
        unprotected.add(name)
        out.append(_finding(
            path, code, fn.lineno, SERIOUS, "missing-error-handling",
            f"{name} içinde hata yönetimi yok: geçersiz JSON ya da veritabanı hatası "
            "(ör. NOT NULL / UNIQUE ihlali) isteği yarıda keser, istemci cevap alamaz.",
            "Gövdeyi okuma ve veritabanı işlemini try/except içine al; geçersiz girdide 400, "
            "beklenmeyen hatada 500 ile JSON {\"error\": ...} döndür."))
    get = handlers.get("do_GET")
    if get is not None and not _protected(get, methods) and _does_io(get, methods):
        out.append(_finding(path, code, get.lineno, WARNING, "missing-error-handling",
                            "do_GET içinde try/except yok; hatalı id ya da veritabanı hatasında "
                            "istek yarıda kalır.",
                            "Hata durumunda 400/404/500 ile JSON hata mesajı dön."))

    # İstek gövdesi json.loads ile korumasız okunuyor mu (handler'da try varsa bile)?
    sites = {}
    for c in ast.walk(tree):
        if isinstance(c, ast.Call) and _call_name(c):
            sites.setdefault(_call_name(c), []).append(c)

    def reach(call, depth=4):
        """(hata yakalanıyor mu, hatanın korumasız ulaştığı do_ handler'ları). Yardımcı
        fonksiyonda try yoksa, çağrıldığı yerlere (birkaç seviye yukarı) bakılır."""
        if _inside_try(call, JSON_ERRORS):
            return True, set()
        fn = _enclosing_function(call)
        if fn is None:
            return True, set()  # modül seviyesi: istek işlenmiyor
        if fn.name.startswith("do_"):
            return False, {fn.name}
        callers = [c for c in sites.get(fn.name, []) if c is not call]
        if depth == 0 or not callers:
            return depth != 0, set()  # hiç çağrılmıyorsa sorun yok
        ok, handlers = True, set()
        for c in callers:
            c_ok, c_handlers = reach(c, depth - 1)
            ok, handlers = ok and c_ok, handlers | c_handlers
        return ok, handlers

    for call in ast.walk(tree):
        if not (isinstance(call, ast.Call) and _call_name(call) == "loads"
                and _dotted(call.func) in ("json.loads", "loads")):
            continue
        ok, handlers = reach(call)
        if ok or (handlers and handlers <= unprotected):
            continue  # yakalanıyor ya da handler zaten "hata yönetimi yok" olarak yazıldı
        out.append(_finding(path, code, call.lineno, SERIOUS, "unchecked-json",
                            "İstek gövdesi json.loads ile try/except olmadan okunuyor; geçersiz "
                            "JSON gönderen istemci sunucuda hataya yol açar.",
                            "try: data = json.loads(body) except ValueError: 400 + "
                            "{\"error\": \"Geçersiz JSON\"} döndür."))

    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and \
                node.value.attr == "headers" and isinstance(node.slice, ast.Constant) and \
                str(node.slice.value).lower() == "content-length":
            out.append(_finding(path, code, node.lineno, WARNING, "content-length",
                                "self.headers['Content-Length'] başlık yoksa hata verir.",
                                "int(self.headers.get('Content-Length', 0)) kullan."))
            break
    return out


def review_python(path: str, code: str) -> list:
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return [_finding(path, code, exc.lineno, SERIOUS, "syntax",
                         f"Python sözdizimi hatası: {exc.msg}", "Dosya derlenebilir olmalı.")]
    _set_parents(tree)
    findings = []
    findings += _check_sql_injection(path, code, tree)
    findings += _check_dangerous_calls(path, code, tree)
    findings += _check_secrets_python(path, code, tree)
    if not (path.startswith("testing/") or "/test" in path):
        findings += _check_handlers(path, code, tree)
    findings += _check_except_blocks(path, code, tree)
    return findings


# ================================================================ HTML / JavaScript
SCRIPT_RE = re.compile(r"(<script\b[^>]*>)(.*?)</script\s*>", re.IGNORECASE | re.DOTALL)
HTML_SINK_RE = re.compile(r"\.(innerHTML|outerHTML)\s*\+?=|\binsertAdjacentHTML\s*\(|"
                          r"\bdocument\.write(ln)?\s*\(")
ESCAPE_CALL_RE = re.compile(r"^\s*[\w$.]*(escape|sanitize|encode|esc|safe|clean)\w*\s*\(",
                            re.IGNORECASE)
SAFE_NAME_RE = re.compile(r"(^|\.)(id|_id|\w+_id|\w+Id|length|count|index|idx|i|j|k|n|total|"
                          r"page|price|year|quantity|qty|amount|stock|age)\s*$")
CONCAT_HTML_RE = re.compile(r"""(['"])[^'"\n]*<[^'"\n]*\1\s*\+\s*([A-Za-z_$][\w$.\[\]]*)""")
JS_SECRET_RE = re.compile(r"""\b(api_?key|apikey|token|secret|password)\b\s*[:=]\s*(['"`])[^'"`\s]{4,}\2""",
                          re.IGNORECASE)


def _skip_string(js: str, i: int, quote: str) -> int:
    j, n = i + 1, len(js)
    while j < n:
        c = js[j]
        if c == "\\":
            j += 2
            continue
        if c == quote:
            return j + 1
        if c == "\n":
            return j
        j += 1
    return n


def template_literals(js: str) -> list:
    """JavaScript'teki şablon metinleri (`...${x}...`): [(başlangıç, metin, [ifadeler])].
    İç içe şablonlar (map içinde `<tr>${r.x}</tr>`) da ayrıca listelenir."""
    out = []
    n = len(js)

    def read_template(i):
        exprs = []
        j = i + 1
        while j < n:
            c = js[j]
            if c == "\\":
                j += 2
                continue
            if c == "`":
                return j + 1, exprs
            if c == "$" and j + 1 < n and js[j + 1] == "{":
                k, depth, start = j + 2, 1, j + 2
                while k < n and depth:
                    ch = js[k]
                    if ch in "'\"":
                        k = _skip_string(js, k, ch)
                        continue
                    if ch == "`":
                        end, sub = read_template(k)
                        out.append((k, js[k:end], sub))
                        k = end
                        continue
                    if ch == "{":
                        depth += 1
                    elif ch == "}":
                        depth -= 1
                    k += 1
                exprs.append(js[start:k - 1])
                j = k
                continue
            j += 1
        return n, exprs

    i = 0
    while i < n:
        c = js[i]
        if c in "'\"":
            i = _skip_string(js, i, c)
            continue
        if c == "/" and js[i + 1:i + 2] == "/":
            nl = js.find("\n", i)
            i = n if nl < 0 else nl
            continue
        if c == "/" and js[i + 1:i + 2] == "*":
            end = js.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        if c == "`":
            end, exprs = read_template(i)
            out.append((i, js[i:end], exprs))
            i = end
            continue
        i += 1
    return sorted(out)


def unsafe_expression(expr: str) -> bool:
    """HTML'e yazılan ${...} ifadesi kaçışsız kullanıcı/sunucu verisi olabilir mi?"""
    e = expr.strip()
    if not e or "`" in e:
        return False  # iç içe şablon ayrıca kontrol edilir
    if ESCAPE_CALL_RE.match(e):
        return False
    if re.fullmatch(r"[\d.\s+\-*/()%]+", e) or re.fullmatch(r"(['\"]).*\1", e):
        return False
    if "API_BASE" in e or SAFE_NAME_RE.search(e):
        return False
    if re.match(r"^(Number|parseInt|parseFloat|Math\.|new Date|String\(\s*\w*id\b)", e):
        return False
    if re.search(r"\.(toFixed|toLocaleString|toLocaleDateString|toLocaleTimeString)\s*\(", e):
        return False
    if re.fullmatch(r"[^?]+\?\s*(['\"])[^'\"]*\1\s*:\s*(['\"])[^'\"]*\2", e):
        return False  # x ? 'Evet' : 'Hayır'
    if ".map(" in e or ".join(" in e:
        return False
    return True


def _line_at(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def review_html(path: str, code: str) -> list:
    findings = []
    scripts = [(m.start(2), m.group(2)) for m in SCRIPT_RE.finditer(code)]
    js_all = "\n".join(s for _, s in scripts)

    # XSS: sunucu verisi escape edilmeden HTML'e yazılıyor
    if HTML_SINK_RE.search(js_all):
        unsafe = []
        for offset, js in scripts:
            for start, text, exprs in template_literals(js):
                if not re.search(r"<[a-zA-Z/]", text):
                    continue
                bad = [e.strip() for e in exprs if unsafe_expression(e)]
                if bad:
                    unsafe.append((offset + start, bad))
            for m in CONCAT_HTML_RE.finditer(js):
                if unsafe_expression(m.group(2)):
                    unsafe.append((offset + m.start(), [m.group(2)]))
        if unsafe:
            unsafe.sort()
            pos, _ = unsafe[0]
            names = []
            for _, bad in unsafe:
                names += [b for b in bad if b not in names]
            shown = ", ".join(names[:4])
            lines = sorted({_line_at(code, p) for p, _ in unsafe})
            findings.append(_finding(
                path, code, _line_at(code, pos), SERIOUS, "xss",
                f"Sunucudan gelen veri escape edilmeden innerHTML ile sayfaya yazılıyor "
                f"({shown}; satır {', '.join(map(str, lines[:6]))}). Kayıtta <script> ya da "
                "<img onerror> olan biri sayfada kod çalıştırabilir (XSS).",
                "Metni textContent ile yaz ya da HTML'e koymadan önce escapeHtml() fonksiyonundan "
                "geçir: const escapeHtml = s => String(s).replace(/[&<>\"']/g, c => "
                "({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[c]));"))

    # fetch hataları
    if re.search(r"\bfetch\s*\(", js_all):
        if not re.search(r"\btry\s*\{", js_all) and not re.search(r"\.catch\s*\(", js_all):
            m = re.search(r"\bfetch\s*\(", code)
            findings.append(_finding(
                path, code, _line_at(code, m.start()) if m else None, SERIOUS, "unhandled-fetch",
                "fetch istekleri hata durumunda yakalanmıyor (try/catch ya da .catch yok); backend "
                "kapalıyken sayfa sessizce bozulur, kullanıcı hiçbir mesaj görmez.",
                "İstekleri try { ... } catch (err) { hata mesajını sayfada göster } içine al."))
        if not re.search(r"\.ok\b|\.status\b", js_all):
            m = re.search(r"\bfetch\s*\(", code)
            findings.append(_finding(
                path, code, _line_at(code, m.start()) if m else None, WARNING, "http-status",
                "Yanıtın durum kodu kontrol edilmiyor; 400/404/500 cevapları başarılı sanılır.",
                "if (!res.ok) { hata mesajı göster } kontrolü ekle."))

    for offset, js in scripts:
        for pattern, label in ((r"\beval\s*\(", "eval()"), (r"\bnew\s+Function\s*\(", "new Function()"),
                               (r"\bset(Timeout|Interval)\s*\(\s*['\"`]", "setTimeout(\"metin\")")):
            m = re.search(pattern, js)
            if m:
                findings.append(_finding(path, code, _line_at(code, offset + m.start()), SERIOUS,
                                         "eval", f"{label} ile metin kod olarak çalıştırılıyor.",
                                         "Fonksiyon referansı ver, metni kod olarak çalıştırma."))
        m = JS_SECRET_RE.search(js)
        if m:
            findings.append(_finding(path, code, _line_at(code, offset + m.start()), SERIOUS,
                                     "hardcoded-secret",
                                     f"'{m.group(1)}' tarayıcı koduna gömülü; sayfayı açan herkes görür.",
                                     "Gizli anahtarı arayüze koyma; gerekiyorsa backend'de tut."))

    for m in re.finditer(r"<script\b[^>]*\bsrc\s*=\s*['\"](https?:)?//[^>]*>", code, re.IGNORECASE):
        if "integrity" not in m.group(0).lower():
            findings.append(_finding(path, code, _line_at(code, m.start()), WARNING,
                                     "external-script",
                                     "Harici script integrity (SRI) olmadan yükleniyor.",
                                     "Harici dosya kullanma ya da integrity=\"sha384-...\" ekle."))
    return findings


# ================================================================ SQL
CREATE_RE = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"\[]?(\w+)[`\"\]]?\s*\(",
                       re.IGNORECASE)
PASSWORD_COL_RE = re.compile(r"^(password|passwd|pass|pwd|sifre|parola)$", re.IGNORECASE)


def _strip_sql_comments(sql: str) -> str:
    """-- ve /* */ yorumlarını aynı uzunlukta boşlukla değiştirir (satır numaraları korunur)."""
    def blank(m):
        return re.sub(r"[^\n]", " ", m.group(0))
    sql = re.sub(r"/\*.*?\*/", blank, sql, flags=re.DOTALL)
    return re.sub(r"--[^\n]*", blank, sql)


def _split_top(body: str) -> list:
    parts, depth, cur = [], 0, []
    for ch in body:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return [p.strip() for p in parts if p.strip()]


def review_sql(path: str, code: str) -> list:
    findings = []
    sql = _strip_sql_comments(code)
    if path.endswith("schema.sql"):
        m = re.search(r"\bDROP\s+TABLE\b", sql, re.IGNORECASE)
        if m:
            findings.append(_finding(path, code, _line_at(sql, m.start()), SERIOUS, "drop-table",
                                     "schema.sql DROP TABLE içeriyor; backend bu dosyayı her "
                                     "başlangıçta çalıştırdığı için tüm veriler silinir.",
                                     "DROP TABLE kaldır; CREATE TABLE IF NOT EXISTS kullan."))
    for m in CREATE_RE.finditer(sql):
        table = m.group(1)
        depth, i = 1, m.end()
        while i < len(sql) and depth:
            depth += {"(": 1, ")": -1}.get(sql[i], 0)
            i += 1
        body = sql[m.end(): i - 1]
        line = _line_at(sql, m.start())
        items = _split_top(body)
        constraints = " ".join(items).upper()
        if "PRIMARY KEY" not in constraints:
            findings.append(_finding(path, code, line, WARNING, "no-primary-key",
                                     f"'{table}' tablosunda PRIMARY KEY yok.",
                                     "id INTEGER PRIMARY KEY AUTOINCREMENT ekle."))
        for item in items:
            first = item.split()[0].strip('`"[]') if item.split() else ""
            if first.upper() in ("PRIMARY", "FOREIGN", "UNIQUE", "CHECK", "CONSTRAINT"):
                continue
            if PASSWORD_COL_RE.match(first):
                findings.append(_finding(path, code, line, WARNING, "plaintext-password",
                                         f"'{table}.{first}' parolayı düz metin olarak saklıyor gibi.",
                                         "Sütunu password_hash yap; parolayı hash'leyerek sakla."))
            if re.fullmatch(r"\w+_id", first, re.IGNORECASE) and "REFERENCES" not in item.upper() \
                    and not re.search(rf"FOREIGN\s+KEY\s*\(\s*{re.escape(first)}\s*\)", constraints,
                                      re.IGNORECASE):
                findings.append(_finding(path, code, line, WARNING, "missing-foreign-key",
                                         f"'{table}.{first}' başka tabloya bağlı görünüyor ama "
                                         "FOREIGN KEY / REFERENCES yok.",
                                         f"{first} INTEGER REFERENCES <tablo>(id) ekle."))
    return findings


# ================================================================ toplu inceleme
def reviewable_files(context: Optional[dict]) -> dict:
    files = (context or {}).get("files") or {}
    return {p: c for p, c in files.items()
            if isinstance(c, str) and p.lower().endswith(REVIEWABLE) and not p.startswith("review/")}


def static_review(files: dict) -> list:
    findings = []
    for path, code in sorted(files.items()):
        low = path.lower()
        if low.endswith(".py"):
            findings += review_python(path, code)
        elif low.endswith((".html", ".htm")):
            findings += review_html(path, code)
        elif low.endswith(".js"):
            findings += review_html(path, f"<script>{code}</script>")
        elif low.endswith(".sql"):
            findings += review_sql(path, code)
    order = {SERIOUS: 0, WARNING: 1}
    return sorted(findings, key=lambda f: (order.get(f.severity, 2), f.file, f.line or 0))


def guess_category(files: Iterable[str]) -> str:
    for path in files:
        top = path.split("/", 1)[0]
        if top in ("database", "backend", "frontend", "testing"):
            return top
    return "code"


def blocking(findings: list) -> list:
    """Görevi geri gönderten bulgular: kuralların bulduğu ciddi sorunlar."""
    return [f for f in findings if f.severity == SERIOUS and f.source == "kontrol"]


# ================================================================ model (LLM)
def _numbered(code: str) -> str:
    return "\n".join(f"{i:4} | {line}" for i, line in enumerate(code.splitlines(), 1))


def build_prompt(task: dict, context: dict, previous_error: Optional[str] = None) -> str:
    """Modelden JSON biçiminde inceleme yorumları istenir."""
    context = context or {}
    files = reviewable_files(context)
    findings = context.get("_findings")
    if findings is None:
        findings = static_review(files)
    requirement = context.get("requirement") or ""
    category = context.get("reviewed_category") or guess_category(files)
    parts = [
        "You are the code review agent in a multi-agent software team.",
        f"Review the {category} code another agent wrote. Look for security vulnerabilities "
        "(SQL injection, XSS, secrets in code, unsafe eval/shell) and missing error handling "
        "(unhandled exceptions, invalid input, failed requests not shown to the user).",
        "",
        f"Project requirement:\n{requirement}" if requirement else "",
    ]
    for path, code in sorted(files.items()):
        lang = {"py": "python", "sql": "sql", "js": "javascript"}.get(path.rsplit(".", 1)[-1], "html")
        text = _numbered(code)
        if len(text) > MAX_CODE_IN_PROMPT:
            text = text[:MAX_CODE_IN_PROMPT] + "\n... (kısaltıldı)"
        parts += [f"File {path} (line numbers on the left):", f"```{lang}", text, "```", ""]
    if findings:
        parts += ["Automatic checks already found these problems (do not repeat them):"]
        parts += [f"- {f.file}:{f.line or '-'} [{f.severity}] {f.message}" for f in findings[:12]]
        parts += [""]
    parts += [
        "Reply with ONLY this JSON object:",
        '{"comments": [{"file": "<file path>", "line": <line number>, "severity": "ciddi" or '
        '"uyarı", "comment": "<the problem, one sentence>", "fix": "<how to fix it, one sentence>"}]}',
        f"Rules: at most {MAX_MODEL_COMMENTS} comments, only real problems you can point to in the "
        "code above with a line number, \"ciddi\" only for security holes or crashes. "
        "Write comment and fix in Turkish, using only Latin letters (no Chinese characters). "
        'If you find nothing new, reply {"comments": []}.',
    ]
    if previous_error:
        parts += ["", f"Your previous answer was rejected because: {previous_error}",
                  "Send the JSON object again."]
    return "\n".join(p for p in parts if p is not None)


def _parse_json(text: str):
    text = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*\n(.*?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if 0 <= start < end:
            try:
                return json.loads(text[start:end + 1])
            except ValueError:
                return None
    return None


def validate(text: str, context: Optional[dict] = None) -> Validation:
    """Modelin cevabı geçerli bir yorum listesi mi? Geçerliyse details["comments"]."""
    data = _parse_json(text)
    if data is None:
        return Validation(False, "cevap JSON değil; yalnızca {\"comments\": [...]} gönder")
    items = data.get("comments") if isinstance(data, dict) else data if isinstance(data, list) else None
    if not isinstance(items, list):
        return Validation(False, "JSON'da \"comments\" listesi yok")
    files = reviewable_files(context)
    only = next(iter(files)) if len(files) == 1 else None
    comments = []
    for item in items[:MAX_MODEL_COMMENTS]:
        if not isinstance(item, dict):
            continue
        comment = str(item.get("comment") or item.get("message") or "").strip()
        if not comment:
            continue
        path = str(item.get("file") or "").strip()
        if path not in files:
            match = [p for p in files if path and (p.endswith(path) or path.endswith(p))]
            path = match[0] if match else only
        if path is None:
            continue
        try:
            line = int(item.get("line")) if item.get("line") not in (None, "") else None
        except (TypeError, ValueError):
            line = None
        severity = str(item.get("severity") or "").lower()
        severity = SERIOUS if severity in ("ciddi", "serious", "critical", "high", "error") else WARNING
        comments.append({"file": path, "line": line, "severity": severity,
                         "comment": comment[:300], "fix": str(item.get("fix") or "").strip()[:300]})
    if items and not comments:
        return Validation(False, "yorumların hiçbirinde geçerli dosya ve açıklama yok")
    return Validation(True, details={"comments": comments})


def _generate(llm: Any, prompt: str) -> str:
    """İnceleme yorumları JSON istenir; istemci destekliyorsa JSON modu açılır."""
    try:
        params = inspect.signature(llm.generate).parameters
    except (TypeError, ValueError):
        params = {}
    if "json_mode" in params:
        return llm.generate(prompt, json_mode=True)
    return llm.generate(prompt)


# ================================================================ rapor ve geri bildirim
def feedback(findings: list, round_no: int = 1) -> str:
    """Kodu yazan ajana giden düzeltme talimatı (görev açıklamasına eklenir)."""
    serious = blocking(findings)
    if not serious:
        return ""
    lines = [f"CODE REVIEW (round {round_no}): the review agent rejected your previous answer "
             "because of the serious problems below. Fix ALL of them, keep everything else that "
             "worked, and send the complete file again."]
    for f in serious[:MAX_FEEDBACK_ITEMS]:
        where = f"{f.file}" + (f" line {f.line}" if f.line else "")
        lines.append(f"- [{where}] {f.message} Düzeltme: {f.fix}"
                     + (f" (satır: `{f.snippet}`)" if f.snippet else ""))
    extra = [f for f in findings if f.source == "model"][:3]
    if extra:
        lines.append("Reviewer notes:")
        lines += [f"- [{f.file}" + (f" line {f.line}" if f.line else "") + f"] {f.message}"
                  + (f" Düzeltme: {f.fix}" if f.fix else "") for f in extra]
    return "\n".join(lines)


def build_report(category: str, findings: list, verdict: str, round_no: int = 1,
                 model: Optional[str] = None, model_note: str = "") -> str:
    serious = blocking(findings)
    title = {"approved": "✅ Onaylandı", "changes_requested": "❌ Düzeltme istendi"}[verdict]
    lines = [f"# Kod incelemesi: {category}", "",
             f"**Sonuç:** {title} · tur {round_no} · {len(serious)} ciddi sorun, "
             f"{sum(1 for f in findings if f.severity == WARNING)} uyarı", ""]
    if verdict == CHANGES_REQUESTED:
        lines += ["Ciddi sorunlar yüzünden görev, yorumlarla birlikte kodu yazan ajana "
                  "düzeltmesi için geri gönderildi.", ""]
    rule_findings = [f for f in findings if f.source == "kontrol"]
    if rule_findings:
        lines += ["## Otomatik kontroller", "", "| Önem | Yer | Sorun | Öneri |",
                  "| --- | --- | --- | --- |"]
        for f in rule_findings:
            where = f"`{f.file}`" + (f":{f.line}" if f.line else "")
            lines.append(f"| {f.severity} | {where} | {f.message.replace('|', '/')} | "
                         f"{f.fix.replace('|', '/')} |")
        lines.append("")
    else:
        lines += ["Otomatik kontroller sorun bulmadı.", ""]
    model_findings = [f for f in findings if f.source == "model"]
    lines += ["## İnceleme yorumları (model)", ""]
    if model_findings:
        lines += ["_Model yorumları bilgi amaçlıdır; görevi geri gönderme kararını yukarıdaki "
                  "otomatik kontroller verir._", ""]
        for f in model_findings:
            where = f"`{f.file}`" + (f":{f.line}" if f.line else "")
            lines.append(f"- **{f.severity}** {where}: {f.message}" + (f" — {f.fix}" if f.fix else ""))
    else:
        lines.append(model_note or "Model ek yorum yazmadı.")
    lines.append("")
    if model:
        lines += [f"_İnceleyen model: {model}_", ""]
    return "\n".join(lines)


# ================================================================ çalıştırma
def run(task: dict, context: dict, llm: Any, max_attempts: int = 2) -> dict:
    """Görevi çalıştırır. Dönen sözlük TASK_RESULT mesajına dönüşür; ek alanlar
    (verdict, findings, serious, warnings, feedback ...) details içine konur."""
    context = dict(context or {})
    files = reviewable_files(context)
    category = context.get("reviewed_category") or guess_category(files)
    round_no = int(context.get("review_round") or 1)
    output = f"review/{category}.md"
    if not files:
        return {"status": "done", "files": {}, "attempts": 1, "error": "",
                "summary": "İncelenecek kod dosyası yok", "verdict": APPROVED, "findings": [],
                "serious": 0, "warnings": 0, "feedback": "", "reviewed_category": category,
                "round": round_no}

    findings = static_review(files)
    context["_findings"] = findings
    model_note, attempts, previous_error = "", 0, None
    model_comments = []
    for attempt in range(1, max_attempts + 1):
        attempts = attempt
        try:
            raw = _generate(llm, build_prompt(task, context, previous_error))
        except Exception as exc:  # noqa: BLE001  Ollama kapalı: inceleme kurallarla yapılır
            model_note = f"Model yorumu alınamadı: {exc}"
            break
        check = validate(raw, context)
        if check.ok:
            model_comments = check.details["comments"]
            break
        previous_error = check.reason
    else:
        model_note = f"Model geçerli yorum üretemedi ({previous_error})."

    for c in model_comments:
        code = files.get(c["file"], "")
        findings.append(Finding(c["file"], c["line"], c["severity"], "model", c["comment"],
                                c["fix"], source="model", snippet=_line_text(code, c["line"])))

    serious = blocking(findings)
    verdict = CHANGES_REQUESTED if serious else APPROVED
    warnings = sum(1 for f in findings if f.severity == WARNING)
    report = build_report(category, findings, verdict, round_no,
                          getattr(llm, "model", None), model_note)
    if serious:
        rules = sorted({f.rule for f in serious})
        summary = (f"{len(serious)} ciddi sorun ({', '.join(rules)}), {warnings} uyarı: "
                   "düzeltme istendi")
    else:
        summary = f"Onaylandı: ciddi sorun yok, {warnings} uyarı" + (
            f", {len(model_comments)} model yorumu" if model_comments else "")
    return {
        "status": "done",
        "files": {output: report},
        "attempts": attempts,
        "error": "",
        "summary": summary,
        "verdict": verdict,
        "findings": [asdict(f) for f in findings],
        "serious": len(serious),
        "warnings": warnings,
        "feedback": feedback(findings, round_no),
        "reviewed_category": category,
        "round": round_no,
        "model_note": model_note,
    }


def load_project(project: Path, category: Optional[str] = None) -> dict:
    files = {}
    for path in sorted(Path(project).rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(project).as_posix()
        if category and not rel.startswith(category + "/"):
            continue
        if rel.lower().endswith(REVIEWABLE) and not rel.startswith(("review/", ".")):
            files[rel] = path.read_text(encoding="utf-8", errors="replace")
    return files


class _NoModel:
    def generate(self, prompt):
        raise RuntimeError("model verilmedi (--model)")


def main(argv=None) -> int:
    """Review ajanını Master'a bağlamadan, üretilmiş bir proje klasörü üzerinde dener."""
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "master-agent"))
    p = argparse.ArgumentParser(description="Code Review Agent'ı tek başına çalıştırır (S4-04).")
    p.add_argument("--project", required=True, help="Proje klasörü, ör. projects/1")
    p.add_argument("--category", choices=("database", "backend", "frontend", "testing"),
                   help="Yalnızca bu klasörü incele (verilmezse hepsi)")
    p.add_argument("--model", help="Ollama modeli (ör. qwen2.5-coder:7b); verilmezse yalnız kurallar")
    p.add_argument("--ollama", help="Ollama adresi")
    p.add_argument("--out", help="Raporun yazılacağı dosya (varsayılan: proje/review/<kategori>.md)")
    args = p.parse_args(argv)

    project = Path(args.project)
    files = load_project(project, args.category)
    if not files:
        print(f"İncelenecek dosya bulunamadı: {project}", file=sys.stderr)
        return 1
    llm: Any = _NoModel()
    if args.model:
        from shared import config
        from llm_client import OllamaClient
        llm = OllamaClient(model=args.model, base_url=args.ollama or config.OLLAMA_HOST, timeout=300)
    category = args.category or guess_category(files)
    result = run({"title": "Kod incelemesi"},
                 {"files": files, "reviewed_category": category}, llm)
    for f in result["findings"]:
        where = f"{f['file']}:{f['line'] or '-'}"
        print(f"[{f['severity']:<5}] {where:<28} {f['message']}")
    print(result["summary"])
    for rel, content in result["files"].items():
        target = Path(args.out) if args.out else project / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        print(f"Rapor: {target}")
    return 0 if result["verdict"] == APPROVED else 2


if __name__ == "__main__":
    sys.exit(main())

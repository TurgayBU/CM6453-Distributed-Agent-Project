"""
Testlerin fonksiyon fonksiyon (metot metot) yazımı (Sprint 5).

Test dosyasının her projede aynı olan kısmını (sunucuyu boş bir portta başlatma, tabloları
kurma, kapatma, istek yardımcıları ve her tablo için geçerli kayıt oluşturan yardımcı)
sözleşmeden KOD yazar. Model her parçada yalnızca o parçanın test metotlarını yazar; önceki
testler ona yalnızca adlarıyla gider. Tam denemelerde testler en uzun adımdı (6 dk) ve test
dosyasının kendisi sık bozuluyordu (OPTIONS cevabını JSON diye okuma, gövdesiz istekle
'geçersiz JSON' testi, test içinden test çağırma, tabloları kurmama).

    prompt_part(contract, part_id, done)      # modele gidecek parça açıklaması
    code, problem = extract_methods(raw, names)
    test_file = assemble(contract, methods)   # iskelet + metotlar = testing/test_app.py
"""
import ast
import re
import textwrap
from typing import Optional

SAMPLE = {"INTEGER": "1", "REAL": "1.5", "BOOLEAN": "False", "DATE": '"2026-01-31"',
          "DATETIME": '"2026-01-31 10:00:00"'}


def _singular(contract: dict, table: str) -> str:
    return next((e["singular"] for e in contract["entities"] if e["name"] == table), table.rstrip("s"))


def creatable(contract: dict) -> list:
    """create endpoint'i olan ve bağlandığı tabloların kaydı da oluşturulabilen tablolar (bunlar
    için create_<tekil>() yardımcısı yazılır). Tam deneme 153207: üye ekleme yazılamamıştı ama
    create_loan yardımcısı yazıldı, her ödünç testi "Member does not exist" ile düştü."""
    tables = {ep["entity"] for ep in contract["endpoints"] if ep["action"] == "create"}
    by_name = {e["name"]: e for e in contract["entities"]}
    changed = True
    while changed:
        changed = False
        for name in list(tables):
            refs = [f["references"] for f in by_name.get(name, {}).get("fields", []) if f.get("references")]
            if any(r not in tables for r in refs):
                tables.discard(name)
                changed = True
    return [e for e in contract["entities"] if e["name"] in tables]


RECORD_TESTS = ("_newest_first", "_search", "_returns_record", "_updates", "_deletes", "_creates")


def unwritable_tests(contract: dict) -> list:
    """Kayıt oluşturulamadığı için yazılamayacak testler (ör. üye eklenemediyse ödünç testleri).
    Liste dönüyor mu ve olmayan id → 404 testleri kayıt gerektirmez, kalır."""
    ok = {e["name"] for e in creatable(contract)}
    eps = contract.get("endpoints") or []
    out = []
    for name, _part, cid, _exp in contract.get("tests") or []:
        ep = next((e for e in eps if e["id"] == cid), None)
        if ep is not None:
            if ep["entity"] not in ok and name.endswith(RECORD_TESTS):
                out.append(name)
            continue
        owner = next((e for e in eps if cid in e.get("errors", [])), None)
        status = next((x["status"] for x in contract.get("errors") or [] if x["id"] == cid), None)
        if owner is not None and owner["entity"] not in ok and status != 404 and \
                owner["action"] in ("create", "update"):
            out.append(name)
    return out


def _message(contract: dict, hid: str) -> str:
    return next((e["message"] for e in contract.get("errors") or [] if e["id"] == hid), "")


def _fixed(contract: dict) -> dict:
    """Çerçevenin (iskeletin) davranışını sınayan testler: {ad: (endpoint ya da None, kaynak)}.
    Bilinmeyen adres, OPTIONS ön kontrolü ve bozuk JSON'u modelin fonksiyonları değil iskelet
    karşılar; bu testleri de kod yazar (tam deneme 111130: model 'cevap boş olur', 'Content-Length
    başlığı olur' sanıp üç testten ikisini yanlış yazmıştı)."""
    out = {}
    lists = [e["path"] for e in contract.get("endpoints") or [] if "<" not in e["path"]]
    sing = {e["name"]: e["singular"] for e in creatable(contract)}
    for name, _part, cid, _expected in contract.get("tests") or []:
        if name.endswith("_unknown_address"):
            msg = _message(contract, cid)
            out[name] = (None, f'''def {name}(self):
    status, data = self.request("GET", "/")
    self.assertEqual(status, 404)
    self.assertEqual((data or {{}}).get("error"), {msg!r})''')
        elif name == "test_OPTIONS_preflight" and lists:
            out[name] = (None, f'''def {name}(self):
    status, headers = self.options({lists[0]!r})
    self.assertEqual(status, 204)
    headers = {{k.lower(): v for k, v in headers.items()}}
    self.assertEqual(headers.get("access-control-allow-origin"), "*")''')
        elif cid and cid == contract.get("json_error"):
            ep = next((e for e in contract["endpoints"] if cid in e["errors"] and
                       name == f"test_{cid}_{e['method'].lower()}_{e['entity']}"), None)
            if ep is None:
                continue
            msg = _message(contract, cid)
            if "<" in ep["path"]:
                if ep["entity"] not in sing:
                    continue
                head = (f"    record = self.create_{sing[ep['entity']]}()\n"
                        f"    path = {ep['path'].split('<')[0]!r} + str(record[\"id\"])\n")
            else:
                head = f"    path = {ep['path']!r}\n"
            out[name] = ((ep["method"], ep["path"]), f'''def {name}(self):
{head}    for raw in (b"not json", b""):
        status, data = self.request_raw({ep["method"]!r}, path, raw)
        self.assertEqual(status, 400)
        self.assertEqual((data or {{}}).get("error"), {msg!r})''')
    return out


def fixed_names(contract: dict) -> set:
    return set(_fixed(contract))


def fixed_methods(contract: dict, available=None) -> list:
    """Kodla yazılan testlerin kaynakları; available verilirse endpoint'i backend'de olmayanlar çıkar."""
    return [src for ep, src in _fixed(contract).values()
            if ep is None or available is None or tuple(ep) in available]


def tests_by_part(contract: dict) -> dict:
    """{P1: [{name, cid, expected}], ...}: modelin yazacağı testler (kodla yazılanlar hariç);
    'all' testleri ilk parçaya."""
    first = contract["parts"][0]["id"] if contract["parts"] else "P1"
    fixed = fixed_names(contract)
    skip = set(unwritable_tests(contract))
    out = {}
    for name, part, cid, expected in contract.get("tests") or []:
        if name in fixed or name in skip:
            continue
        out.setdefault(first if part == "all" else part, []).append(
            {"name": name, "cid": cid, "expected": expected})
    return out


def helper_lines(contract: dict) -> list:
    """Her tablo için create_<tekil>(**alanlar): geçerli bir kayıt oluşturur ve döndürür.
    Bağlantı alanları (book_id) önce bağlı kaydı oluşturur."""
    lines = []
    for ent in creatable(contract):
        sing = ent["singular"]
        lines += [f"    def create_{sing}(self, **fields):",
                  f'        """POST /api/{ent["name"]} with a valid {sing}; returns the created object."""',
                  "        TestAPI.counter += 1",
                  "        n = TestAPI.counter",
                  "        body = {"]
        for f in ent["fields"]:
            if f.get("references"):
                ref = _singular(contract, f["references"])
                has = any(e["name"] == f["references"] for e in creatable(contract))
                value = f"self.create_{ref}()['id'] if '{f['name']}' not in fields else None" if has else "1"
            elif f["type"] == "TEXT":
                limit = int(f.get("max_length") or 200)
                value = f'f"Test {f["name"].replace("_", " ")} {{n}} çğ"[:{limit}]'
            else:
                value = SAMPLE.get(f["type"], '"x"')
            lines.append(f'            "{f["name"]}": {value},')
        lines += ["        }",
                  "        body.update(fields)",
                  f'        status, created = self.request("POST", "/api/{ent["name"]}", body)',
                  f'        self.assertEqual(status, 201, f"create_{sing} failed: {{created}}")',
                  "        return created", ""]
    return lines


def assemble(contract: dict, methods: list, available=None) -> str:
    body = "\n\n".join(textwrap.indent(textwrap.dedent(m).strip(), "    ") for m in methods if m.strip())
    fixed = "\n\n".join(textwrap.indent(m, "    ") for m in fixed_methods(contract, available))
    helpers = "\n".join(helper_lines(contract))
    return f'''"""Tests of the {contract.get("app_name", "App")} API. The class frame and the helpers are generated
from the contract; the test methods are written by the testing agent."""
import http.client
import json
import sqlite3
import threading
import unittest
import urllib.error
import urllib.request
from http.server import HTTPServer

import app


class TestAPI(unittest.TestCase):
    counter = 0

    @classmethod
    def setUpClass(cls):
        try:
            with sqlite3.connect(getattr(app, "DB", "app.db")) as conn:
                conn.executescript(getattr(app, "SCHEMA", ""))
        except sqlite3.Error:
            pass  # the tables already exist
        cls.server = HTTPServer(("127.0.0.1", 0), app.Handler)
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{{cls.port}}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def request_raw(self, method, path, data=None):
        """(status, parsed JSON or None); data is sent as it is (bytes)."""
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={{"Content-Type": "application/json"}})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read()
                status = resp.status
        except urllib.error.HTTPError as exc:
            raw, status = exc.read(), exc.code
        try:
            return status, json.loads(raw) if raw else None
        except ValueError:
            return status, None

    def request(self, method, path, body=None):
        """(status, parsed JSON or None); body is a dict sent as JSON."""
        return self.request_raw(method, path, json.dumps(body).encode() if body is not None else None)

    def options(self, path):
        """(status, headers dict) of an OPTIONS request (the browser's preflight)."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("OPTIONS", path)
            resp = conn.getresponse()
            resp.read()
            return resp.status, dict(resp.getheaders())
        finally:
            conn.close()

{helpers}
    # ==== FRAMEWORK TESTS (generated: unknown address, preflight, invalid JSON) ====

{fixed}

    # ==== TESTS (written by the testing agent) ====

{body}

    # ==== END TESTS ====


if __name__ == "__main__":
    unittest.main()
'''


def prompt_part(contract: dict, part_id: str, done: list) -> str:
    tests = tests_by_part(contract).get(part_id, [])
    part = next((p for p in contract["parts"] if p["id"] == part_id), {"name": part_id})
    eps = [e for e in contract["endpoints"] if e["part"] == part_id]
    helpers = [f"- self.create_{e['singular']}(**fields) -> dict: creates a valid {e['singular']} "
               f"(POST /api/{e['name']}, already asserts 201) and returns the created object itself (it has no "
               f"`status` key; use self.request(\"POST\", ...) when you need the status); pass fields to override values"
               for e in creatable(contract)]
    lines = [
        "You write the test methods of ONE part of a Python unittest file. The test class, the server "
        "start/stop, the table setup and the helpers below are ALREADY written; do not write them.",
        "",
        f"Part {part_id}: {part['name']}",
        *[f"- {e['method']} {e['path']} -> {e['ok'].replace('**', '')}" for e in eps],
        "",
        "Write exactly these methods (each `def <name>(self):`, using self.assert...):",
        *[f"- {t['name']}  ({t['cid']}): {t['expected']}" for t in tests],
        "",
        "Helpers you can use inside the methods:",
        "- self.request(method, path, body=None) -> (status, parsed JSON or None); body is a dict",
        "- self.request_raw(method, path, data) -> (status, parsed JSON or None); data is raw bytes, "
        "e.g. b\"not json\"",
        "- self.options(path) -> (status, headers dict); use it for the OPTIONS test",
        *helpers,
        "",
        *(["Answers: " + "; ".join(f"{e['method']} {e['path']} returns a JSON array (a list, index it with "
                                f"numbers or loop over it), never an object"
                                for e in contract["endpoints"] if e["action"] == "list") + "."]
          if any(e["action"] == "list" for e in contract["endpoints"]) else []),
        "self.request(...) returns a TUPLE: always unpack it, status, body = self.request(...).",
        "For an error test make ONLY that one field invalid; every other field valid (take ids from "
        "the create_ helpers), otherwise another check may answer first.",
        "To test a missing or empty field send a JSON object, e.g. self.request(\"POST\", path, {}) or "
        "{\"field\": \"  \"}; no body at all is invalid JSON and gets a different error.",
        "Use only assert methods that exist in Python 3 unittest (assertEqual, assertIn, assertTrue, "
        "assertIsInstance ...); assertDictContainsSubset does not exist.",
        "",
        "Rules: every test creates the records it needs with the helpers and checks its own ids, never "
        "counts and never fixed ids like 1 (other tests create records too); a test never calls another "
        "test_ method; compare error answers with the exact `error` text; check only what is written "
        "above, not headers or fields the contract does not state.",
    ]
    if done:
        lines += ["", "Tests that already exist (do not write them again): " + ", ".join(done)]
    lines += ["", "Reply with exactly one ```python code block that contains only these methods."]
    return "\n".join(lines)


FENCE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.S)


FRAME_ATTRS = {"request", "request_raw", "options", "base", "port", "server", "counter", "maxDiff",
               "fail", "skipTest", "subTest", "id", "shortDescription", "addCleanup"}


def _known(attr: str, helpers) -> bool:
    return attr in FRAME_ATTRS or attr.startswith("assert") or attr in (helpers or ()) or \
        (helpers is None and attr.startswith("create_"))


def extract_methods(raw: str, names: list, helpers=None) -> tuple:
    """Cevaptan istenen test metotlarını alır (sınıf içinde ya da üst düzeyde yazılmış olabilir).
    Döner: (metot kaynakları listesi, sorun)."""
    text = str(raw or "")
    blocks = FENCE.findall(text)
    source = max(blocks, key=len) if blocks else text
    source = textwrap.dedent(source)
    try:
        tree = ast.parse(source)
    except SyntaxError:
        # metotlar girintili yazılmış olabilir: sınıfın içine koyup dene
        try:
            source = "class _T:\n" + textwrap.indent(source, "    ")
            tree = ast.parse(source)
        except SyntaxError as exc:
            return [], f"kod derlenmiyor (satır {exc.lineno}: {exc.msg})"
    lines = source.splitlines()
    found = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in names and node.name not in found:
            found[node.name] = node
    missing = [n for n in names if n not in found]
    if missing:
        return [], ("istenen test metodu yok: " + ", ".join(missing)
                    + ". Bu adlarla, her biri def <ad>(self): olarak yaz")
    out = []
    for name in names:
        node = found[name]
        if [a.arg for a in node.args.args] != ["self"]:
            return [], f"{name} yalnızca self almalı: def {name}(self):"
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and \
                    isinstance(sub.func.value, ast.Name) and sub.func.value.id == "self" and \
                    sub.func.attr.startswith("test_"):
                return [], (f"{name} başka bir testi çağırıyor (self.{sub.func.attr}()); kayıt için "
                            "create_ yardımcılarını kullan")
        # Testler arasında bilgi taşımak (self.last_created_id gibi) çalışmaz: unittest her test
        # için yeni bir nesne kurar ve sıra garanti değil (tam deneme: 5 test AttributeError ile düştü)
        assigned = {t.attr for sub in ast.walk(node) if isinstance(sub, (ast.Assign, ast.AnnAssign, ast.AugAssign))
                    for t in (sub.targets if isinstance(sub, ast.Assign) else [sub.target])
                    if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self"}
        for sub in ast.walk(node):
            if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name) and sub.value.id == "self" \
                    and isinstance(sub.ctx, ast.Load) and sub.attr not in assigned and not _known(sub.attr, helpers):
                return [], (f"{name} self.{sub.attr} kullanıyor ama bu yok; testler arasında bilgi taşınamaz. "
                            "Gereken kaydı bu testin içinde create_ yardımcısıyla oluştur")
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and \
                    sub.func.attr in ("assertEqual", "assertEquals") and len(sub.args) >= 2:
                a, b = sub.args[0], sub.args[1]
                for x, y in ((a, b), (b, a)):
                    if isinstance(y, ast.Constant) and type(y.value) is int and isinstance(x, ast.Subscript) \
                            and isinstance(x.slice, ast.Constant) and str(x.slice.value).endswith("id"):
                        return [], (f"{name} id'yi sabit bir sayıyla ({y.value}) karşılaştırıyor; başka "
                                    "testler de kayıt oluşturduğu için id bilinemez. create_ yardımcısının "
                                    "döndürdüğü kaydın id'siyle karşılaştır")
        start = node.lineno - 1 - len(node.decorator_list)
        out.append(textwrap.dedent("\n".join(lines[start:node.end_lineno])))
    return out, None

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


RECORD_TESTS = ("_newest_first", "_sorted", "_search", "_returns_record", "_updates", "_deletes", "_creates")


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
        # aynı hata (H1) birden çok endpoint'te: testin adı hangisi olduğunu söyler
        owner = next((e for e in eps if cid in e.get("errors", []) and
                      name == f"test_{cid}_{e['method'].lower()}_{e['entity']}"), None) or \
            next((e for e in eps if cid in e.get("errors", [])), None)
        status = next((x["status"] for x in contract.get("errors") or [] if x["id"] == cid), None)
        if owner is not None and owner["entity"] not in ok and owner["action"] in ("create", "update"):
            out.append(name)   # PUT'un 404 testi de: geçerli gövde kurulamaz, önce gövde denetimi cevap verir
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
    if contract.get("generate_tests", True):
        out.update(_contract_tests(contract, out))
    return out


BAD = {"INTEGER": '"abc"', "REAL": '"abc"', "BOOLEAN": '"abc"', "DATE": '"not-a-date"',
       "DATETIME": '"not-a-date"'}


def _contract_tests(contract: dict, already: dict) -> dict:
    """Sözleşmeden kesin olarak çıkan testler kodla yazılır: liste, sıralama, arama, ekleme,
    ayrıntı, güncelleme, silme, alan denetimleri (zorunlu, uzunluk, tür, bağlı kayıt) ve olmayan
    id. Model yalnızca iş kurallarının (409) testlerini yazar. Tam deneme 171039: kütüphanede
    model 37 testin ~31'ini yazıyordu, testing 10 dk'yı aştı; hatalı testlerin hepsi de yanlış
    varsayımdandı (sabit id, tuple, Content-Length ...)."""
    out = {}
    ok = {e["singular"]: e for e in creatable(contract)}
    sing_of = {e["name"]: e["singular"] for e in contract["entities"]}
    ents = {e["name"]: e for e in contract["entities"]}
    errors = {e["id"]: e for e in contract.get("errors") or []}
    eps = contract.get("endpoints") or []
    for name, _part, cid, _exp in contract.get("tests") or []:
        if name in already:
            continue
        ep = next((e for e in eps if e["id"] == cid), None)
        src = None
        if ep is not None:
            src = _endpoint_test(name, ep, ents[ep["entity"]], sing_of[ep["entity"]] in ok)
        else:
            err = errors.get(cid)
            owner = next((e for e in eps if cid in e.get("errors", []) and
                          name == f"test_{cid}_{e['method'].lower()}_{e['entity']}"), None)
            if err and owner and err.get("check"):
                src = _error_test(name, owner, err, sing_of[owner["entity"]], sing_of[owner["entity"]] in ok)
        if src:
            out[name] = ((ep or owner)["method"], (ep or owner)["path"]), src
    return out


def _base(path: str) -> str:
    return path.split("/<")[0]


def _rows(shape: dict) -> str:
    """Liste cevabından kayıt listesi: sarmalanmışsa {"count": n, "books": [...]} içinden."""
    if shape.get("wrap"):
        count, items = shape["wrap"]
        return (f'    self.assertEqual(data["{count}"], len(data["{items}"]))\n'
                f'    data = data["{items}"]\n')
    return ""


def _endpoint_test(name: str, ep: dict, ent: dict, can_create: bool) -> str:
    s, path = ent["singular"], ep["path"]
    base = _base(path) if "<id>" in path else path
    texts = [f["name"] for f in ent["fields"] if f["type"] == "TEXT" and not f.get("references")]
    shape = ep.get("shape") or {}
    head = f"def {name}(self):\n"
    get = f'    status, data = self.request("GET", "{base}")\n    self.assertEqual(status, 200)\n' + _rows(shape)
    if name.endswith("_returns_array"):
        limit = f'    self.assertLessEqual(len(data), {shape["limit"]})\n' if shape.get("limit") else ""
        return head + (get + "    self.assertIsInstance(data, list)\n" + limit).rstrip()
    if not can_create:
        return None
    if name.endswith("_newest_first"):
        return head + (f"    first = self.create_{s}()\n    second = self.create_{s}()\n" + get +
                       '    ids = [r["id"] for r in data]\n'
                       '    self.assertLess(ids.index(second["id"]), ids.index(first["id"]))')
    if name.endswith("_sorted") and shape.get("order"):
        field = shape["order"][0]
        return head + (f'    tag = str(TestAPI.counter + 1)\n'
                       f'    later = self.create_{s}({field}="Zz sort " + tag)\n'
                       f'    earlier = self.create_{s}({field}="Aa sort " + tag)\n' + get +
                       '    ids = [r["id"] for r in data]\n'
                       '    self.assertLess(ids.index(earlier["id"]), ids.index(later["id"]))\n'
                       f'    values = [str(r["{field}"]).lower() for r in data]\n'
                       '    self.assertEqual(values, sorted(values))')
    if name.endswith("_search") and ep.get("search"):
        field, param = ep["search"][0], shape.get("param") or "q"
        return head + (f'    word = "Zq" + str(TestAPI.counter + 1) + "uniq"\n'
                       f'    record = self.create_{s}({field}=word)\n'
                       f"    self.create_{s}()\n"
                       f'    status, data = self.request("GET", "{base}?{param}=" + word.lower())\n'
                       "    self.assertEqual(status, 200)\n" + _rows(shape) +
                       '    self.assertEqual([r["id"] for r in data], [record["id"]])')
    if name.endswith("_creates"):
        keys = ["id"] + [f["name"] for f in ent["fields"]] + ["created_at"]
        checks = "".join(f'    self.assertEqual(created["{t}"], body["{t}"])\n' for t in texts)
        return head + (f"    body = self.valid_{s}()\n"
                       f'    status, created = self.request("POST", "{base}", body)\n'
                       "    self.assertEqual(status, 201, created)\n"
                       f"    for key in {keys!r}:\n        self.assertIn(key, created)\n" + checks).rstrip()
    if name.endswith("_returns_record"):
        return head + (f"    record = self.create_{s}()\n"
                       f'    status, data = self.request("GET", "{base}/" + str(record["id"]))\n'
                       "    self.assertEqual(status, 200)\n"
                       '    self.assertEqual(data["id"], record["id"])')
    if name.endswith("_updates"):
        dates = [f["name"] for f in ent["fields"] if f["type"] in ("DATE", "DATETIME")]
        change = ""
        if texts:
            change = f'    body["{texts[0]}"] = "Changed çğ"\n'
            check = f'    self.assertEqual(data["{texts[0]}"], "Changed çğ")'
        elif dates:
            change = f'    body["{dates[0]}"] = "2026-02-15"\n'
            check = f'    self.assertTrue(str(data["{dates[0]}"]).startswith("2026-02-15"))'
        else:
            check = '    self.assertEqual(data["id"], record["id"])'
        return head + (f"    record = self.create_{s}()\n"
                       f"    body = self.valid_{s}()\n" + change +
                       f'    status, data = self.request("PUT", "{base}/" + str(record["id"]), body)\n'
                       "    self.assertEqual(status, 200, data)\n" + check)
    if name.endswith("_deletes"):
        return head + (f"    record = self.create_{s}()\n"
                       f'    status, data = self.request("DELETE", "{base}/" + str(record["id"]))\n'
                       "    self.assertEqual(status, 200)\n"
                       '    self.assertEqual(data, {"deleted": record["id"]})\n'
                       f'    status, rows = self.request("GET", "{base}")\n'
                       '    self.assertNotIn(record["id"], [r["id"] for r in rows])')
    return None


def _error_test(name: str, ep: dict, err: dict, sing: str, can_create: bool) -> str:
    base, method = _base(ep["path"]), ep["method"]
    msg, status = err["message"], err["status"]
    head = f"def {name}(self):\n"
    if err["check"] == "not_found":
        if method in ("PUT", "PATCH") and not can_create:
            return None   # geçerli gövde kurulamaz; boş gövdeye backend önce 400 der (tam deneme 140615)
        body = f", self.valid_{sing}()" if method in ("PUT", "PATCH") else ""
        return head + (f'    for bad in ("999999", "abc"):\n'
                       f'        status, data = self.request("{method}", "{base}/" + bad{body})\n'
                       "        self.assertEqual(status, 404)\n"
                       f'        self.assertEqual((data or {{}}).get("error"), {msg!r})')
    if not can_create:
        return None
    field = err.get("field")
    bad = {"required": '"   "', "ref": "999999",
           "max": f'"a" * {int(err.get("limit") or 200) + 1}',
           "type": BAD.get(err.get("type"), '"abc"')}.get(err["check"])
    if not field or bad is None:
        return None
    path = f'"{base}"'
    pre = ""
    if "<" in ep["path"]:
        pre = f"    record = self.create_{sing}()\n"
        path = f'"{base}/" + str(record["id"])'
    return head + (pre + f"    body = self.valid_{sing}()\n"
                   f'    body["{field}"] = {bad}\n'
                   f"    status, data = self.request(\"{method}\", {path}, body)\n"
                   f"    self.assertEqual(status, {status}, data)\n"
                   f'    self.assertEqual((data or {{}}).get("error"), {msg!r})')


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


def text_sample(field: dict) -> str:
    """Bir TEXT alanı için geçerli örnek değerin Python ifadesi (n: sayaç). Yapım 16: 5 harfle sınırlı
    `time` alanına "Test time 1 çğ"[:5] = "Test " gitti; backend sondaki boşluğu kırptı, test düştü.
    Değer sınırda kesilir ve kırpılır; saat/telefon/e-posta gibi alanlara o biçimde değer verilir."""
    name = field["name"].lower()
    limit = int(field.get("max_length") or 200)
    if "time" in name or "hour" in name or "saat" in name:
        sample = 'f"{8 + n % 12:02d}:{n % 60:02d}"'
    elif "phone" in name or "telefon" in name or "tel" == name:
        sample = 'f"555{n:07d}"'
    elif "mail" in name:
        sample = 'f"test{n}@example.com"'
    else:
        sample = f'f"Test {field["name"].replace("_", " ")} {{n}} çğ"'
    return f"{sample}[:{limit}].strip()"


def helper_lines(contract: dict) -> list:
    """Her tablo için valid_<tekil>(**alanlar) (geçerli bir gövde; bağlı kayıtları oluşturur) ve
    create_<tekil>(**alanlar) (POST eder, 201'i denetler, oluşan kaydı döndürür)."""
    lines = []
    ok = {e["name"] for e in creatable(contract)}
    for ent in creatable(contract):
        sing = ent["singular"]
        lines += [f"    def valid_{sing}(self, **fields):",
                  f'        """A valid request body for /api/{ent["name"]}; fields override values."""',
                  "        TestAPI.counter += 1",
                  "        n = TestAPI.counter",
                  "        body = {}"]
        for f in ent["fields"]:
            if f.get("references"):
                ref = _singular(contract, f["references"])
                value = f"self.create_{ref}()['id']" if f["references"] in ok else "1"
                lines.append(f'        if "{f["name"]}" not in fields:')
                lines.append(f'            body["{f["name"]}"] = {value}')
                continue
            if f["type"] == "TEXT":
                value = text_sample(f)
            else:
                value = SAMPLE.get(f["type"], '"x"')
            lines.append(f'        body["{f["name"]}"] = {value}')
        lines += ["        body.update(fields)",
                  "        return body",
                  "",
                  f"    def create_{sing}(self, **fields):",
                  f'        """POST /api/{ent["name"]} with a valid {sing}; returns the created object."""',
                  f'        status, created = self.request("POST", "/api/{ent["name"]}", self.valid_{sing}(**fields))',
                  f'        self.assertEqual(status, 201, f"create_{sing} failed: {{created}}")',
                  "        return created", ""]
    return lines


# ------------------------------------------------------------------ kabul testleri (belgedeki AC tablosu)
# Örnek belge (SLMS) §7: "The testing agent shall turn these into automated tests." Her satır KODLA
# bir API testine çevrilir: adımlardaki tırnaklı değerler eklenir/aranır, beklenen sonuçtaki belge
# mesajları (sözleşmenin hata mesajları, "Book saved.", "2 books found", "No books found.") denetlenir.
# Her test boş bir veritabanıyla başlar (belgedeki sayılar başka testlerin kayıtlarından etkilenmesin).
# API'den denetlenemeyen satır (menü, vurgu) tarayıcıda denetlenir diye atlanır (skip), sebebiyle.
VALUE = re.compile(r'"([^"]*)"|`([^`]*)`')


def _acc_target(contract: dict) -> Optional[dict]:
    """Kabul testlerinin kaydı: sayfadaki formun tablosu, yoksa eklenebilen tek tablo."""
    pages = contract.get("pages") or []
    form = next((b for p in pages for b in p["blocks"] if b["kind"] == "form"), None)
    eps = contract.get("endpoints") or []
    create = next((e for e in eps if e["id"] == form["endpoint"]), None) if form else None
    ok = creatable(contract)
    if create is None:
        if len(ok) != 1:
            return None
        create = next(e for e in eps if e["entity"] == ok[0]["name"] and e["action"] == "create")
    ent = next(e for e in contract["entities"] if e["name"] == create["entity"])
    if ent["name"] not in {e["name"] for e in ok}:
        return None
    field = next((f["name"] for f in ent["fields"] if f["type"] == "TEXT" and f.get("required")
                  and not f.get("references")), None)
    lists = [e for e in eps if e["entity"] == ent["name"] and e["action"] == "list"]
    main = next((e for e in lists if not e.get("reuse")), None)
    recent = next((e for e in lists if e.get("reuse")), None)
    texts = {"saved": None, "found": None, "none": None, "empty_none": False}
    for p in pages:
        for b in p["blocks"]:
            if b["kind"] == "form" and b.get("saved"):
                texts["saved"] = b["saved"]
            if b["kind"] == "search":
                texts.update({k: b.get(k) for k in ("found", "none")}, empty_none=bool(b.get("empty_none")))
    return {"ent": ent, "field": field, "create": create, "main": main, "recent": recent, **texts}


def _acc_values(text: str) -> list:
    return [(m.start(), m.group(1) if m.group(1) is not None else m.group(2)) for m in VALUE.finditer(text)]


def _acc_plan(row: dict, target: dict, contract: dict, done: dict) -> dict:
    """{adds, search, restart, expect: [...]} ya da {"skip": sebep}."""
    steps, expected = row["steps"], row["expected"]
    low, exp_low = steps.lower(), expected.lower()
    same = re.search(r"same result as\s+(\S+?)[\s.(]", expected + " ", re.I)
    base = done.get(same.group(1).rstrip(".,;")) if same else None
    search_at = re.search(r"\b(?:search|find|look up|ara|bul)\b", low)
    values = _acc_values(steps)
    adds = [v for pos, v in values if not search_at or pos < search_at.start()]
    search = None
    if search_at:
        after = [v for pos, v in values if pos > search_at.start()]
        if after:
            search = after[0]
        elif re.search(r"empty field|empty box|nothing", low[search_at.start():]):
            search = ""
        elif "for it" in low and adds:
            search = adds[-1]
    if adds and re.search(r"\b(twice|two times|iki kez|iki kere)\b", low[: search_at.start() if search_at else None]):
        adds.append(adds[-1])   # "Add "Alan Turing" twice"
    long = re.search(r"(\d+)\s*-?\s*character", low)
    if long:
        adds.append("x" * int(long.group(1)))
    if not adds and not search_at and re.search(r"\bempty\b", low):
        adds.append("")
    plan = {"adds": adds, "search": search, "restart": "restart" in low, "expect": []}
    if base:
        plan["adds"] = plan["adds"] or base["adds"]
        plan["expect"] += [e for e in base["expect"] if e[0] in ("count", "sorted", "values")]
    messages = {}
    for e in contract.get("errors") or []:   # aynı mesaj iki kodda: önce yazılan (alan denetimi, 400)
        if e.get("message"):
            messages.setdefault(e["message"], e)
    for msg, err in messages.items():
        if msg in expected and plan["adds"]:
            plan["expect"].append(("error", err["status"], msg))
            if "nothing is saved" in exp_low or "not saved" in exp_low:
                plan["expect"].append(("nothing_saved",))
    quoted = [v for _p, v in _acc_values(expected)]
    if target["saved"] and target["saved"] in expected and plan["adds"]:
        plan["expect"].append(("created",))
    m = re.search(r'saved as\s+"([^"]+)"', expected, re.I)
    if m:
        plan["expect"].append(("saved_as", m.group(1)))
    m = re.search(r'"([^"]+)"\s+is at the top of the recent', expected, re.I)
    if m and (target["recent"] or target["main"]):
        plan["expect"].append(("top_recent", m.group(1)))
    if search is not None:
        n = None
        if target["found"]:
            pattern = re.escape(target["found"]).replace(re.escape("{n}"), r"(\d+)")
            hit = next((re.fullmatch(pattern, q) for q in quoted if re.fullmatch(pattern, q)), None)
            n = int(hit.group(1)) if hit else None
        if n is None and re.search(r"\b(both|all)\b[^.;]*listed", exp_low):
            n = len(plan["adds"])
        if n is not None:
            plan["expect"].append(("count", n))
        if "alphabetic" in exp_low:
            plan["expect"].append(("sorted",))
        if target["none"] and target["none"] in expected:
            plan["expect"].append(("count", 0))
        if "literally" in exp_low and plan["adds"]:
            plan["expect"].append(("values", [plan["adds"][-1]]))
        if "still listed" in exp_low:
            plan["expect"].append(("still_listed",))
        if search == "" and re.search(r"\bno\b[^.;]*\b(listed|shown)", exp_low) and target["empty_none"]:
            return {"skip": "the page lists nothing for an empty search; the API returns every record "
                            "(checked in the browser)"}
    if not plan["expect"] or (plan["search"] is not None and target["main"] is None):
        return {"skip": "checked in the browser: " + expected}
    # Arama satırı kendi kaydını eklemiyor ama sonuç bekliyorsa belge önceki satırların verisine
    # dayanıyordur (AC-3 'Find "ada"' → AC-1'de eklenen "Ada Lovelace"): önceki satırlarda başarıyla
    # eklenenler bu testte de eklenir (her test boş veritabanıyla başlar).
    wants = any(e[0] == "count" and e[1] > 0 for e in plan["expect"]) or \
        any(e[0] in ("values", "still_listed") for e in plan["expect"])
    if plan["search"] is not None and not plan["adds"] and wants and not plan["restart"]:
        seen, carried = set(), []
        for prev in done.values():
            ok = prev["adds"][:-1] if any(e[0] == "error" for e in prev["expect"]) else prev["adds"]
            for value in ok:
                if value.strip().lower() not in seen:
                    seen.add(value.strip().lower())
                    carried.append(value)
        plan["adds"] = carried
    return plan


def _acc_source(name: str, plan: dict, target: dict) -> str:
    s, field = target["ent"]["singular"], target["field"]
    path = target["create"]["path"]
    lines = [f"def {name}(self):"]
    if "skip" in plan:
        return "\n".join(lines + [f"    self.skipTest({plan['skip']!r})"])
    main = target["main"]
    wrap = (main.get("shape") or {}).get("wrap") if main else None
    param = ((main.get("shape") or {}).get("param") or "q") if main else "q"
    lines.append(f"    answers = []")
    if any(e[0] == "nothing_saved" for e in plan["expect"]) and main:
        lines.append(f'    before = self.rows(self.request("GET", {main["path"]!r})[1])')
    if plan["restart"]:
        lines.append(f'    kept = self.create_{s}()')
        lines.append("    self.restart()")
    for value in plan["adds"]:
        lines.append(f"    answers.append(self.request(\"POST\", {path!r}, self.valid_{s}({field}={value!r})))")
    errors = [e for e in plan["expect"] if e[0] == "error"]
    if plan["adds"]:
        if not errors:
            lines.append("    for status, data in answers:")
            lines.append("        self.assertEqual(status, 201, data)")
        else:
            lines.append("    for status, data in answers[:-1]:")
            lines.append("        self.assertEqual(status, 201, data)")
    for e in plan["expect"]:
        if e[0] == "error":
            lines.append(f"    self.assertEqual(answers[-1][0], {e[1]}, answers[-1][1])")
            lines.append(f'    self.assertEqual((answers[-1][1] or {{}}).get("error"), {e[2]!r})')
        elif e[0] == "nothing_saved":
            lines.append(f'    after = self.rows(self.request("GET", {main["path"]!r})[1])')
            lines.append("    self.assertEqual(len(after), len(before))")
        elif e[0] == "created":
            lines.append(f'    self.assertEqual(answers[-1][0], 201, answers[-1][1])')
        elif e[0] == "saved_as":
            lines.append(f'    self.assertEqual(answers[-1][1]["{field}"], {e[1]!r})')
        elif e[0] == "top_recent":
            rec = target["recent"] or main
            lines.append(f'    status, data = self.request("GET", {rec["path"]!r})')
            lines.append("    self.assertEqual(status, 200)")
            lines.append(f'    self.assertEqual(sorted(self.rows(data), key=lambda r: -r["id"])[0]["{field}"], {e[1]!r})'
                         if not target["recent"] else
                         f'    self.assertEqual(self.rows(data)[0]["{field}"], {e[1]!r})')
    if plan["search"] is not None and main:
        query = f'"?{param}=" + urllib.parse.quote({plan["search"]!r})' if plan["search"] else '""'
        lines.append(f'    status, data = self.request("GET", {main["path"]!r} + {query})')
        lines.append("    self.assertEqual(status, 200, data)")
        if wrap:
            lines.append(f'    self.assertEqual(data["{wrap[0]}"], len(data["{wrap[1]}"]))')
        lines.append("    rows = self.rows(data)")
        for e in plan["expect"]:
            if e[0] == "count":
                lines.append(f"    self.assertEqual(len(rows), {e[1]}, rows)")
            elif e[0] == "sorted":
                lines.append(f'    values = [str(r["{field}"]) for r in rows]')
                lines.append("    self.assertEqual(values, sorted(values, key=str.lower))")
            elif e[0] == "values":
                lines.append(f'    self.assertIn({e[1][0]!r}, [r["{field}"] for r in rows])')
            elif e[0] == "still_listed":
                lines.append('    self.assertIn(kept["id"], [r["id"] for r in rows])')
    return "\n".join(lines)


def acceptance_methods(contract: dict) -> list:
    """[(ad, kaynak)] — belgedeki her kabul satırı için bir test (test_AC_1 …)."""
    rows = contract.get("acceptance") or []
    target = _acc_target(contract) if rows else None
    if not rows or target is None or not target["field"]:
        return []
    out, done = [], {}
    for row in rows:
        name = "test_" + re.sub(r"\W+", "_", row["id"]).strip("_")
        plan = _acc_plan(row, target, contract, done)
        if "skip" not in plan:
            done[row["id"]] = plan
        note = re.sub(r"\s+", " ", f'# {row["id"]}: {row["steps"]} -> {row["expected"]}')
        out.append((name, note, _acc_source(name, plan, target)))
    return out


def acceptance_class(contract: dict) -> str:
    methods = acceptance_methods(contract)
    if not methods:
        return ""
    target = _acc_target(contract)
    wrap = ((target["main"] or {}).get("shape") or {}).get("wrap")
    rows = f'data["{wrap[1]}"] if isinstance(data, dict) else data' if wrap else "data"
    s = target["ent"]["singular"]
    body = []
    for name, doc, src in methods:
        body.append(textwrap.indent(doc + "\n" + src, "    "))
    return f'''

class TestAcceptance(unittest.TestCase):
    """Acceptance criteria of the requirement document, checked through the API. Every test starts
    with an empty database."""
    counter = 0
    request_raw = TestAPI.request_raw
    request = TestAPI.request
    valid_{s} = TestAPI.valid_{s}
    create_{s} = TestAPI.create_{s}

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.mkdtemp()
        cls.original_db = getattr(app, "DB", "app.db")
        cls.start()

    @classmethod
    def start(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), app.Handler)
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{{cls.port}}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        app.DB = cls.original_db
        shutil.rmtree(cls.folder, ignore_errors=True)

    def setUp(self):
        TestAcceptance.counter += 1
        app.DB = os.path.join(self.folder, f"acceptance{{TestAcceptance.counter}}.db")
        with sqlite3.connect(app.DB) as conn:
            conn.executescript(getattr(app, "SCHEMA", ""))

    def restart(self):
        """Stops the server and starts it again on the same database (the data must stay)."""
        type(self).server.shutdown()
        type(self).server.server_close()
        type(self).start()

    @staticmethod
    def rows(data):
        return {rows}

{chr(10).join(body)}
'''


def assemble(contract: dict, methods: list, available=None) -> str:
    body = "\n\n".join(textwrap.indent(textwrap.dedent(m).strip(), "    ") for m in methods if m.strip())
    fixed = "\n\n".join(textwrap.indent(m, "    ") for m in fixed_methods(contract, available))
    helpers = "\n".join(helper_lines(contract))
    return f'''"""Tests of the {contract.get("app_name", "App")} API. The class frame and the helpers are generated
from the contract; the test methods are written by the testing agent."""
import http.client
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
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
{acceptance_class(contract)}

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
               f"\n- self.valid_{e['singular']}(**fields) -> dict: a valid request body for /api/{e['name']} "
               f"(linked records are created); change one field to make it invalid"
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
        "Fields of each table (use only these names; ids and created_at come from the server):",
        *[f"- {e['name']}: " + ", ".join(f"{f['name']} ({f['type']})" for f in e["fields"])
          for e in contract.get("entities") or []],
        "For a rule test start from a valid body (self.valid_...(field=value)) and change only the fields "
        "the rule is about.",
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


def contract_problem(name: str, node, contract: dict) -> Optional[str]:
    """Model yazımı testin sözleşmeye uyması: yalnızca sözleşmedeki alan adları ve (kural testinde)
    sözleşmedeki hata mesajı. Yapım 17: model 'date' ve 'time' yerine 'date_time' uydurdu ve
    "Party size cannot exceed table capacity" yerine "Party size exceeds table capacity" yazdı."""
    fields = {f["name"] for e in contract.get("entities") or [] for f in e.get("fields") or []}
    known = fields | {"id", "created_at", "error", "detail", "deleted"}
    used = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Dict):
            used |= {k.value for k in sub.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
        elif isinstance(sub, ast.Subscript) and isinstance(sub.slice, ast.Constant) and \
                isinstance(sub.slice.value, str):
            used.add(sub.slice.value)
        elif isinstance(sub, ast.Call) and sub.keywords and isinstance(sub.func, ast.Attribute) and \
                sub.func.attr.startswith(("create_", "valid_")):
            used |= {k.arg for k in sub.keywords if k.arg}
    unknown = sorted(u for u in used - known if re.fullmatch(r"[a-z][a-z0-9_]*", u))
    if unknown:
        return (f"{name} sözleşmede olmayan alan kullanıyor: {', '.join(unknown)}. Kullanılabilecek alanlar: "
                f"{', '.join(sorted(fields))}. Geçerli gövde için self.valid_...(alan=değer) kullan")
    hid = re.match(r"test_(H\d+)_", name)
    message = _message(contract, hid.group(1)) if hid else ""
    texts = {sub.value for sub in ast.walk(node) if isinstance(sub, ast.Constant) and isinstance(sub.value, str)}
    if message and "error" in texts | used and message not in texts:
        return (f"{name} hata mesajını sözleşmedekinden farklı yazıyor; sözleşmedeki mesaj birebir şu: "
                f"\"{message}\"")
    return None


def extract_methods(raw: str, names: list, helpers=None, contract: Optional[dict] = None) -> tuple:
    """Cevaptan istenen test metotlarını alır (sınıf içinde ya da üst düzeyde yazılmış olabilir).
    contract verilirse alan adları ve hata mesajı sözleşmeyle denetlenir.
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
        if contract:
            problem = contract_problem(name, node, contract)
            if problem:
                return [], problem
        start = node.lineno - 1 - len(node.decorator_list)
        out.append(textwrap.dedent("\n".join(lines[start:node.end_lineno])))
    return out, None

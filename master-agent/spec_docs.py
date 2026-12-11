"""
Sprint 5: Master'ın belge seti (spec). Model gereksinimden yalnızca kısa bir analiz çıkarır
(tablolar, alanlar, işlemler, iş kuralları); belgelerin geri kalanı bu analizden KODLA
yazılır. Böylece belgeler birbiriyle her zaman tutarlıdır: bir ad, adres, durum kodu ya da
hata metni yalnızca ortak sözleşmede tanımlanır, ajan belgeleri ona kimlikle atıf yapar.

    contract = build_contract(analysis, parts)        # parts: build_plan.features_from(...)
    docs = render_docs(contract)                      # {"00-contract.md": ..., "01-database.md": ...}
    spec_for(docs, "backend")                         # ajana gidecek metin: sözleşme + kendi belgesi

Belgeler İngilizce (küçük modeller İngilizce talimata daha iyi uyuyor).
"""
import re
import sys
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import page_spec  # noqa: E402

PORT = 9000
API_BASE = f"http://localhost:{PORT}"
DOC_FILES = {"contract": "00-contract.md", "database": "01-database.md", "backend": "02-backend.md",
             "frontend": "03-frontend.md", "testing": "04-testing.md"}
OUT_OF_SCOPE = {
    "update": "editing or updating records", "view": "a separate detail view of a single record",
    "delete": "deleting records",
}
ALWAYS_OUT = (("user accounts, login or permissions", ("login", "giriş", "giris", "şifre", "sifre",
                                                        "password", "account", "hesap", "yetki")),
              ("pagination", ("page", "sayfa")),
              ("search and filtering", SEARCH_WORDS := ("search", "find", "filter", "ara", "bul", "filtre")),
              ("file uploads", ("upload", "yükle", "yukle", "dosya")),
              ("confirmation dialogs", ("confirm", "onay")))


# Kısa Türkçe kökler yalnızca fiil biçimleriyle eşleşir: "ara" arasın/arayabilsin/arama'dır ama
# "arayüz", "araba", "aralık" değildir (proje 9: "Arayüz modern olsun" aramayı açtı, arama SQL'i
# bozuk yazıldı ve integration düştü); "bul" da "bulut" değildir.
VERB_ENDINGS = ("", "ma", "mak", "ması", "sın", "sin", "sun", "yın", "ın", "un", "r", "ar", "ur", "nır",
                "nsın", "nabil", "nabilsin", "abil", "abilsin", "yabil", "yabilsin", "abilir", "yabilir",
                "unabil", "unabilsin", "unsun", "unur", "acak", "yacak", "yıp", "ıp", "up", "yan", "an",
                "n", "nan", "yarak", "arak", "yor", "ıyor", "uyor", "dı", "du", "yalım", "alım")


def _matches(word: str, key: str) -> bool:
    if len(key) > 3:
        return word.startswith(key)
    return any(word == key + end for end in VERB_ENDINGS)


def mentions(requirement: str, words) -> bool:
    text = str(requirement or "").replace("İ", "i").replace("I", "ı").lower()
    found = re.findall(r"[a-zçğıöşü]+", text)
    return any(_matches(w, k) for w in found for k in words)
TYPE_CHECK = {"INTEGER": "an integer", "REAL": "a number", "BOOLEAN": "true or false",
              "DATE": "a date (YYYY-MM-DD)", "DATETIME": "a date and time (YYYY-MM-DD HH:MM:SS)"}
EXAMPLE = {"TEXT": "\"Example\"", "INTEGER": "1", "REAL": "1.5", "BOOLEAN": "true",
           "DATE": "\"2026-01-31\"", "DATETIME": "\"2026-01-31 10:00:00\""}


# "-ies" ile biten ama tekili "-ie" olan sözcükler (movies → movie, 'movy' değil; 11 Ara film listesi denemesi)
IE_WORDS = ("movie", "cookie", "zombie", "rookie", "pie", "tie", "lie", "selfie", "calorie", "smoothie",
            "goalie", "newbie", "freebie", "genie", "hoodie", "brownie", "prairie", "sortie", "auntie", "bootie")


def singular(name: str) -> str:
    for word in IE_WORDS:
        if name == word + "s" or name.endswith("_" + word + "s"):
            return name[:-1]
    for suffix, repl in (("ies", "y"), ("sses", "ss"), ("ches", "ch"), ("shes", "sh"), ("xes", "x"), ("s", "")):
        if name.endswith(suffix) and len(name) > len(suffix) + 1:
            return name[: -len(suffix)] + repl
    return name


def label(name: str) -> str:
    return name.replace("_", " ").capitalize()


def kebab(name: str) -> str:
    return name.replace("_", "-")


# ------------------------------------------------------------------ sözleşme
def build_contract(analysis: dict, parts: list, requirement: str = "") -> dict:
    """Analiz (tablolar, alanlar, işlemler, kurallar) + parçalar → sözleşme sözlüğü.
    Kimlikler: P (parça), E (endpoint), H (hata), U (ekran öğesi), R (iş kuralı)."""
    entities = []
    by_singular = {}
    for name, fields in analysis["entities"].items():
        ent = {"name": name, "singular": analysis.get("singulars", {}).get(name) or singular(name),
               "fields": [dict(f) for f in fields]}
        by_singular[ent["singular"]] = name
        entities.append(ent)
    for ent in entities:  # <tekil>_id alanı başka tabloya bağlantıdır (ör. loans.book_id → books)
        for f in ent["fields"]:
            m = re.fullmatch(r"(\w+)_id", f["name"])
            if m and (m.group(1) in by_singular or m.group(1) + "s" in analysis["entities"]):
                f["type"] = "INTEGER"
                f["references"] = by_singular.get(m.group(1)) or m.group(1) + "s"
            f.setdefault("required", True)
            if f["type"] == "TEXT":
                f.setdefault("max_length", 200 if f["required"] else 2000)
    ents = {e["name"]: e for e in entities}
    actions = {(o["entity"], o["action"]) for o in analysis["operations"]}

    errors, error_ids = [], {}

    def error(key, status, when, message, **meta):
        """meta: field/check (required, max, type, ref) — sözleşme testleri bundan kodla yazılır."""
        if key not in error_ids:
            error_ids[key] = f"H{len(errors) + 1}"
            errors.append({"id": error_ids[key], "status": status, "when": when, "message": message, **meta})
        return error_ids[key]

    error("json", 400, "The request body is not a valid JSON object", "Invalid JSON")
    validation = {}
    for ent in entities:
        ids = []
        if not any((ent["name"], a) in actions for a in ("create", "update")):
            continue
        for f in ent["fields"]:
            lbl = label(f["name"])
            given = f.get("messages") or {}   # gereksinimde birebir yazan mesajlar (build_plan.exact_message)
            if f["type"] == "TEXT":
                if f["required"]:
                    ids.append(error(f"{ent['name']}.{f['name']}.required", 400,
                                     f"`{f['name']}` is missing, not text, or empty after trimming spaces",
                                     given.get("required") or f"{lbl} is required", field=f["name"],
                                     check="required"))
                ids.append(error(f"{ent['name']}.{f['name']}.max", 400,
                                 f"`{f['name']}` is longer than {f['max_length']} characters",
                                 given.get("too_long") or f"{lbl} must be at most {f['max_length']} characters",
                                 field=f["name"], check="max", limit=f["max_length"]))
            else:
                ids.append(error(f"{ent['name']}.{f['name']}.type", 400,
                                 f"`{f['name']}` is " + ("missing or " if f["required"] else "")
                                 + f"not {TYPE_CHECK.get(f['type'], 'valid')}",
                                 given.get("invalid") or f"{lbl} must be {TYPE_CHECK.get(f['type'], 'valid')}",
                                 field=f["name"], check="type", type=f["type"]))
            if f.get("references"):
                ids.append(error(f"{ent['name']}.{f['name']}.ref", 400,
                                 f"no {singular(f['references'])} has this `{f['name']}`",
                                 f"{label(singular(f['references']))} does not exist", field=f["name"],
                                 check="ref"))
        validation[ent["name"]] = ids
    not_found = {e["name"]: error(f"{e['name']}.404", 404,
                                  f"the id is not an integer or no {e['singular']} has this id",
                                  f"{label(e['singular'])} not found", check="not_found")
                 for e in entities if any((e["name"], a) in actions for a in ("view", "update", "delete"))}
    rules = []
    for i, r in enumerate(analysis.get("rules") or [], 1):
        hid = error(f"rule{i}", 409, r["rule"], r["error"])
        rules.append({"id": f"R{i}", **r, "error_id": hid})
    unknown = error("unknown", 404, "Any address that is not listed below (`/`, `/favicon.ico`, ...)", "Not found")
    server = error("server", 500, "Unexpected database error", "Server error")

    # Arama yalnızca gereksinim istiyorsa: başlığında arama geçen liste işlemleri (yoksa ilk liste)
    searchable = set()
    if mentions(requirement, SEARCH_WORDS):
        lists = [o for o in analysis["operations"] if o["action"] == "list"]
        searchable = {o["entity"] for o in lists if mentions(o.get("title", ""), SEARCH_WORDS)} or \
            {lists[0]["entity"]} if lists else set()
    endpoints, e_ids = [], {}
    part_rows = []
    for no, part in enumerate(parts, 1):
        pid = f"P{no}"
        ent = ents[part["resource"]]
        eps = []
        for action in part["actions"]:
            base = f"/api/{ent['name']}"
            rule_ids = [r["error_id"] for r in rules if r["entity"] == ent["name"] and r["action"] == action]
            shape = (analysis.get("list_options") or {}).get(ent["name"]) or {}
            if action == "list" and shape:
                # Gereksinim liste ucunu ayrıntılı tarif ediyor (örnek belge SLMS): arama parametresi,
                # sıralama, {"count", "books"} cevabı. Bunları iskelet kodla uygular.
                texts = [f["name"] for f in ent["fields"] if f["type"] == "TEXT" and not f.get("references")]
                ep = {"method": "GET", "path": base, "errors": [],
                      "shape": {"param": shape.get("param"), "fields": texts, "order": shape.get("order") or ["id", "desc"],
                                "limit": None, "wrap": shape.get("wrap")}}
                ep["ok"] = _list_ok(ent, ep["shape"])
                if shape.get("param") and texts:
                    ep["search"] = texts
            elif action == "list":
                ep = {"method": "GET", "path": base, "ok": "200, an **array** of "
                      f"{label(ent['singular'])} objects, newest first (`id` descending); `[]` when empty",
                      "errors": []}
                texts = [f["name"] for f in ent["fields"] if f["type"] == "TEXT"]
                if ent["name"] in searchable and texts:
                    ep["search"] = texts
                    ep["ok"] += (f"; with `?q=<text>` only the records whose {' or '.join('`' + t + '`' for t in texts)} "
                                 "contains the text (case-insensitive)")
            elif action == "create":
                ep = {"method": "POST", "path": base, "body": [f["name"] for f in ent["fields"]],
                      "ok": f"201, the created {label(ent['singular'])} object",
                      "errors": [error_ids["json"]] + validation.get(ent["name"], []) + rule_ids}
            elif action == "view":
                ep = {"method": "GET", "path": base + "/<id>", "ok": f"200, the {label(ent['singular'])} object",
                      "errors": [not_found[ent["name"]]]}
            elif action == "update":
                ep = {"method": "PUT", "path": base + "/<id>", "body": [f["name"] for f in ent["fields"]],
                      "ok": f"200, the updated {label(ent['singular'])} object",
                      "errors": [error_ids["json"]] + validation.get(ent["name"], [])
                      + [not_found[ent["name"]]] + rule_ids}
            else:
                ep = {"method": "DELETE", "path": base + "/<id>", "ok": '200, `{"deleted": <id>}`',
                      "errors": [not_found[ent["name"]]] + rule_ids}
            ep.update(id=f"E{len(endpoints) + 1}", part=pid, entity=ent["name"], action=action)
            endpoints.append(ep)
            e_ids[(ent["name"], action)] = ep["id"]
            eps.append(ep["id"])
            for x in (shape.get("extra") or []) if action == "list" else []:
                # aynı tablonun başka bir liste adresi (ör. /api/books/recent): aynı liste fonksiyonu,
                # iskelet en yeni önce sıralayıp sınırlar
                sub = {"order": ["id", "desc"], "limit": x.get("limit"), "wrap": shape.get("wrap"),
                       "param": None, "fields": []}
                extra = {"method": "GET", "path": f"{base}/{x['path']}", "errors": [], "shape": sub,
                         "ok": _list_ok(ent, sub), "reuse": ep["id"],
                         "id": f"E{len(endpoints) + 1}", "part": pid, "entity": ent["name"], "action": "list"}
                endpoints.append(extra)
                eps.append(extra["id"])
        part_rows.append({"id": pid, "no": no, "name": part["name"], "entity": ent["name"],
                          "actions": list(part["actions"]), "endpoints": eps,
                          "ui": " ".join(o.get("ui", "") for o in analysis["operations"]
                                         if o["entity"] == ent["name"] and o["action"] in part["actions"]).strip()})

    ui, u_part = [], {}

    def element(part, what, selector):
        ui.append({"id": f"U{len(ui) + 1}", "part": part, "what": what, "selector": selector})
        return ui[-1]["id"]

    ui_of = {}
    for row in part_rows:
        ent = ents[row["entity"]]
        s, n = kebab(ent["singular"]), kebab(ent["name"])
        ids = []
        for action in row["actions"]:
            if action == "list":
                ids.append(element(row["id"], f"{label(ent['name'])} list (`<ul>`); each record is "
                           f'`<li class="{s}" data-id="<id>">`', f"#{n}-list"))
                if ent["name"] in searchable:
                    ids.append(element(row["id"], "Search box; typing reloads the list with `?q=`",
                                       f"#{n}-search"))
                ids.append(element(row["id"], f"Empty list text: `No {ent['name'].replace('_', ' ')} yet`",
                                   f"#{n}-empty"))
            elif action == "create":
                inputs = ", ".join(f"`#{s}-{kebab(f['name'])}`" for f in ent["fields"])
                ids.append(element(row["id"], f"Add form with one input per field ({inputs}) and an Add button",
                                   f"#{s}-form, #{s}-submit"))
            elif action == "view":
                ids.append(element(row["id"], f"Show button on every record; details appear in `#{s}-details`",
                                   f"button.{s}-view"))
            elif action == "update":
                ids.append(element(row["id"], f"Edit button on every record; it fills `#{s}-form` and the "
                                   "next submit updates (PUT) that record", f"button.{s}-edit"))
            else:
                ids.append(element(row["id"], "Delete button on every record", f"button.{s}-delete"))
        ui_of[row["id"]] = ids
        row["ui_ids"] = ids
    error_el = element("all", "Error text (the `error` message of the API, or `Cannot reach the server`)",
                       "#error-message")

    out = [f"{OUT_OF_SCOPE[a]} for {e['name']}" for e in entities for a in ("view", "update", "delete")
           if (e["name"], a) not in actions]
    out += [text for text, words in ALWAYS_OUT if not mentions(requirement, words)]
    contract = {"requirement": requirement or analysis.get("requirement", ""),
                "app_name": analysis.get("app_name") or "App", "entities": entities, "parts": part_rows,
                "endpoints": endpoints, "errors": errors, "rules": rules, "ui": ui, "error_element": error_el,
                "unknown_error": unknown, "server_error": server, "json_error": error_ids["json"],
                "not_found": not_found, "out_of_scope": out}
    # belge sayfaları, sayfa metinlerini ve kabul testlerini birebir yazdıysa (SLMS örneği): kod okur
    contract["pages"] = page_spec.resolve_pages(page_spec.pages_from(contract["requirement"]), contract)
    contract["texts"] = page_spec.texts_from(contract["requirement"])
    contract["acceptance"] = page_spec.acceptance_from(contract["requirement"])
    contract["schema_sql"] = _schema_sql(contract)  # backend iskeleti ve database belgesi aynı SQL'i kullanır
    contract["tests"] = [list(r) for r in test_rows(contract)]  # testing belgesi ve test iskeleti
    return contract


# ------------------------------------------------------------------ yardımcılar
def _schema_sql(contract: dict) -> str:
    out = []
    for ent in contract["entities"]:
        cols = ["    id INTEGER PRIMARY KEY AUTOINCREMENT"]
        fks = []
        for f in ent["fields"]:
            kind = {"BOOLEAN": "INTEGER", "DATE": "TEXT", "DATETIME": "TEXT"}.get(f["type"], f["type"])
            col = f"    {f['name']} {kind}"
            if f["required"]:
                col += " NOT NULL"
            elif f["type"] == "TEXT":
                col += " NOT NULL DEFAULT ''"
            elif f["type"] == "BOOLEAN":
                col += " NOT NULL DEFAULT 0"
            if f["type"] == "TEXT":
                check = f"length({f['name']}) <= {f['max_length']}"
                if f["required"]:
                    check = f"length(trim({f['name']})) BETWEEN 1 AND {f['max_length']}"
                col += f" CHECK ({check})"
            cols.append(col)
            if f.get("references"):
                fks.append(f"    FOREIGN KEY ({f['name']}) REFERENCES {f['references']}(id)")
        # created_at veritabanının işi: model INSERT'e created_at = NULL koysa bile kayıt bozulmasın
        # (proje 10: 'NOT NULL constraint failed: members.created_at', iki deneme gitti)
        cols.append("    created_at TEXT DEFAULT CURRENT_TIMESTAMP")
        out.append(f"CREATE TABLE IF NOT EXISTS {ent['name']} (\n" + ",\n".join(cols + fks) + "\n);")
        out.append(f"CREATE TRIGGER IF NOT EXISTS {ent['name']}_created_at AFTER INSERT ON {ent['name']}\n"
                   f"WHEN NEW.created_at IS NULL BEGIN\n"
                   f"    UPDATE {ent['name']} SET created_at = CURRENT_TIMESTAMP WHERE id = NEW.id;\nEND;")
    return "\n\n".join(out)


def _object_example(ent: dict) -> str:
    items = ['"id": 1'] + [f'"{f["name"]}": {EXAMPLE.get(f["type"], "...")}' for f in ent["fields"]]
    items.append('"created_at": "2026-01-31 10:00:00"')
    return "{" + ", ".join(items) + "}"


def _field_rule(f: dict) -> str:
    if f["type"] == "TEXT":
        req = "required, 1-" if f["required"] else "optional (default `''`), at most "
        return f"TEXT, {req}{f['max_length']} characters, spaces at both ends are trimmed"
    rule = f"{f['type']}, {'required' if f['required'] else 'optional'}"
    if f.get("references"):
        rule += f", must be the id of an existing {singular(f['references'])}"
    return rule


def _err(contract: dict, hid: str) -> dict:
    return next(e for e in contract["errors"] if e["id"] == hid)


def _ep_line(ep: dict) -> str:
    return f"`{ep['method']} {ep['path']}`"


# ------------------------------------------------------------------ belgeler
def render_contract(c: dict) -> str:
    lines = [f"# 00 · Shared contract — {c['app_name']}", "",
             f"> Requirement: **{c['requirement']}**", ">",
             "> This is the single source of truth for every agent. Names, fields, addresses, status "
             "codes and error messages are defined **only here**; the agent documents refer to them by "
             "id (`P1`, `E2`, `H3`, `U4`, `R1`). Anything that is not in this contract is not built.", "",
             "## 1. Scope", "", "| Id | Part | Endpoints | Screen |", "|---|---|---|---|"]
    for p in c["parts"]:
        lines.append(f"| **{p['id']}** | {p['name']} | {', '.join(p['endpoints'])} | {', '.join(p['ui_ids'])} |")
    lines += ["", "**Out of scope (do not build):** " + "; ".join(c["out_of_scope"]) + ".", "",
              "## 2. Data", ""]
    for ent in c["entities"]:
        lines += [f"**Table `{ent['name']}`** ({label(ent['singular'])} records)", "",
                  "| Field | Rule |", "|---|---|", "| `id` | INTEGER, primary key, set by the database |"]
        lines += [f"| `{f['name']}` | {_field_rule(f)} |" for f in ent["fields"]]
        lines += ["| `created_at` | TEXT `YYYY-MM-DD HH:MM:SS`, set by the database |", "",
                  f"{label(ent['singular'])} object (JSON), exactly these keys:", "", "```json",
                  _object_example(ent), "```", ""]
    lines += ['Every error answer is `{"error": "<message>"}` with the message from §3.', "",
              "## 3. API", "",
              f"Base address `{API_BASE}`. Every answer is JSON with `Content-Type: application/json` and "
              "`Access-Control-Allow-Origin: *`.", "",
              "| Id | Part | Request | Success | Errors |", "|---|---|---|---|---|"]
    for ep in c["endpoints"]:
        body = f" body `{{{', '.join(repr(b).replace(chr(39), chr(34)) + ': ...' for b in ep['body'])}}}`" \
            if ep.get("body") else ""
        lines.append(f"| **{ep['id']}** | {ep['part']} | {_ep_line(ep)}{body} | {ep['ok']} | "
                     f"{', '.join(ep['errors']) or '-'} |")
    lines += ["", "**Error messages** (use the text exactly; the frontend and the tests rely on it)", "",
              "| Id | Status | When | `error` text |", "|---|---|---|---|"]
    lines += [f"| {e['id']} | {e['status']} | {e['when']} | `{e['message']}` |" for e in c["errors"]]
    if c["rules"]:
        lines += ["", "**Business rules**", ""]
        lines += [f"- **{r['id']}** ({r['action']} on `{r['entity']}`): {r['rule']} → {r['error_id']}"
                  for r in c["rules"]]
    lines += ["", "**Common rules**",
              "- `OPTIONS` (the browser's preflight) answers `204` with no body on every address, with "
              "`Access-Control-Allow-Methods: GET, POST, PUT, DELETE, OPTIONS` and "
              "`Access-Control-Allow-Headers: Content-Type`.",
              "- `204` is only for `OPTIONS`; an answer with a body is never `204`.",
              f"- The server never crashes and never closes a connection without an answer; "
              f"unknown addresses → {c['unknown_error']}, database errors → {c['server_error']}.",
              "- Validation runs in the order of the error ids; the first failing check answers.", "",
              "## 4. Screen elements", "",
              "The `id`s and classes are fixed: the frontend uses them, the browser check looks for them.", "",
              "| Id | Part | Element | Selector |", "|---|---|---|---|"]
    lines += [f"| **{u['id']}** | {u['part']} | {u['what']} | `{u['selector']}` |" for u in c["ui"]]
    order = " → ".join(f"**{p['id']}** ({', '.join(p['endpoints'])} → tests → {', '.join(p['ui_ids'])})"
                       for p in c["parts"])
    lines += ["", "## 5. Build order", "", f"Tables once → {order}. After every part the tests of the "
              "earlier parts are run again and must still pass.", "",
              "## 6. Documents", "", "| Document | For | Uses |", "|---|---|---|",
              "| `01-database.md` | Database agent | §2 |",
              "| `02-backend.md` | Backend agent | §2, §3 |",
              "| `03-frontend.md` | Frontend agent | §2 objects, §3 answers and messages, §4 |",
              "| `04-testing.md` | Testing agent | §3; every test is tied to an E/H/R id |", ""]
    return "\n".join(lines)


def render_database(c: dict) -> str:
    names = ", ".join(f"`{e['name']}`" for e in c["entities"])
    return "\n".join([
        "# 01 · Database agent", "",
        "> Based on: `00-contract.md` §2 · Used by: backend (`SCHEMA`), testing (tables are created "
        "before the tests)", "",
        "## Task", f"Write the SQLite schema for the tables of §2: {names}. No other tables.", "",
        "## Output: `database/schema.sql`", "Expected result (write exactly this):", "",
        "```sql", c.get("schema_sql") or _schema_sql(c), "```", "",
        "## Rules",
        "- `CREATE TABLE IF NOT EXISTS`: the backend runs the schema at every start; running it twice must work.",
        "- Table and column names exactly as in §2. No sample `INSERT` rows.", "",
        "## Done when",
        "- [ ] The schema runs twice on an empty database.",
        "- [ ] Every table of §2 exists with exactly its columns.", ""])


def render_backend(c: dict) -> str:
    ep_list = ",\n".join(f'    {{"method": "{e["method"]}", "path": "{e["path"]}", '
                         f'"description": "{e["action"]} {e["entity"]} ({e["part"]})"}}' for e in c["endpoints"])
    lines = [
        "# 02 · Backend agent", "",
        "> Based on: `00-contract.md` §2, §3 · Input: `01-database.md` · Used by: frontend, testing", "",
        "## Task",
        "A JSON API using only the Python standard library (`http.server`, `sqlite3`, `json`): `backend/app.py`.", "",
        "## File layout (fixed)",
        '- `DB = "app.db"`, `SCHEMA = """..."""` (the SQL of `01-database.md`), `ENDPOINTS` (below).',
        "- `class Handler(BaseHTTPRequestHandler)` with `send_json`, `read_json`, `do_OPTIONS`, "
        "`do_GET`, `do_POST`, `do_PUT`, `do_DELETE` (only the methods §3 uses answer; the others → "
        f"{c['unknown_error']}).",
        f'- The server starts only inside `if __name__ == "__main__":` — `db().executescript(SCHEMA)`, '
        f'then `HTTPServer(("0.0.0.0", {PORT}), Handler).serve_forever()`.', "",
        "```python", "ENDPOINTS = [", ep_list, "]", "```",
        "When building part by part, `ENDPOINTS` lists the endpoints of the parts built so far.", "",
        "## Routing",
        "Split the path with `self.path.split(\"?\")[0].strip(\"/\").split(\"/\")` and **check the length "
        "first**: for `/` the list is `['']`, reading `parts[1]` without checking crashes.",
    ]
    for ent in c["entities"]:
        eps = [e for e in c["endpoints"] if e["entity"] == ent["name"]]
        if not eps:
            continue
        lines.append(f"- `[\"api\", \"{ent['name']}\"]` → "
                     + ", ".join(f"{e['id']} ({e['method']})" for e in eps if "<id>" not in e["path"]))
        with_id = [e for e in eps if "<id>" in e["path"]]
        if with_id:
            nf = next(x for x in with_id[0]["errors"] if _err(c, x)["status"] == 404)
            lines.append(f"- `[\"api\", \"{ent['name']}\", x]` → "
                         + ", ".join(f"{e['id']} ({e['method']})" for e in with_id)
                         + f"; `x.isdigit()` false → {nf}")
    lines += [f"- anything else → {c['unknown_error']}", "", "## Parts", ""]
    for p in c["parts"]:
        lines.append(f"### {p['id']} — {p['name']}")
        for eid in p["endpoints"]:
            ep = next(e for e in c["endpoints"] if e["id"] == eid)
            ent = next(e for e in c["entities"] if e["name"] == ep["entity"])
            lines.append(f"**{ep['id']} {_ep_line(ep)}** → {ep['ok']}")
            if ep["action"] == "list":
                lines.append(f"- `SELECT * FROM {ent['name']} ORDER BY id DESC` → `[dict(r) for r in rows]` "
                             "(`row_factory = sqlite3.Row`). Return the array itself, not an object around it.")
                if ep.get("search"):
                    cond = " OR ".join(f"{t} LIKE ?" for t in ep["search"])
                    lines.append("- Search: read `q` with `urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)`; "
                                 f"if it is given add `WHERE {cond}` with `'%' + q + '%'` for every `?`.")
            if ep.get("body"):
                lines.append("- Check in this order, stop at the first failure:")
                lines += [f"  {i}. {e['when']} → {e['id']}" for i, e in
                          enumerate((_err(c, x) for x in ep["errors"] if _err(c, x)["status"] not in (404, 409)), 1)]
                write = "INSERT" if ep["action"] == "create" else "UPDATE ... WHERE id = ?"
                lines.append(f"- `{write}` with `?` placeholders on one connection, `commit()`, then read the "
                             "row back with `SELECT` and answer it (with `id` and `created_at` from the database).")
            if ep["action"] in ("view", "update", "delete"):
                nf = next(x for x in ep["errors"] if _err(c, x)["status"] == 404)
                lines.append(f"- No row with this id (`rowcount == 0` / `fetchone()` is `None`) → {nf}.")
            if ep["action"] == "delete":
                lines.append("- Do **not** answer `204` (an answer with a body is never 204; the browser's "
                             "`res.json()` breaks).")
            for r in c["rules"]:
                if r["entity"] == ep["entity"] and r["action"] == ep["action"]:
                    lines.append(f"- {r['id']}: {r['rule']} → {r['error_id']} (check with a SELECT before writing).")
        lines.append("")
    lines += ["## Always",
              "- Every answer goes through `send_json` (`Content-Type`, `Access-Control-Allow-Origin: *`).",
              "- `do_OPTIONS`: §3 common rules (204, no body, the three headers).",
              f"- Every `do_*` body is wrapped in `try/except sqlite3.Error` → {c['server_error']}; "
              "no request closes the connection without an answer.",
              "- Values in SQL always with `?`; table names are fixed, never taken from the URL.",
              "- Error texts exactly as §3.", "",
              "## Done when (the system checks after every part)",
              "- [ ] The file compiles and importing it does not start the server.",
              f"- [ ] `GET /`, `/favicon.ico`, `/api/x` → {c['unknown_error']}, the server keeps running.",
              "- [ ] `OPTIONS` on an API address → 204 with the CORS headers.",
              "- [ ] The endpoints of the part and of all earlier parts answer as §3 says.", ""]
    return "\n".join(lines)


def render_frontend(c: dict) -> str:
    html = [f"<h1>{c['app_name']}</h1>",
            '<p id="error-message" role="alert" hidden></p>']
    for ent in c["entities"]:
        s, n = kebab(ent["singular"]), kebab(ent["name"])
        has = {e["action"] for e in c["endpoints"] if e["entity"] == ent["name"]}
        if "create" in has or "update" in has:
            html.append(f'<form id="{s}-form">')
            for f in ent["fields"]:
                if f["type"] == "TEXT" and f.get("max_length", 200) > 200:
                    html.append(f'  <textarea id="{s}-{kebab(f["name"])}" maxlength="{f["max_length"]}" '
                                f'placeholder="{label(f["name"])}"></textarea>')
                else:
                    kind = {"INTEGER": "number", "REAL": "number", "DATE": "date",
                            "BOOLEAN": "checkbox"}.get(f["type"], "text")
                    extra = f' maxlength="{f["max_length"]}"' if f["type"] == "TEXT" else ""
                    req = " required" if f["required"] and f["type"] != "BOOLEAN" else ""
                    html.append(f'  <input id="{s}-{kebab(f["name"])}" type="{kind}"{extra}{req} '
                                f'placeholder="{label(f["name"])}">')
            html += [f'  <button id="{s}-submit" type="submit">Add</button>', "</form>"]
        if any(e.get("search") for e in c["endpoints"] if e["entity"] == ent["name"]):
            html.append(f'<input id="{n}-search" type="search" placeholder="Search {ent["name"].replace("_", " ")}">')
        if "view" in has:
            html.append(f'<div id="{s}-details" hidden></div>')
        html += [f'<p id="{n}-empty" hidden>No {ent["name"].replace("_", " ")} yet</p>',
                 f'<ul id="{n}-list"></ul>']
    lines = [
        "# 03 · Frontend agent", "",
        "> Based on: `00-contract.md` §2 (objects), §3 (answers and error texts), §4 (screen elements) · "
        "Input: `02-backend.md` (`ENDPOINTS`)", "",
        "## Task",
        "One file `frontend/index.html`: HTML + `<style>` + `<script>`. No libraries, no CDN, no framework. "
        f"The file is opened directly in the browser (`file://`); the backend runs at `{API_BASE}`.", "",
        "## Fixed skeleton", "```html", *html, "```", "",
        "```js", f'const API_BASE = "{API_BASE}";',
        "async function api(method, path, body) {          // every request goes through here",
        "  const res = await fetch(API_BASE + path, {",
        '    method, headers: {"Content-Type": "application/json"},',
        "    body: body ? JSON.stringify(body) : undefined,", "  });",
        "  const text = await res.text();",
        "  const data = text ? JSON.parse(text) : null;",
        '  if (!res.ok) throw new Error((data && data.error) || "HTTP " + res.status);',
        "  return data;", "}",
        "function showError(msg) { /* write msg into #error-message and show it */ }",
        "function clearError()   { /* hide #error-message */ }", "```", "", "## Parts", ""]
    for p in c["parts"]:
        ent = next(e for e in c["entities"] if e["name"] == p["entity"])
        s, n = kebab(ent["singular"]), kebab(ent["name"])
        lines.append(f"### {p['id']} — {p['name']} ({', '.join(p['ui_ids'])})")
        if p["ui"]:
            lines.append(f"- Screen: {p['ui']}")
        for action in p["actions"]:
            if action == "list":
                shown = ", ".join(f"`{f['name']}`" for f in ent["fields"])
                lines += [f"- `load{label(ent['name']).replace(' ', '')}()`: `api(\"GET\", \"/api/{ent['name']}\")`; "
                          f"empty array → show `#{n}-empty`, otherwise one `<li class=\"{s}\" data-id=\"ID\">` "
                          f"per record in `#{n}-list` showing {shown}.",
                          "- Write texts with `textContent`, **never `innerHTML`** (XSS; the review agent rejects it).",
                          "- Load the list when the page opens; a failed `fetch` → `showError(\"Cannot reach the server\")`."]
                if any(e.get("search") for e in c["endpoints"] if e["entity"] == ent["name"] and e["action"] == "list"):
                    lines.append(f"- `#{n}-search` input event: reload the list with "
                                 f"`api(\"GET\", \"/api/{ent['name']}?q=\" + encodeURIComponent(text))`.")
            elif action == "create":
                req = [f for f in ent["fields"] if f["required"] and f["type"] == "TEXT"]
                msg = next((e["message"] for e in c["errors"] if req and e.get("field") == req[0]["name"]
                            and e.get("check") == "required"), "")
                lines += [f"- `#{s}-form` submit: `preventDefault`; "
                          + (f"if `#{s}-{kebab(req[0]['name'])}` is empty show `{msg}` without a request; " if req else "")
                          + f"`api(\"POST\", \"/api/{ent['name']}\", {{{', '.join(f['name'] for f in ent['fields'])}}})` "
                          "→ reset the form, `clearError()`, reload the list.",
                          "- A 400 answer shows the API's `error` text as it is."]
            elif action == "view":
                lines.append(f"- `button.{s}-view` on every record: `api(\"GET\", \"/api/{ent['name']}/\" + id)` "
                             f"→ show the fields in `#{s}-details`.")
            elif action == "update":
                lines.append(f"- `button.{s}-edit` on every record: fill `#{s}-form` with the record and remember "
                             f"its id; the next submit sends `api(\"PUT\", \"/api/{ent['name']}/\" + id, ...)` "
                             "instead of POST, then reloads the list.")
            else:
                lines.append(f"- `<button class=\"{s}-delete\">Delete</button>` in every record: "
                             f"`api(\"DELETE\", \"/api/{ent['name']}/\" + id)` → reload the list. No confirmation dialog.")
        lines.append("")
    if c.get("pages"):
        lines += ["## Pages (from the requirement)",
                  "The requirement describes separate pages, so the skeleton builds one section per page and a "
                  "navigation bar (`nav.pages-nav`, one `a.page-link` per page; the current one has "
                  "`aria-current=\"page\"`). The address `#<page>` opens a page; the root opens the first one.", ""]
        for pg in c["pages"]:
            lines.append(f"- **{pg['title']}** (`#{pg['id']}`) — heading \"{pg['heading']}\"")
            for b in pg["blocks"]:
                ep = next(e for e in c["endpoints"] if e["id"] == b["endpoint"])
                if b["kind"] == "form":
                    labels = ", ".join(f"`{k}` labelled \"{v}\"" for k, v in b["labels"].items()) or "the fields"
                    lines.append(f"  - form: {labels}; button \"{b['button']}\" (Enter also submits) → "
                                 f"{ep['method']} `{ep['path']}`; success text \"{b.get('saved') or '-'}\", "
                                 "errors show the API's `error` text")
                elif b["kind"] == "recent":
                    lines.append(f"  - the {b['limit']} most recently added records, newest first "
                                 f"(from {ep['method']} `{ep['path']}`), refreshed after each save")
                else:
                    lines.append(f"  - search box labelled \"{b['label']}\", button \"{b['button']}\" → "
                                 f"{ep['method']} `{ep['path']}`; count text \"{b.get('found') or '-'}\", "
                                 f"no result \"{b.get('none') or '-'}\""
                                 + ("; an empty search lists nothing" if b.get("empty_none") else ""))
        server = (c.get("texts") or {}).get("server_error")
        if server:
            lines.append(f"- Server not reachable → \"{server}\" on the page.")
        lines.append("")
    lines += ["## Rules",
              "- Call only the addresses of §3, only through `api()`.",
              "- No `alert()`; every message goes to `#error-message`.",
              "- Keep the ids and classes of §4 exactly.", "",
              "## Done when (checked in a real browser)",
              "- [ ] On an empty database the page opens without an error and shows the empty-list text.",
              "- [ ] Every part works by clicking: the list updates right after each action.",
              "- [ ] With the backend stopped the page shows `Cannot reach the server`.", ""]
    return "\n".join(lines)


def _list_ok(ent: dict, shape: dict) -> str:
    """Liste ucunun sözleşmedeki cevap tarifi (seçenekleriyle)."""
    one = label(ent["singular"])
    field, direction = shape.get("order") or ["id", "desc"]
    order = "newest first (`id` descending)" if field == "id" else f"sorted by `{field}` alphabetically (A–Z, case-insensitive)"
    if shape.get("wrap"):
        count, items = shape["wrap"]
        text = f'200, `{{"{count}": <number of {one} objects>, "{items}": [<{one} objects>]}}`'
    else:
        text = f"200, an **array** of {one} objects"
    text += f", {order}"
    if shape.get("limit"):
        text += f", at most {shape['limit']}"
    if shape.get("param") and shape.get("fields"):
        text += (f"; with `?{shape['param']}=<text>` only the records whose "
                 f"{' or '.join('`' + t + '`' for t in shape['fields'])} contains the text (case-insensitive, "
                 "spaces around it ignored); missing or empty → all records")
    return text


def test_rows(c: dict) -> list:
    """Sözleşmedeki testler: [(ad, parça, kimlik, beklenen)] (testing belgesi ve test iskeleti)."""
    rows = []
    for ep in c["endpoints"]:
        ent = next(e for e in c["entities"] if e["name"] == ep["entity"])
        if ep["action"] == "list":
            shape = ep.get("shape") or {}
            wrap = shape.get("wrap")
            rows.append((f"test_{ep['id']}_returns_array", ep["part"], ep["id"],
                         f"200 and `{{\"{wrap[0]}\": n, \"{wrap[1]}\": [...]}}` with n = number of records"
                         if wrap else "200 and a `list`"))
            alpha = (ep.get("shape") or {}).get("order", ["id"])[0] != "id"
            if any(e["action"] == "create" and e["entity"] == ep["entity"] for e in c["endpoints"]):
                rows.append((f"test_{ep['id']}_sorted", ep["part"], ep["id"],
                             "records come in alphabetical order") if alpha else
                            (f"test_{ep['id']}_newest_first", ep["part"], ep["id"],
                             "after creating two records the second id comes first"))
            if ep.get("search"):
                rows.append((f"test_{ep['id']}_search", ep["part"], ep["id"],
                             f"`?{shape.get('param') or 'q'}=` with a unique word returns only the matching record"))
        elif ep["action"] == "create":
            rows.append((f"test_{ep['id']}_creates", ep["part"], ep["id"],
                         f"201; keys `id`, {', '.join('`' + f['name'] + '`' for f in ent['fields'])}, `created_at`"))
        elif ep["action"] == "view":
            rows.append((f"test_{ep['id']}_returns_record", ep["part"], ep["id"], "200 and the created record"))
        elif ep["action"] == "update":
            rows.append((f"test_{ep['id']}_updates", ep["part"], ep["id"], "200 and the changed field"))
        else:
            rows.append((f"test_{ep['id']}_deletes", ep["part"], ep["id"], '200 `{"deleted": id}`; then not in the list'))
        for hid in ep["errors"]:
            e = _err(c, hid)
            if e["status"] == 500:
                continue
            how = ""
            if hid == c.get("json_error"):
                how = " — send the raw bytes `b\"not json\"` (an empty body is invalid JSON too)"
            rows.append((f"test_{hid}_{ep['method'].lower()}_{ep['entity']}", ep["part"], hid,
                         f"{e['status']}, `error == \"{e['message']}\"` ({e['when']}){how}"))
    rows.append((f"test_{c['unknown_error']}_unknown_address", "all", c["unknown_error"],
                 "`GET /` → 404, the server keeps running"))
    rows.append(("test_OPTIONS_preflight", "all", "§3",
                 "`OPTIONS` → 204 with header `Access-Control-Allow-Origin: *`; the body is empty, do not parse "
                 "it as JSON"))
    seen, unique = set(), []
    for r in rows:
        if r[0] not in seen:
            seen.add(r[0])
            unique.append(r)
    return unique


def render_testing(c: dict) -> str:
    unique = [tuple(r) for r in (c.get("tests") or test_rows(c))]
    return "\n".join([
        "# 04 · Testing agent", "",
        "> Based on: `00-contract.md` §3 · Input: `02-backend.md` (`backend/app.py`)", "",
        "## Task",
        "`testing/test_app.py`: tests the backend over HTTP with `unittest` + `urllib` only. Every test is "
        "tied to a contract id (in its name); behaviour that is not in the contract is not tested.", "",
        "## Fixed structure",
        "- `setUpClass`: first `sqlite3.connect(app.DB).executescript(app.SCHEMA)` (tables), then "
        '`HTTPServer(("127.0.0.1", 0), app.Handler)` in a daemon thread.',
        "- `tearDownClass`: `server.shutdown()` + `server.server_close()`; no `join()`.",
        "- The OPTIONS test uses `http.client.HTTPConnection` (`conn.request(\"OPTIONS\", path)`, "
        "`resp.status`, `resp.getheader(...)`): urllib cannot read the headers of an empty answer.",
        "- `request(method, path, body=None) -> (status, json)` helper that also reads the body of an HTTPError.",
        "- One `create_<record>(**fields)` helper per table that creates a valid record and returns it. "
        "**A test never calls another `test_` method.**",
        "- Tests are independent: each one creates its own records and checks its own ids, never counts.", "",
        "## Tests", "", "| Test | Part | Contract | Expected |", "|---|---|---|---|",
        *[f"| `{name}` | {part} | {cid} | {exp} |" for name, part, cid, exp in unique], "",
        "When building part by part, the tests of a part are added together with that part.", "",
        *(["## Acceptance criteria (from the requirement)",
           "Generated by code into `class TestAcceptance` (every test starts with an empty database). "
           "Rows that only the browser can show (navigation, highlighting) are skipped there with the reason.", "",
           "| Test | Steps | Expected |", "|---|---|---|",
           *["| `test_" + re.sub(r"\W+", "_", a["id"]).strip("_") + f"` | {a['steps']} | {a['expected']} |"
             for a in c["acceptance"]], ""] if c.get("acceptance") else []),
        "## Done when",
        "- [ ] The file loads without errors and the tests finish within 30 seconds.",
        "- [ ] Every test name carries a contract id.",
        "- [ ] All tests pass against a backend that follows the contract.", ""])


def render_docs(contract: dict) -> dict:
    return {DOC_FILES["contract"]: render_contract(contract),
            DOC_FILES["database"]: render_database(contract),
            DOC_FILES["backend"]: render_backend(contract),
            DOC_FILES["frontend"]: render_frontend(contract),
            DOC_FILES["testing"]: render_testing(contract)}


def spec_for(docs: Optional[dict], category: str) -> str:
    """Ajana gidecek belge metni: ortak sözleşme + kendi belgesi (yoksa boş)."""
    if not docs or category not in DOC_FILES or category == "contract":
        return ""
    own = docs.get(DOC_FILES[category])
    shared = docs.get(DOC_FILES["contract"])
    return "\n\n".join(x for x in (shared, own) if x)

"""
Frontend'in iskelet + fonksiyon yazımı (Sprint 5).

Tam denemede sayfa çalışıyordu ama sıkıcıydı (başlık, tam genişlikte kutu, mavi düğme) ve
frontend en uzun adımdı (3 çağrı, 3.015 token, ~5 dk). Model serbest bırakıldığında tasarıma
emek vermiyor, kalıp kısımları da (XSS, gövdesiz cevap, öğe kimlikleri) bozabiliyor.

Burada sayfayı ve tasarımı sözleşmeden KOD yazar: üst çubuk, kartlar, form, liste, boş durum,
hata bildirimi, kayıt sayısı, "kaydediliyor" durumu, telefon ve koyu tema uyumu; vurgu rengi
uygulamanın adından türetilir. Bütün istekleri, listeyi yeniden yüklemeyi, silmeyi ve
düzenlemeyi de iskelet yapar. Model her parçada yalnızca küçük fonksiyonlar yazar:

    renderNote(note)        -> bir kaydın kartta nasıl görüneceği (DOM düğümü, el() ile)
    readNoteForm()          -> formdan gönderilecek nesne (eksikse sözleşmedeki hata metniyle Error)
    renderNoteDetails(note) -> ayrıntı görünümü (varsa)

Modelin fonksiyonları ayrı bir <script>'te durur: bir sözdizimi hatası sayfayı düşürmez,
iskelet o fonksiyon yokmuş gibi varsayılan görünümle çalışmaya devam eder.
"""
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

API_BASE = "http://localhost:9000"


def camel(name: str) -> str:
    return "".join(p.capitalize() for p in name.split("_") if p)


def kebab(name: str) -> str:
    return name.replace("_", "-")


def label(name: str) -> str:
    return name.replace("_", " ").capitalize()


def hue(app_name: str) -> int:
    """Uygulamanın adından vurgu rengi (her proje aynı mavide olmasın)."""
    return int(hashlib.sha1(app_name.encode("utf-8")).hexdigest()[:4], 16) % 360


def _actions(contract: dict, entity: str) -> set:
    return {e["action"] for e in contract["endpoints"] if e["entity"] == entity}


def _messages(contract: dict) -> dict:
    return {e["id"]: e["message"] for e in contract["errors"]}


def function_specs(contract: dict) -> list:
    """Modelin yazacağı fonksiyonlar: [{name, part, entity, kind, doc}]."""
    msg = _messages(contract)
    out = []
    for ep in contract["endpoints"]:
        ent = next(e for e in contract["entities"] if e["name"] == ep["entity"])
        c = camel(ent["singular"])
        fields = ", ".join(f"{f['name']} ({f['type']}{', required' if f.get('required') else ''})"
                           for f in ent["fields"])
        if ep["action"] == "list":
            out.append({"name": f"render{c}", "part": ep["part"], "entity": ent["name"], "kind": "render",
                        "args": ent["singular"], "doc": [
                            f"render{c}({ent['singular']}) -> Node: the body of one {ent['singular']} card in the list.",
                            f"{ent['singular']} has: id, {fields}, created_at (text 'YYYY-MM-DD HH:MM:SS').",
                            "Show the most important field as the title (el('h3', ...)), the others below; show "
                            "created_at with formatDate(). Return one element, e.g. el('div', {}, ...)."] +
                            ([("Linked records: show their names, not ids: " + ", ".join(
                                f"refName('{f['references']}', {ent['singular']}.{f['name']})"
                                for f in ent["fields"] if f.get("references")) + ".")]
                             if any(f.get("references") for f in ent["fields"]) else [])})
        elif ep["action"] == "create":
            checks = []
            for h in ep["errors"]:
                if h in msg and "required" in msg[h].lower():
                    checks.append(msg[h])
            inputs = ", ".join(f"#{kebab(ent['singular'])}-{kebab(f['name'])}" for f in ent["fields"])
            out.append({"name": f"read{c}Form", "part": ep["part"], "entity": ent["name"], "kind": "form",
                        "args": "", "doc": [
                            f"read{c}Form() -> object: the JSON body for POST /api/{ent['name']}, read from the "
                            f"inputs {inputs} (document.getElementById(...).value; trim text, Number(...) for numbers, "
                            ".checked for checkboxes).",
                            "If a required field is empty, throw new Error(<message>) with exactly one of: "
                            + (", ".join(f'"{m}"' for m in checks) or "(none)") + ".",
                            f"Fields: {fields}."]})
        elif ep["action"] == "view":
            out.append({"name": f"render{c}Details", "part": ep["part"], "entity": ent["name"], "kind": "details",
                        "args": ent["singular"], "doc": [
                            f"render{c}Details({ent['singular']}) -> Node: the details view of one {ent['singular']} "
                            f"(all fields with their labels). {ent['singular']} has: id, {fields}, created_at."]})
    return out


# ------------------------------------------------------------------ tasarım (kodla, her projede aynı kalite)
CSS = """
:root { --h: %(hue)d; --accent: hsl(var(--h) 58%% 46%%); --accent-soft: hsl(var(--h) 80%% 95%%);
  --bg: #f5f6f8; --card: #fff; --text: #1d2330; --muted: #6b7280; --line: #e5e7eb;
  --danger: #dc2626; --radius: 14px; --shadow: 0 1px 2px rgba(16,24,40,.06), 0 4px 16px rgba(16,24,40,.06); }
@media (prefers-color-scheme: dark) { :root { --bg: #0f1218; --card: #171b23; --text: #e6e8ee; --muted: #9aa3b2;
  --line: #262c38; --accent-soft: hsl(var(--h) 40%% 18%%); } }
* { box-sizing: border-box; }
body { margin: 0; font: 15px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  background: var(--bg); color: var(--text); }
.appbar { position: sticky; top: 0; z-index: 5; background: var(--accent); color: #fff;
  box-shadow: 0 2px 10px rgba(0,0,0,.12); }
.appbar .wrap { display: flex; align-items: center; gap: 10px; padding-top: 14px; padding-bottom: 14px; }
.appbar h1 { margin: 0; font-size: 20px; font-weight: 650; letter-spacing: .2px; }
.logo { width: 30px; height: 30px; border-radius: 9px; background: rgba(255,255,255,.2);
  display: grid; place-items: center; font-weight: 700; }
.wrap { max-width: 760px; margin: 0 auto; padding-left: 16px; padding-right: 16px; }
main.wrap { padding-top: 24px; padding-bottom: 48px; display: grid; gap: 24px; }
.panel { display: grid; gap: 14px; }
.panel-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.panel-head h2 { margin: 0; font-size: 18px; }
.count { background: var(--accent-soft); color: var(--accent); border-radius: 999px; padding: 1px 10px;
  font-size: 13px; font-weight: 600; }
.search { margin-left: auto; min-width: 180px; }
.card { background: var(--card); border: 1px solid var(--line); border-radius: var(--radius);
  box-shadow: var(--shadow); padding: 16px; }
form.card { display: grid; gap: 10px; }
[hidden] { display: none !important; }
.field { display: grid; gap: 4px; }
.field label { font-size: 13px; color: var(--muted); font-weight: 600; }
input, textarea, select { font: inherit; color: inherit; background: var(--card); border: 1px solid var(--line);
  border-radius: 10px; padding: 10px 12px; width: 100%%; }
input[type=checkbox] { width: auto; }
textarea { min-height: 84px; resize: vertical; }
input:focus, textarea:focus, select:focus { outline: 2px solid var(--accent); outline-offset: 1px; border-color: transparent; }
button { font: inherit; border: 0; border-radius: 10px; padding: 10px 16px; cursor: pointer; font-weight: 600; }
.primary { background: var(--accent); color: #fff; justify-self: start; }
.primary:disabled { opacity: .6; cursor: wait; }
.ghost { background: transparent; color: var(--muted); padding: 6px 10px; }
.ghost:hover { background: var(--accent-soft); color: var(--accent); }
.ghost.danger:hover { background: #fee2e2; color: var(--danger); }
.list { list-style: none; margin: 0; padding: 0; display: grid; gap: 10px; }
.list > li { display: flex; gap: 12px; align-items: flex-start; animation: in .18s ease-out; }
.list > li .body { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.list > li h3 { margin: 0 0 4px; font-size: 16px; }
.list > li p { margin: 0 0 4px; }
.list > li .meta, .meta { color: var(--muted); font-size: 13px; }
.actions { display: flex; gap: 4px; }
.empty { text-align: center; color: var(--muted); padding: 28px 16px; border: 1px dashed var(--line);
  border-radius: var(--radius); }
.details { border-left: 4px solid var(--accent); }
.toast { position: fixed; left: 50%%; bottom: 20px; transform: translateX(-50%%); background: var(--danger);
  color: #fff; padding: 10px 16px; border-radius: 10px; box-shadow: var(--shadow); max-width: 90vw; z-index: 10; }
@keyframes in { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; transform: none; } }
@media (max-width: 520px) { .search { margin-left: 0; width: 100%%; } .list > li { flex-direction: column; } }
"""


def _input_html(ent: dict, f: dict, contract: dict) -> str:
    s = kebab(ent["singular"])
    fid = f"{s}-{kebab(f['name'])}"
    lbl = label(f["name"].removesuffix("_id")) if f.get("references") else label(f["name"])
    req = " required" if f.get("required") and f["type"] != "BOOLEAN" else ""
    if f.get("references"):
        control = f'<select id="{fid}"{req}><option value="">Choose…</option></select>'
    elif f["type"] == "TEXT" and int(f.get("max_length") or 200) > 200:
        control = f'<textarea id="{fid}" maxlength="{f["max_length"]}"{req}></textarea>'
    elif f["type"] == "BOOLEAN":
        control = f'<input id="{fid}" type="checkbox">'
    else:
        kind = {"INTEGER": "number", "REAL": "number", "DATE": "date", "DATETIME": "datetime-local"}.get(f["type"], "text")
        extra = f' maxlength="{f["max_length"]}"' if f["type"] == "TEXT" else (' step="any"' if f["type"] == "REAL" else "")
        control = f'<input id="{fid}" type="{kind}"{extra}{req}>'
    return f'      <div class="field"><label for="{fid}">{lbl}</label>{control}</div>'


def _entity_html(ent: dict, contract: dict) -> str:
    s, n = kebab(ent["singular"]), kebab(ent["name"])
    acts = _actions(contract, ent["name"])
    search = any(e.get("search") for e in contract["endpoints"] if e["entity"] == ent["name"])
    lines = [f'  <section class="panel" id="{n}-section">',
             f'    <div class="panel-head"><h2>{label(ent["name"])}</h2>'
             f'<span class="count" id="{n}-count">0</span>'
             + (f'<input id="{n}-search" class="search" type="search" placeholder="Search {ent["name"].replace("_", " ")}">'
                if search else "") + "</div>"]
    if "create" in acts or "update" in acts:
        # Ekleme yoksa form yalnızca bir kayıt düzenlenirken görünür (tam deneme 192241: ödünç
        # ekleme backend'de yokken "Add" düğmesi görünüyor, basınca hata veriyordu)
        hidden = "" if "create" in acts else " hidden"
        button = "Add" if "create" in acts else "Save"
        lines.append(f'    <form id="{s}-form" class="card" novalidate{hidden}>')
        lines += [_input_html(ent, f, contract) for f in ent["fields"]]
        lines.append(f'      <button id="{s}-submit" class="primary" type="submit">{button}</button>')
        lines.append("    </form>")
    if "view" in acts:
        lines.append(f'    <div id="{s}-details" class="card details" hidden></div>')
    if "list" in acts:
        lines += [f'    <ul id="{n}-list" class="list"></ul>',
                  f'    <div id="{n}-empty" class="empty" hidden>No {ent["name"].replace("_", " ")} yet</div>']
    lines.append("  </section>")
    return "\n".join(lines)


def _entity_js(ent: dict, contract: dict) -> str:
    s, n, c, cs = kebab(ent["singular"]), kebab(ent["name"]), camel(ent["name"]), camel(ent["singular"])
    acts = _actions(contract, ent["name"])
    base = f"/api/{ent['name']}"
    search = any(e.get("search") for e in contract["endpoints"] if e["entity"] == ent["name"])
    out = []
    if "list" in acts:
        actions = []
        if "view" in acts:
            actions.append(f'''      actions.append(el("button", {{class: "ghost {s}-view", type: "button", text: "Show",
        onclick: () => show{cs}(item.id)}}));''')
        if "update" in acts:
            actions.append(f'''      actions.append(el("button", {{class: "ghost {s}-edit", type: "button", text: "Edit",
        onclick: () => edit{cs}(item)}}));''')
        if "delete" in acts:
            actions.append(f'''      actions.append(el("button", {{class: "ghost danger {s}-delete", type: "button", text: "Delete",
        onclick: () => delete{cs}(item.id)}}));''')
        q = (f' + (document.getElementById("{n}-search").value.trim() ? "?q=" + '
             f'encodeURIComponent(document.getElementById("{n}-search").value.trim()) : "")') if search else ""
        out.append(f'''async function load{c}() {{
  try {{
    const items = await api("GET", "{base}"{q});
    const list = document.getElementById("{n}-list");
    list.replaceChildren();
    for (const item of items) {{
      const body = call("render{cs}", [item], () => el("div", {{}}, ...Object.entries(item).filter(([k]) => k !== "id").map(
        ([k, v]) => el("p", {{class: "meta", text: k.replace(/_id$/, "").replace(/_/g, " ") + ": " +
          (REF_FIELDS["{ent['name']}"]?.[k] ? refName(REF_FIELDS["{ent['name']}"][k], v) : (/date|_at$/.test(k) ? formatDate(v) : v))}}))));
      body.classList.add("body");
      const actions = el("div", {{class: "actions"}});
{chr(10).join(actions)}
      list.append(el("li", {{class: "{s} card", "data-id": item.id}}, body, actions));
    }}
    document.getElementById("{n}-count").textContent = items.length;
    document.getElementById("{n}-empty").hidden = items.length > 0;
    LOADED["{ent['name']}"] = items;
    refreshChoices("{ent['name']}", items);
  }} catch (err) {{
    showError(err.message === "Failed to fetch" ? "Cannot reach the server" : err.message);
  }}
}}''')
        if search:
            out.append(f'''document.getElementById("{n}-search").addEventListener("input", () => {{
  clearTimeout(window.__{n}Search); window.__{n}Search = setTimeout(load{c}, 250);
}});''')
    if "delete" in acts:
        out.append(f'''async function delete{cs}(id) {{
  try {{ await api("DELETE", "{base}/" + id); clearError(); await reloadAll(); }}
  catch (err) {{ showError(err.message); await reloadAll(); }}
}}''')
    if "view" in acts:
        out.append(f'''async function show{cs}(id) {{
  try {{
    const item = await api("GET", "{base}/" + id);
    const box = document.getElementById("{s}-details");
    box.replaceChildren(call("render{cs}Details", [item], () => el("pre", {{text: JSON.stringify(item, null, 1)}})));
    box.hidden = false;
  }} catch (err) {{ showError(err.message); }}
}}''')
    if "create" in acts or "update" in acts:
        default_read = ", ".join(f'"{f["name"]}": readField("{s}-{kebab(f["name"])}", "{f["type"]}")'
                                 for f in ent["fields"])
        edit = ""
        if "update" in acts:
            fills = "\n".join(f'  setField("{s}-{kebab(f["name"])}", item["{f["name"]}"]);' for f in ent["fields"])
            edit = f'''function edit{cs}(item) {{
  const form = document.getElementById("{s}-form");
{fills}
  form.dataset.editing = item.id;
  form.hidden = false;
  document.getElementById("{s}-submit").textContent = "Save";
  form.scrollIntoView({{behavior: "smooth", block: "center"}});
}}'''
        put = (f'form.dataset.editing ? api("PUT", "{base}/" + form.dataset.editing, data) : ' if "update" in acts else "")
        post = f'api("POST", "{base}", data)' if "create" in acts else "Promise.reject(new Error(\"Choose a record to edit\"))"
        hide_after = "" if "create" in acts else " form.hidden = true;"
        idle = "Add" if "create" in acts else "Save"
        out.append(f'''document.getElementById("{s}-form").addEventListener("submit", async (event) => {{
  event.preventDefault();
  const form = event.target, button = document.getElementById("{s}-submit");
  let data;
  try {{ data = call("read{cs}Form", [], () => ({{{default_read}}})); }}
  catch (err) {{ showError(err.message); return; }}
  button.disabled = true; button.textContent = "Saving…";
  try {{
    await ({put}{post});
    form.reset(); delete form.dataset.editing;{hide_after} clearError(); await reloadAll();
  }} catch (err) {{ showError(err.message === "Failed to fetch" ? "Cannot reach the server" : err.message); }}
  finally {{ button.disabled = false; button.textContent = "{idle}"; }}
}});''' + ("\n" + edit if edit else ""))
    return "\n\n".join(out)


def assemble(contract: dict, functions: str = "") -> str:
    app = str(contract.get("app_name") or "App").replace("_", " ").strip() or "App"
    if app == app.lower():
        app = app.title()   # "library_manager" → "Library Manager"
    entities = [e for e in contract["entities"] if _actions(contract, e["name"])]
    loads = [f"load{camel(e['name'])}" for e in entities if "list" in _actions(contract, e["name"])]
    refs = {}
    for e in entities:
        for f in e["fields"]:
            if f.get("references"):
                target = next((x for x in contract["entities"] if x["name"] == f["references"]), None)
                text = next((x["name"] for x in (target or {}).get("fields", []) if x["type"] == "TEXT"), "id")
                refs.setdefault(f["references"], []).append({"select": f"{kebab(e['singular'])}-{kebab(f['name'])}",
                                                            "show": text})
    names = {e["name"]: next((x["name"] for x in e["fields"] if x["type"] == "TEXT" and not x.get("references")),
                             "id") for e in contract["entities"]}
    ref_fields = {e["name"]: {f["name"]: f["references"] for f in e["fields"] if f.get("references")}
                  for e in entities}
    later = {f"load{camel(e['name'])}" for e in entities if ref_fields.get(e["name"])}
    body = "\n".join(_entity_html(e, contract) for e in entities)
    entity_js = "\n\n".join(_entity_js(e, contract) for e in entities)
    css = CSS % {"hue": hue(app)}
    return f'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{app}</title>
<style>{css}</style>
</head>
<body>
<header class="appbar"><div class="wrap"><div class="logo">{app[:1].upper()}</div><h1>{app}</h1></div></header>
<main class="wrap">
<div id="error-message" class="toast" role="alert" hidden></div>
{body}
</main>
<script>
// ==== FEATURES (written by the frontend agent; a mistake here cannot break the page) ====
{functions.strip()}
// ==== END FEATURES ====
</script>
<script>
const API_BASE = "{API_BASE}";
const REFERENCES = {json.dumps(refs)};
const NAMES = {json.dumps(names)};
const REF_FIELDS = {json.dumps(ref_fields)};
const LOADED = {{}};

async function api(method, path, body) {{
  const res = await fetch(API_BASE + path, {{
    method, headers: {{"Content-Type": "application/json"}},
    body: body !== undefined ? JSON.stringify(body) : undefined,
  }});
  const text = await res.text();
  let data = null;
  try {{ data = text ? JSON.parse(text) : null; }} catch (e) {{ data = null; }}
  if (!res.ok) throw new Error((data && data.error) || "HTTP " + res.status);
  return data;
}}

function el(tag, props = {{}}, ...children) {{
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {{}})) {{
    if (key === "text") node.textContent = value;
    else if (key === "class") node.className = value;
    else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
    else if (value !== undefined && value !== null) node.setAttribute(key, value);
  }}
  for (const child of children.flat()) {{
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }}
  return node;
}}

function formatDate(value) {{
  if (!value) return "";
  const text = String(value);
  const day = text.match(/^(\\d{{4}})-(\\d{{2}})-(\\d{{2}})$/);   // yalnızca tarih: saat dilimiyle kaymasın
  if (day) return new Date(+day[1], +day[2] - 1, +day[3]).toLocaleDateString();
  const d = new Date(text.replace(" ", "T") + (text.length === 19 ? "Z" : ""));
  return isNaN(d) ? text : d.toLocaleString();
}}

function refName(table, id) {{
  const item = (LOADED[table] || []).find((x) => String(x.id) === String(id));
  const show = NAMES[table];
  return item ? String(item[show] ?? ("#" + item.id)) : (id == null ? "" : "#" + id);
}}

function call(name, args, fallback) {{
  const fn = window[name];
  if (typeof fn !== "function") return fallback();
  const value = fn(...args);
  if (fallback && name.startsWith("render") && !(value instanceof Node)) return fallback();
  return value;
}}

function readField(id, type) {{
  const input = document.getElementById(id);
  if (type === "BOOLEAN") return input.checked;
  if (type === "INTEGER" || type === "REAL") return input.value === "" ? null : Number(input.value);
  return input.value.trim();
}}

function setField(id, value) {{
  const input = document.getElementById(id);
  if (input.type === "checkbox") input.checked = Boolean(value); else input.value = value ?? "";
}}

let errorTimer;
function showError(message) {{
  const box = document.getElementById("error-message");
  box.textContent = message; box.hidden = false;
  clearTimeout(errorTimer); errorTimer = setTimeout(clearError, 6000);
}}
function clearError() {{ document.getElementById("error-message").hidden = true; }}

function refreshChoices(table, items) {{
  for (const ref of REFERENCES[table] || []) {{
    const select = document.getElementById(ref.select);
    const keep = select.value;
    select.replaceChildren(el("option", {{value: "", text: "Choose…"}}),
      ...items.map((item) => el("option", {{value: item.id, text: item[ref.show] ?? ("#" + item.id)}})));
    select.value = keep;
  }}
}}

async function reloadAll() {{
  await Promise.all([{", ".join(f"{fn}()" for fn in loads if fn not in later)}]);   // bağlanılan tablolar önce
  await Promise.all([{", ".join(f"{fn}()" for fn in loads if fn in later)}]);       // refName için
}}

{entity_js}

document.addEventListener("DOMContentLoaded", reloadAll);
</script>
</body>
</html>
'''


# ------------------------------------------------------------------ modelin cevabı
FENCE = re.compile(r"```(?:javascript|js)?\s*\n(.*?)```", re.S)
FORBIDDEN = ((r"\.innerHTML\s*=|\.outerHTML\s*=|insertAdjacentHTML", "innerHTML kullanıyor (XSS); el(...) ile yaz"),
             (r"\bfetch\s*\(|\bapi\s*\(", "istek atıyor; istekleri iskelet yapar, fonksiyon yalnızca veriyi gösterir/okur"),
             (r"document\.write|\beval\s*\(|new Function", "document.write/eval kullanıyor"),
             (r"\balert\s*\(", "alert() kullanıyor; hata için throw new Error(mesaj)"))


def _function_source(text: str, name: str) -> Optional[str]:
    m = re.search(rf"(?:async\s+)?function\s+{re.escape(name)}\s*\(", text)
    if not m:
        return None
    i = text.find("{", m.end())
    if i < 0:
        return None
    depth, quote, j = 0, None, i
    while j < len(text):
        ch = text[j]
        if quote:
            if ch == "\\":
                j += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "\"'`":
            quote = ch
        elif text.startswith("//", j):
            j = text.find("\n", j)
            if j < 0:
                return None
            continue
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[m.start():j + 1]
        j += 1
    return None


def syntax_error(js: str) -> Optional[str]:
    """Node.js varsa gerçek sözdizimi kontrolü (yoksa None: karar verilemez)."""
    node = shutil.which("node")
    if not node or not js.strip():
        return None
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "features.js"
        path.write_text(js, encoding="utf-8")
        try:
            proc = subprocess.run([node, "--check", str(path)], capture_output=True, text=True, timeout=10)
        except (subprocess.SubprocessError, OSError):
            return None
    if proc.returncode == 0:
        return None
    lines = [l for l in proc.stderr.splitlines() if "Error" in l]
    return lines[0].strip() if lines else "JavaScript sözdizimi hatası"


JS_RESERVED = frozenset("""break case catch class const continue debugger default delete do else enum
export extends false finally for function if implements import in instanceof interface let new null package
private protected public return static super switch this throw true try typeof var void while with yield
await""".split())


def reserved_word_problem(js: str) -> Optional[str]:
    """Ayrılmış kelime değişken ya da parametre adı olarak kullanılmış mı (Node.js gerekmez).
    Proje 13: model 'function renderClass(class)' yazdı; Mac'te node olmadığı için sözdizimi
    kontrolü yapılamadı, fonksiyonların script'i tarayıcıda tamamen düştü (sayfa varsayılan
    görünümle kaldı)."""
    names = []
    for params in re.findall(r"function\s*[\w$]*\s*\(([^)]*)\)", js) + re.findall(r"\(([^()]*)\)\s*=>", js):
        names += [re.split(r"[=\s]", p.strip().lstrip("."), maxsplit=1)[0] for p in params.split(",")]
    names += re.findall(r"(?<![\w$.])([A-Za-z_$][\w$]*)\s*=>", js)
    names += re.findall(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)", js)
    names += re.findall(r"\bfunction\s+([A-Za-z_$][\w$]*)", js)
    bad = sorted({n for n in names if n in JS_RESERVED})
    if bad:
        return (f"'{bad[0]}' JavaScript'te ayrılmış bir kelime, değişken ya da parametre adı olamaz; "
                "parametre için item (ya da record) kullan")
    return None


def extract_functions(raw: str, names: list) -> tuple:
    text = str(raw or "")
    blocks = FENCE.findall(text)
    source = "\n".join(blocks) if blocks else text
    found, missing = [], []
    for name in names:
        src = _function_source(source, name)
        if src is None:
            missing.append(name)
        else:
            found.append(src)
    if missing:
        return "", ("istenen fonksiyon yok: " + ", ".join(f"{n}()" for n in missing)
                    + ". Her birini 'function ad(...) { ... }' olarak yaz")
    code = "\n\n".join(found)
    for pattern, why in FORBIDDEN:
        if re.search(pattern, code):
            return "", f"fonksiyon {why}"
    error = reserved_word_problem(code) or syntax_error(code)
    if error:
        return "", f"JavaScript derlenmiyor: {error}"
    return code, None


def prompt_part(contract: dict, part_id: str, done: list) -> str:
    specs = [s for s in function_specs(contract) if s["part"] == part_id]
    before = [s for s in function_specs(contract) if s["name"] in done]
    lines = [
        "You write small JavaScript functions for ONE part of a web page. The page, its design, the "
        "requests to the API, reloading the list, deleting and the error messages are ALREADY written; "
        "do not write any of that and do not call the API.",
        "",
        "Write exactly these functions (plain `function name(...) { ... }` declarations):",
    ]
    for s in specs:
        lines.append(f"- {s['doc'][0]}")
        lines += [f"  {d}" for d in s["doc"][1:]]
    lines += [
        "",
        "Helpers you can use:",
        "- el(tag, props, ...children) -> Element. props: {class: 'x', text: 'safe text', title: ...}; "
        "children are elements or strings. Example: el('div', {}, el('h3', {text: note.title}), "
        "el('p', {class: 'meta', text: formatDate(note.created_at)}))",
        "- formatDate(text) -> readable local date",
        "- refName(table, id) -> the readable name of a linked record (for *_id fields)",
        "Rules: build elements only with el(...) (never innerHTML); no fetch/api calls; no alert().",
    ]
    if before:
        lines += ["", "Functions that already exist: " + ", ".join(s["name"] for s in before)]
    lines += ["", "Reply with exactly one ```javascript code block that contains only these functions."]
    return "\n".join(lines)

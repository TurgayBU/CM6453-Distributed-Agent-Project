"""
Frontend'in iskelet + fonksiyon yazımı (Sprint 5).

Tam denemede sayfa çalışıyordu ama sıkıcıydı (başlık, tam genişlikte kutu, mavi düğme) ve
frontend en uzun adımdı (3 çağrı, 3.015 token, ~5 dk). Model serbest bırakıldığında tasarıma
emek vermiyor, kalıp kısımları da (XSS, gövdesiz cevap, öğe kimlikleri) bozabiliyor.

Burada sayfayı ve tasarımı sözleşmeden KOD yazar: tablolar arası sekmeler (kayıt sayılarıyla),
sabit form, filtre + sıralama, baş harfli avatar, bağlı kayıt sayısı, iki adımlı silme, düzenlemede
İptal/Esc, başarı/hata bildirimleri, boş alan işareti, açık/koyu tema düğmesi, telefon uyumu; vurgu
rengi uygulamanın adından türetilir. Bütün istekleri, listeyi yeniden yüklemeyi, silmeyi ve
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
        if ep.get("reuse"):
            continue   # ek liste adresi (ör. /recent): sayfa ana listeyi kullanır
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
# Sprint 5 tasarım turu: sekmelerle tablolar arası geçiş (kayıt sayılarıyla), solda sabit form,
# sağda filtre + sıralama + satır listesi, baş harfli avatar, bağlı kayıt sayısı, iki adımlı silme,
# düzenlemede İptal/Esc, başarı ve hata bildirimleri, boş alan işareti, açık/koyu tema düğmesi,
# '/' ile filtre. Hareket yalnızca kullanıcının işine cevap olarak (yeni satır vurgusu, silme onayı).
CSS = """
:root { --h: %(hue)d; --accent: hsl(var(--h) 62%% 42%%); --accent-ink: #fff;
  --accent-soft: hsl(var(--h) 75%% 95%%); --accent-line: hsl(var(--h) 55%% 82%%);
  --bg: #f3f5f8; --surface: #fff; --ink: #172033; --muted: #5b6577; --line: #dce1e8; --row: #f8f9fb;
  --danger: #c2272d; --danger-soft: #fdecec; --ok: #1d7a4f; --ok-soft: #e7f5ee;
  --r-lg: 16px; --r-md: 10px; --r-sm: 7px;
  --shadow: 0 1px 1px rgba(23,32,51,.04), 0 6px 24px -8px rgba(23,32,51,.12); color-scheme: light; }
:root[data-theme=dark] { --accent: hsl(var(--h) 70%% 66%%); --accent-ink: #0d1117; --accent-soft: hsl(var(--h) 35%% 20%%);
  --accent-line: hsl(var(--h) 30%% 32%%); --bg: #151a22; --surface: #1c222c; --ink: #e7eaf0; --muted: #97a1b2;
  --line: #2b3340; --row: #212835; --danger: #f0767b; --danger-soft: #3a2124; --ok: #5fd39a; --ok-soft: #173327;
  --shadow: 0 1px 1px rgba(0,0,0,.2), 0 8px 28px -10px rgba(0,0,0,.5); color-scheme: dark; }
@media (prefers-color-scheme: dark) { :root:not([data-theme=light]) { --accent: hsl(var(--h) 70%% 66%%);
  --accent-ink: #0d1117; --accent-soft: hsl(var(--h) 35%% 20%%); --accent-line: hsl(var(--h) 30%% 32%%);
  --bg: #151a22; --surface: #1c222c; --ink: #e7eaf0; --muted: #97a1b2; --line: #2b3340; --row: #212835;
  --danger: #f0767b; --danger-soft: #3a2124; --ok: #5fd39a; --ok-soft: #173327;
  --shadow: 0 1px 1px rgba(0,0,0,.2), 0 8px 28px -10px rgba(0,0,0,.5); color-scheme: dark; } }
* { box-sizing: border-box; }
[hidden] { display: none !important; }
body { margin: 0; background: var(--bg); color: var(--ink);
  font: 15px/1.55 ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", sans-serif; }
.wrap { max-width: 1120px; margin: 0 auto; padding-left: 20px; padding-right: 20px; }
.appbar { background: var(--surface); border-bottom: 1px solid var(--line); position: sticky; top: 0; z-index: 5; }
.appbar .top { display: flex; align-items: center; gap: 12px; padding-top: 16px; padding-bottom: 12px; }
.logo { width: 34px; height: 34px; border-radius: 10px; background: var(--accent); color: var(--accent-ink);
  display: grid; place-items: center; font-weight: 750; font-size: 16px; }
.appbar h1 { margin: 0; font-size: 19px; font-weight: 700; letter-spacing: -.01em; }
.theme { margin-left: auto; }
.tabs { display: flex; gap: 4px; overflow-x: auto; padding-bottom: 0; scrollbar-width: none; }
.tab { display: flex; align-items: baseline; gap: 10px; padding: 8px 14px 12px; border: 0; background: none;
  color: var(--muted); font: inherit; font-weight: 600; cursor: pointer; border-bottom: 3px solid transparent;
  border-radius: 0; white-space: nowrap; }
.tab .count { font-size: 22px; font-weight: 750; letter-spacing: -.02em; color: var(--ink); opacity: .55;
  font-variant-numeric: tabular-nums; background: none; padding: 0; }
.tab:hover { color: var(--ink); }
.tab[aria-selected=true] { color: var(--ink); border-bottom-color: var(--accent); }
.tab[aria-selected=true] .count { color: var(--accent); opacity: 1; }
main.wrap { padding-top: 28px; padding-bottom: 64px; }
.panel { display: grid; grid-template-columns: minmax(280px, 340px) 1fr; gap: 28px; align-items: start; }
.panel.no-form { grid-template-columns: 1fr; }
.panel + .panel { margin-top: 40px; }
.tabbed .panel + .panel { margin-top: 0; }
.side { position: sticky; top: calc(var(--bar, 120px) + 20px); display: grid; gap: 16px; }
.card { background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-lg);
  box-shadow: var(--shadow); padding: 20px; }
form.card { display: grid; gap: 14px; }
.form-title { margin: 0; font-size: 16px; font-weight: 700; }
.form-actions { display: flex; gap: 8px; align-items: center; }
.field { display: grid; gap: 6px; }
.field label { font-size: 13px; font-weight: 600; color: var(--muted); }
input, textarea, select { font: inherit; color: inherit; background: var(--bg); border: 1px solid var(--line);
  border-radius: var(--r-md); padding: 10px 12px; width: 100%%; transition: border-color .15s, background .15s; }
input:hover, textarea:hover, select:hover { border-color: var(--accent-line); }
input:focus, textarea:focus, select:focus { outline: none; border-color: var(--accent); background: var(--surface);
  box-shadow: 0 0 0 3px var(--accent-soft); }
input[type=checkbox] { width: 18px; height: 18px; accent-color: var(--accent); }
[aria-invalid=true] { border-color: var(--danger) !important; background: var(--danger-soft) !important; }
textarea { min-height: 96px; resize: vertical; }
button { font: inherit; border: 0; border-radius: var(--r-md); padding: 10px 16px; cursor: pointer; font-weight: 650;
  display: inline-flex; align-items: center; gap: 7px; }
button:focus-visible, .tab:focus-visible { outline: 3px solid var(--accent-line); outline-offset: 2px; }
.primary { background: var(--accent); color: var(--accent-ink); }
.primary:hover { filter: brightness(1.06); }
.primary:disabled { opacity: .6; cursor: wait; }
.ghost { background: transparent; color: var(--muted); padding: 7px 10px; font-weight: 600; }
.ghost:hover { background: var(--accent-soft); color: var(--ink); }
.ghost.danger:hover, .ghost.confirm { background: var(--danger-soft); color: var(--danger); }
.icon { width: 16px; height: 16px; flex: none; }
.list-area { display: grid; gap: 12px; min-width: 0; }
.panel-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.panel-head h2 { margin: 0 auto 0 0; font-size: 20px; font-weight: 700; letter-spacing: -.01em; }
.tools { display: flex; gap: 8px; }
.search { width: 220px; padding-left: 34px; background-image: url("data:image/svg+xml,%%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%%2397a1b2' stroke-width='2' stroke-linecap='round'%%3E%%3Ccircle cx='11' cy='11' r='7'/%%3E%%3Cpath d='m20 20-3.5-3.5'/%%3E%%3C/svg%%3E");
  background-repeat: no-repeat; background-position: 11px center; background-size: 16px; }
.sort { width: auto; }
.list { list-style: none; margin: 0; padding: 6px; display: grid; gap: 0; background: var(--surface);
  border: 1px solid var(--line); border-radius: var(--r-lg); box-shadow: var(--shadow); }
.list:empty { display: none; }
.list > li, .list > li.card { display: flex; gap: 14px; align-items: flex-start; padding: 14px 12px;
  border: 0; border-radius: var(--r-md); box-shadow: none; background: transparent; }
.list > li + li { box-shadow: 0 -1px 0 var(--line); }
.list > li:hover + li, .list > li.fresh + li { box-shadow: none; }
.list > li:hover { background: var(--row); }
.list > li.fresh { animation: fresh 1.6s ease-out; }
.avatar { width: 38px; height: 38px; border-radius: 50%%; flex: none; display: grid; place-items: center;
  font-weight: 700; font-size: 15px; color: hsl(var(--ah) 45%% 30%%); background: hsl(var(--ah) 70%% 90%%); }
:root[data-theme=dark] .avatar { color: hsl(var(--ah) 70%% 82%%); background: hsl(var(--ah) 30%% 24%%); }
@media (prefers-color-scheme: dark) { :root:not([data-theme=light]) .avatar { color: hsl(var(--ah) 70%% 82%%);
  background: hsl(var(--ah) 30%% 24%%); } }
.list > li .body { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.list > li h3 { margin: 0 0 2px; font-size: 15.5px; font-weight: 650; }
.fields { display: flex; flex-wrap: wrap; gap: 2px 16px; }
.when { color: var(--muted); font-size: 12px; margin-top: 4px; }
.list > li p { margin: 0 0 2px; }
.meta { color: var(--muted); font-size: 13px; }
.links { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 6px; }
.chip { font-size: 12px; font-weight: 600; padding: 2px 9px; border-radius: 999px; background: var(--accent-soft);
  color: var(--accent); }
.actions { display: flex; gap: 2px; flex: none; }
.empty { text-align: center; color: var(--muted); padding: 40px 20px; border: 1.5px dashed var(--line);
  border-radius: var(--r-lg); }
.empty strong { display: block; color: var(--ink); font-size: 15px; margin-bottom: 4px; }
.loading { color: var(--muted); padding: 18px 4px; }
.details { border-left: 4px solid var(--accent); }
.toasts { position: fixed; right: 20px; bottom: 20px; display: grid; gap: 8px; z-index: 20; max-width: min(380px, 90vw); }
.toast { display: flex; gap: 10px; align-items: flex-start; padding: 12px 14px; border-radius: var(--r-md);
  background: var(--surface); border: 1px solid var(--line); box-shadow: var(--shadow); font-weight: 550; }
.toast.error { border-color: var(--danger); color: var(--danger); background: var(--danger-soft); }
.toast.ok { border-color: var(--ok); color: var(--ok); background: var(--ok-soft); }
.pages-nav { gap: 6px; padding-bottom: 12px; }
.page-link { padding: 8px 14px; border-radius: 999px; color: var(--muted); font-weight: 600; text-decoration: none;
  white-space: nowrap; }
.page-link:hover { color: var(--ink); background: var(--row); }
.page-link[aria-current=page] { color: var(--accent-ink); background: var(--accent); }
.page-link:focus-visible { outline: 3px solid var(--accent-line); outline-offset: 2px; }
.page { display: grid; gap: 20px; max-width: 720px; }
.page > h2 { margin: 0; font-size: 24px; font-weight: 750; letter-spacing: -.015em; }
.search-form { grid-template-columns: 1fr auto; align-items: end; }
.message { margin: 0; min-height: 1.55em; font-weight: 600; }
.message.ok { color: var(--ok); }
.message.error { color: var(--danger); }
.plain-list { list-style: none; margin: 0; padding: 0; display: grid; }
.plain-list li { display: flex; justify-content: space-between; gap: 16px; padding: 10px 2px;
  border-top: 1px solid var(--line); overflow-wrap: anywhere; }
.plain-list li:first-child { border-top: 0; }
.plain-list h3 { margin: 0; font-size: 15px; font-weight: 600; }
.block-title { margin: 0 0 6px; font-size: 15px; font-weight: 700; }
@keyframes fresh { from { background: var(--accent-soft); } to { background: transparent; } }
@media (prefers-reduced-motion: reduce) { * { animation: none !important; transition: none !important; } }
@media (max-width: 860px) { .panel { grid-template-columns: 1fr; } .side { position: static; }
  .tools, .search { width: 100%%; } .tools .search { flex: 1; } }
@media (max-width: 520px) { .list > li { flex-wrap: wrap; } .actions { width: 100%%; justify-content: flex-end; }
  .toasts { left: 16px; right: 16px; max-width: none; } }
"""

ICONS = {
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "edit": '<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="m13.5 6.5 4 4"/>',
    "trash": '<path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/>',
    "eye": '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
    "moon": '<path d="M20 14.5A8 8 0 0 1 9.5 4 8 8 0 1 0 20 14.5z"/>',
}


def icon(name: str) -> str:
    return (f'<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{ICONS[name]}</svg>')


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
    plural = ent["name"].replace("_", " ")
    has_form = "create" in acts or "update" in acts
    lines = [f'  <section class="panel{"" if has_form else " no-form"}" id="{n}-section" data-tab="{n}" '
             f'aria-labelledby="{n}-tab">']
    if has_form:
        # Ekleme yoksa form yalnızca bir kayıt düzenlenirken görünür (tam deneme 192241: ödünç
        # ekleme backend'de yokken "Add" düğmesi görünüyor, basınca hata veriyordu)
        hidden = "" if "create" in acts else " hidden"
        button = "Add" if "create" in acts else "Save"
        title = f'Add {label(ent["singular"]).lower()}' if "create" in acts else f'Edit {label(ent["singular"]).lower()}'
        lines.append('    <div class="side">')
        lines.append(f'    <form id="{s}-form" class="card" novalidate{hidden}>')
        lines.append(f'      <h3 class="form-title" id="{s}-form-title">{title}</h3>')
        lines += [_input_html(ent, f, contract) for f in ent["fields"]]
        lines.append(f'      <div class="form-actions"><button id="{s}-submit" class="primary" type="submit">{button}</button>'
                     f'<button id="{s}-cancel" class="ghost" type="button" hidden>Cancel</button></div>')
        lines.append("    </form>")
        if "view" in acts:
            lines.append(f'    <div id="{s}-details" class="card details" hidden></div>')
        lines.append("    </div>")
    elif "view" in acts:
        lines.append(f'    <div id="{s}-details" class="card details" hidden></div>')
    lines.append('    <div class="list-area">')
    lines.append(f'      <div class="panel-head"><h2>{label(ent["name"])}</h2>'
                 + ('<div class="tools">'
                    f'<input id="{n}-search" class="search" type="search" placeholder="Filter {plural}" '
                    f'aria-label="Filter {plural}">'
                    f'<select id="{n}-sort" class="sort" aria-label="Sort {plural}">'
                    '<option value="new">Newest</option><option value="old">Oldest</option>'
                    '<option value="az">A–Z</option></select></div>' if "list" in acts else "")
                 + "</div>")
    if "list" in acts:
        lines += [f'      <div id="{n}-loading" class="loading">Loading {plural}…</div>',
                  f'      <ul id="{n}-list" class="list"></ul>',
                  f'      <div id="{n}-empty" class="empty" hidden></div>']
    lines.append("    </div>")
    lines.append("  </section>")
    return "\n".join(lines)


def _entity_js(ent: dict, contract: dict) -> str:
    s, n, c, cs = kebab(ent["singular"]), kebab(ent["name"]), camel(ent["name"]), camel(ent["singular"])
    acts = _actions(contract, ent["name"])
    base = f"/api/{ent['name']}"
    main_list = next((e for e in contract["endpoints"] if e["entity"] == ent["name"] and e["action"] == "list"
                      and not e.get("reuse")), {})
    search = bool(main_list.get("search"))
    shape = main_list.get("shape") or {}
    param = shape.get("param") or "q"
    unwrap = f'["{shape["wrap"][1]}"]' if shape.get("wrap") else ""
    one = label(ent["singular"])
    plural = ent["name"].replace("_", " ")
    out = []
    if "list" in acts:
        actions = []
        if "view" in acts:
            actions.append(f'''      actions.append(el("button", {{class: "ghost {s}-view", type: "button", title: "Show",
        "aria-label": "Show", onclick: () => show{cs}(item.id)}}, svgIcon("eye")));''')
        if "update" in acts:
            actions.append(f'''      actions.append(el("button", {{class: "ghost {s}-edit", type: "button", title: "Edit",
        "aria-label": "Edit", onclick: () => edit{cs}(item)}}, svgIcon("edit")));''')
        if "delete" in acts:
            actions.append(f'''      actions.append(el("button", {{class: "ghost danger {s}-delete", type: "button", title: "Delete",
        "aria-label": "Delete", onclick: (event) => confirmThen(event.currentTarget, () => delete{cs}(item.id))}},
        svgIcon("trash")));''')
        # Arama backend'de varsa ?q= ile, yoksa yüklenen kayıtlar içinde (her listede filtre var)
        q = (f' + (document.getElementById("{n}-search").value.trim() ? "?{param}=" + '
             f'encodeURIComponent(document.getElementById("{n}-search").value.trim()) : "")') if search else ""
        out.append(f'''async function load{c}() {{
  try {{
    const items = (await api("GET", "{base}"{q})){unwrap};
    LOADED["{ent['name']}"] = items;
    refreshChoices("{ent['name']}", items);
    document.getElementById("{n}-count").textContent = items.length;
    draw{c}();
  }} catch (err) {{
    showError(err.message === "Failed to fetch" ? "Cannot reach the server" : err.message);
  }} finally {{
    document.getElementById("{n}-loading").hidden = true;
  }}
}}

function draw{c}() {{
  const all = LOADED["{ent['name']}"] || [];
  const filter = document.getElementById("{n}-search").value.trim().toLowerCase();
  const items = sortItems("{ent['name']}", {"all" if search else 'all.filter((item) => matches("' + ent['name'] + '", item, filter))'},
                          document.getElementById("{n}-sort").value);
  const list = document.getElementById("{n}-list");
  list.replaceChildren();
  for (const item of items) {{
    const body = call("render{cs}", [item], () => defaultBody("{ent['name']}", item));
    body.classList.add("body");
    const links = linkedCounts("{ent['name']}", item.id);
    if (links.length) body.append(el("div", {{class: "links"}}, ...links.map((t) => el("span", {{class: "chip", text: t}}))));
    const actions = el("div", {{class: "actions"}});
{chr(10).join(actions)}
    const li = el("li", {{class: "{s} card", "data-id": item.id}}, avatarFor("{ent['name']}", item), body, actions);
    if (String(item.id) === FRESH["{ent['name']}"]) li.classList.add("fresh");
    list.append(li);
  }}
  const empty = document.getElementById("{n}-empty");
  empty.hidden = items.length > 0;
  empty.replaceChildren(...(filter
    ? [el("strong", {{text: "No {plural} match “" + filter + "”"}}), "Try a shorter filter."]
    : [el("strong", {{text: "No {plural} yet"}}), {'"Add the first one with the form."' if "create" in acts else '"They will appear here."'}]));
}}''')
        if search:
            out.append(f'''document.getElementById("{n}-search").addEventListener("input", () => {{
  clearTimeout(window.__{n}Search); window.__{n}Search = setTimeout(load{c}, 250);
}});''')
        else:
            out.append(f'''document.getElementById("{n}-search").addEventListener("input", draw{c});''')
        out.append(f'''document.getElementById("{n}-sort").addEventListener("change", draw{c});''')
    if "delete" in acts:
        out.append(f'''async function delete{cs}(id) {{
  try {{ await api("DELETE", "{base}/" + id); showNotice("{one} deleted"); await reloadAll(); }}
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
        idle = "Add" if "create" in acts else "Save"
        add_title = f"Add {one.lower()}" if "create" in acts else f"Edit {one.lower()}"
        edit = ""
        if "update" in acts:
            fills = "\n".join(f'  setField("{s}-{kebab(f["name"])}", item["{f["name"]}"]);' for f in ent["fields"])
            edit = f'''function edit{cs}(item) {{
  const form = document.getElementById("{s}-form");
{fills}
  form.dataset.editing = item.id;
  form.hidden = false;
  document.getElementById("{s}-submit").textContent = "Save";
  document.getElementById("{s}-form-title").textContent = "Edit {one.lower()}";
  document.getElementById("{s}-cancel").hidden = false;
  form.scrollIntoView({{behavior: "smooth", block: "center"}});
  form.querySelector("input, textarea, select")?.focus();
}}'''
        put = (f'form.dataset.editing ? api("PUT", "{base}/" + form.dataset.editing, data) : ' if "update" in acts else "")
        post = f'api("POST", "{base}", data)' if "create" in acts else "Promise.reject(new Error(\"Choose a record to edit\"))"
        hide_after = "" if "create" in acts else " form.hidden = true;"
        out.append(f'''function reset{cs}Form() {{
  const form = document.getElementById("{s}-form");
  form.reset(); delete form.dataset.editing;{hide_after}
  form.querySelectorAll("[aria-invalid]").forEach((x) => x.removeAttribute("aria-invalid"));
  document.getElementById("{s}-submit").textContent = "{idle}";
  document.getElementById("{s}-form-title").textContent = "{add_title}";
  document.getElementById("{s}-cancel").hidden = true;
}}
document.getElementById("{s}-cancel").addEventListener("click", reset{cs}Form);
document.getElementById("{s}-form").addEventListener("keydown", (event) => {{
  if (event.key === "Escape" && event.currentTarget.dataset.editing) reset{cs}Form();
}});
document.getElementById("{s}-form").addEventListener("submit", async (event) => {{
  event.preventDefault();
  const form = event.target, button = document.getElementById("{s}-submit");
  const editing = Boolean(form.dataset.editing);
  let data;
  try {{ data = call("read{cs}Form", [], () => ({{{default_read}}})); }}
  catch (err) {{ markEmpty(form); showError(err.message); return; }}
  button.disabled = true; button.textContent = "Saving…";
  try {{
    const saved = await ({put}{post});
    if (saved && saved.id !== undefined) {{
      FRESH["{ent['name']}"] = String(saved.id);
      setTimeout(() => {{ delete FRESH["{ent['name']}"]; }}, 1700);   // vurgu yalnızca bir kez
    }}
    reset{cs}Form(); showNotice(editing ? "{one} saved" : "{one} added"); await reloadAll();
  }} catch (err) {{ markEmpty(form); showError(err.message === "Failed to fetch" ? "Cannot reach the server" : err.message); }}
  finally {{ button.disabled = false; if (!form.dataset.editing) button.textContent = "{idle}"; }}
}});''' + ("\n" + edit if edit else ""))
    return "\n\n".join(out)


# ------------------------------------------------------------------ sayfa düzeni (belge sayfaları tarif ettiyse)
# Örnek belge (SLMS): iki sayfa ve menü, kök adres ilk sayfa, menüde geçerli sayfa vurgulu, sayfa
# başlıkları/etiketler/düğmeler ve "Book saved.", "3 books found", "No books found." metinleri belgedeki
# gibi. Sayfalar aynı dosyada; adres #sayfa ile değişir (sayfa yeniden yüklenmez).
def _endpoint(contract: dict, eid: str) -> dict:
    return next(e for e in contract["endpoints"] if e["id"] == eid)


def live_pages(contract: dict) -> list:
    """Sözleşmedeki sayfalardan uçları hâlâ olan bloklar (backend bir ucu yazamadıysa o blok düşer);
    ikiden az sayfa kalırsa sayfa düzeni kurulmaz, tek sayfa (sekmeli) kurulur."""
    have = {e["id"] for e in contract.get("endpoints") or []}
    out = []
    for page in contract.get("pages") or []:
        blocks = [b for b in page["blocks"] if b["endpoint"] in have]
        if any(b["kind"] in ("form", "search") for b in blocks):
            out.append({**page, "blocks": blocks})
    return out if len(out) >= 2 else []


def _esc(text) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _pages_html(contract: dict) -> tuple:
    nav = "".join(f'<a class="page-link" href="#{p["id"]}" data-page="{p["id"]}">{_esc(p["title"])}</a>'
                  for p in contract["pages"])
    body = []
    for p in contract["pages"]:
        pid = p["id"]
        lines = [f'  <section class="page" id="page-{pid}" data-page="{pid}" aria-labelledby="{pid}-heading" hidden>',
                 f'    <h2 id="{pid}-heading">{_esc(p["heading"])}</h2>']
        for b in p["blocks"]:
            ep = _endpoint(contract, b["endpoint"])
            ent = next(e for e in contract["entities"] if e["name"] == ep["entity"])
            s = kebab(ent["singular"])
            if b["kind"] == "form":
                lines.append(f'    <form id="{s}-form" class="card" novalidate>')
                for f in ent["fields"]:
                    html = _input_html(ent, f, contract)
                    if b["labels"].get(f["name"]):
                        text = _esc(b["labels"][f["name"]])
                        html = re.sub(r">[^<]*</label>", lambda m: f">{text}</label>", html, count=1)
                    lines.append(html)
                lines.append(f'      <div class="form-actions"><button id="{s}-submit" class="primary" '
                             f'type="submit">{_esc(b["button"])}</button></div>')
                lines.append(f'      <p id="{pid}-message" class="message" role="status" aria-live="polite"></p>')
                lines.append("    </form>")
            elif b["kind"] == "recent":
                lines += ['    <div class="card">',
                          '      <h3 class="block-title">Recently added</h3>',
                          f'      <ul id="{pid}-recent" class="plain-list"></ul>',
                          f'      <p id="{pid}-recent-empty" class="meta" hidden>Nothing saved yet.</p>',
                          "    </div>"]
            elif b["kind"] == "search":
                lines += [f'    <form id="{pid}-form" class="card search-form" role="search" novalidate>',
                          f'      <div class="field"><label for="{pid}-text">{_esc(b["label"])}</label>'
                          f'<input id="{pid}-text" type="search" maxlength="200"></div>',
                          f'      <button id="{pid}-submit" class="primary" type="submit">{_esc(b["button"])}</button>',
                          "    </form>",
                          '    <div class="card">',
                          f'      <p id="{pid}-count" class="message" role="status" aria-live="polite"></p>',
                          f'      <ul id="{pid}-results" class="plain-list"></ul>',
                          "    </div>"]
        lines.append("  </section>")
        body.append("\n".join(lines))
    return nav, "\n".join(body)


PAGES_COMMON = """const SERVER_ERROR = %(server)s;
const PAGES = %(pages)s;
async function pageApi(method, path, body) {   // sunucuya ulaşılamazsa belgedeki metin
  try { return await api(method, path, body); }
  catch (err) { if (err instanceof TypeError) throw new Error(SERVER_ERROR); throw err; }
}
function say(id, text, kind) {
  const box = document.getElementById(id);
  box.textContent = text; box.className = "message" + (kind ? " " + kind : "");
}
function itemsOf(data, key) { return Array.isArray(data) ? data : (data && Array.isArray(data[key]) ? data[key] : []); }
function lineFor(table, item, render) {
  const li = el("li", {"data-id": item.id});
  const custom = typeof window[render] === "function";   // modelin yazdığı görünüm varsa o
  li.append(call(render, [item], () => el("span", {text: titleOf(table, item)})));
  if (!custom && item.created_at) li.append(el("span", {class: "when", text: formatDate(item.created_at)}));
  return li;
}
function showPage() {
  const asked = decodeURIComponent(location.hash.slice(1));
  const page = PAGES.includes(asked) ? asked : PAGES[0];
  for (const section of document.querySelectorAll(".page")) section.hidden = section.dataset.page !== page;
  for (const link of document.querySelectorAll(".page-link")) {
    if (link.dataset.page === page) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current");
  }
  const heading = document.getElementById(page + "-heading");
  document.title = (heading ? heading.textContent + " · " : "") + APP_NAME;
}
addEventListener("hashchange", showPage);"""

RECENT_JS = """async function loadRecent%(fn)s() {
  try {
    const items = itemsOf(await pageApi("GET", %(path)s), %(key)s)
      .sort((a, b) => b.id - a.id).slice(0, %(limit)d);   // en yeni önce
    document.getElementById("%(pid)s-recent").replaceChildren(...items.map((item) => lineFor(%(table)s, item, "render%(cs)s")));
    document.getElementById("%(pid)s-recent-empty").hidden = items.length > 0;
  } catch (err) { say("%(pid)s-message", err.message, "error"); }
}"""

FORM_JS = """document.getElementById("%(s)s-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target, button = document.getElementById("%(s)s-submit");
  let data;
  try { data = call("read%(cs)sForm", [], () => ({%(read)s})); }
  catch (err) { markEmpty(form); say("%(pid)s-message", err.message, "error"); return; }
  button.disabled = true;
  try {
    await pageApi("POST", %(path)s, data);
    form.reset();
    say("%(pid)s-message", %(saved)s, "ok");
    form.querySelector("input, textarea, select")?.focus();
    %(after)s
  } catch (err) { say("%(pid)s-message", err.message, "error"); }
  finally { button.disabled = false; }
});"""

SEARCH_JS = """document.getElementById("%(pid)s-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = document.getElementById("%(pid)s-text").value.trim();
  const results = document.getElementById("%(pid)s-results");
%(empty)s  try {
    const items = itemsOf(await pageApi("GET", %(path)s + (text ? "?%(param)s=" + encodeURIComponent(text) : "")), %(key)s);
    results.replaceChildren(...items.map((item) => lineFor(%(table)s, item, "render%(cs)s")));
    const found = %(found)s.replace("{n}", items.length);
    say("%(pid)s-count", !items.length ? %(none)s :
        items.length === 1 ? found.replace(/^1 (\\S+?)s\\b/, "1 $1") : found);   // "1 book found"
  } catch (err) { results.replaceChildren(); say("%(pid)s-count", err.message, "error"); }
});"""


def _pages_js(contract: dict) -> str:
    server = (contract.get("texts") or {}).get("server_error") or "Cannot reach the server"
    out = [PAGES_COMMON % {"server": json.dumps(server), "pages": json.dumps([p["id"] for p in contract["pages"]])}]
    loaders = []
    for p in contract["pages"]:
        pid = p["id"]
        fn = camel(pid.replace("-", "_"))
        recent = any(b["kind"] == "recent" for b in p["blocks"])
        for b in p["blocks"]:
            ep = _endpoint(contract, b["endpoint"])
            ent = next(e for e in contract["entities"] if e["name"] == ep["entity"])
            shape = ep.get("shape") or {}
            v = {"pid": pid, "fn": fn, "s": kebab(ent["singular"]), "cs": camel(ent["singular"]),
                 "table": json.dumps(ent["name"]), "path": json.dumps(ep["path"]),
                 "key": json.dumps(shape["wrap"][1] if shape.get("wrap") else "")}
            if b["kind"] == "recent":
                loaders.append(f"loadRecent{fn}")
                out.append(RECENT_JS % dict(v, limit=int(b["limit"])))
            elif b["kind"] == "form":
                read = ", ".join(f'"{f["name"]}": readField("{v["s"]}-{kebab(f["name"])}", "{f["type"]}")'
                                 for f in ent["fields"])
                saved = b.get("saved") or f"{label(ent['singular'])} saved."
                out.append(FORM_JS % dict(v, read=read, saved=json.dumps(saved),
                                          after=f"await loadRecent{fn}();" if recent else ""))
            elif b["kind"] == "search":
                empty = (f'  if (!text) {{ results.replaceChildren(); say("{pid}-count", ""); return; }}   '
                         "// belge: boş aramada hiçbir kayıt listelenmez\n") if b.get("empty_none") else ""
                out.append(SEARCH_JS % dict(v, param=shape.get("param") or "q", empty=empty,
                                            found=json.dumps(b.get("found") or "{n} found"),
                                            none=json.dumps(b.get("none") or "Nothing found.")))
    out.append("showPage();\ndocument.addEventListener(\"DOMContentLoaded\", () => { "
               + " ".join(f"{fn}();" for fn in loaders) + " });")
    return "\n\n".join(out)


def assemble(contract: dict, functions: str = "") -> str:
    app = str(contract.get("app_name") or "App").replace("_", " ").strip() or "App"
    if app == app.lower():
        app = app.title()   # "library_manager" → "Library Manager"
    entities = [e for e in contract["entities"] if _actions(contract, e["name"])]
    loads = [f"load{camel(e['name'])}" for e in entities if "list" in _actions(contract, e["name"])]
    draws = [f"draw{camel(e['name'])}" for e in entities if "list" in _actions(contract, e["name"])]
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
    # bağlı kayıt sayısı: üye kartında "2 enrollments" (bu tabloya bağlanan listelenen tablolar)
    backlinks = {}
    for e in entities:
        if "list" not in _actions(contract, e["name"]):
            continue
        for fname, target in ref_fields.get(e["name"], {}).items():
            backlinks.setdefault(target, []).append({"table": e["name"], "field": fname,
                                                     "label": e["name"].replace("_", " ")})
    bools = {e["name"]: [f["name"] for f in e["fields"] if f["type"] == "BOOLEAN"] for e in entities}
    later = {f"load{camel(e['name'])}" for e in entities if ref_fields.get(e["name"])}
    listed = [e for e in entities if "list" in _actions(contract, e["name"])]
    tabbed = len(entities) > 1
    tabs = "".join(
        f'<button class="tab" role="tab" id="{kebab(e["name"])}-tab" data-tab="{kebab(e["name"])}" '
        f'aria-controls="{kebab(e["name"])}-section" aria-selected="false" type="button">'
        f'<span>{label(e["name"])}</span>'
        + (f'<span class="count" id="{kebab(e["name"])}-count">0</span>' if e in listed else "")
        + "</button>" for e in entities)
    body = "\n".join(_entity_html(e, contract) for e in entities)
    entity_js = "\n\n".join(_entity_js(e, contract) for e in entities)
    paged = bool(live_pages(contract))
    if paged:
        contract = {**contract, "pages": live_pages(contract)}
        tabs, body = _pages_html(contract)
        entity_js = _pages_js(contract)
        loads, draws, later, tabbed = [], [], set(), False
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
<header class="appbar"><div class="wrap">
  <div class="top"><div class="logo" aria-hidden="true">{app[:1].upper()}</div><h1>{app}</h1>
    <button id="theme-toggle" class="ghost theme" type="button" aria-label="Switch light or dark theme" title="Theme">{icon("moon")}</button></div>
  {f'<nav class="tabs pages-nav" aria-label="Pages">{tabs}</nav>' if paged else
   f'<nav class="tabs" role="tablist" aria-label="Sections"{"" if tabbed else " hidden"}>{tabs}</nav>'}
</div></header>
<main class="wrap{" tabbed" if tabbed else ""}">
{body}
</main>
<div class="toasts" aria-live="polite">
  <div id="notice" class="toast ok" role="status" hidden></div>
  <div id="error-message" class="toast error" role="alert" hidden></div>
</div>
<script>
// ==== FEATURES (written by the frontend agent; a mistake here cannot break the page) ====
{functions.strip()}
// ==== END FEATURES ====
</script>
<script>
const API_BASE = "{API_BASE}";
const APP_NAME = {json.dumps(app)};
const REFERENCES = {json.dumps(refs)};
const NAMES = {json.dumps(names)};
const REF_FIELDS = {json.dumps(ref_fields)};
const BACKLINKS = {json.dumps(backlinks)};
const BOOL_FIELDS = {json.dumps(bools)};
const ICONS = {json.dumps(ICONS)};
const LOADED = {{}};
const FRESH = {{}};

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

function svgIcon(name) {{
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  for (const [k, v] of Object.entries({{class: "icon", viewBox: "0 0 24 24", fill: "none", stroke: "currentColor",
    "stroke-width": "2", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true"}})) svg.setAttribute(k, v);
  const holder = new DOMParser().parseFromString(
    '<svg xmlns="http://www.w3.org/2000/svg">' + ICONS[name] + "</svg>", "image/svg+xml").documentElement;
  svg.append(...holder.childNodes);
  return svg;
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

function titleOf(table, item) {{
  const v = item[NAMES[table]];
  if (v !== undefined && v !== null && v !== "" && NAMES[table] !== "id") return String(v);
  const ref = Object.entries(REF_FIELDS[table] || {{}})[0];   // başlık alanı yoksa: bağlı kaydın adı (ödünç → kitap)
  return ref ? refName(ref[1], item[ref[0]]) : "#" + item.id;
}}

function showValue(table, key, value) {{
  if ((REF_FIELDS[table] || {{}})[key]) return refName(REF_FIELDS[table][key], value);
  if ((BOOL_FIELDS[table] || []).includes(key)) return value ? "Yes" : "No";
  if (/date|_at$/.test(key)) return formatDate(value);
  return value === null || value === undefined || value === "" ? "—" : String(value);
}}

function defaultBody(table, item) {{   // modelin render fonksiyonu yoksa ya da çalışmazsa
  const titleKey = NAMES[table] !== "id" ? NAMES[table] : Object.keys(REF_FIELDS[table] || {{}})[0];
  const rest = Object.keys(item).filter((k) => !["id", "created_at", titleKey].includes(k));
  return el("div", {{}},
    el("h3", {{text: titleOf(table, item)}}),
    el("div", {{class: "fields"}}, ...rest.map((k) => el("span", {{class: "meta",
      text: k.replace(/_id$/, "").replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase()) + ": " + showValue(table, k, item[k])}}))),
    item.created_at ? el("div", {{class: "when", text: "Added " + formatDate(item.created_at)}}) : null);
}}

function avatarFor(table, item) {{
  const title = titleOf(table, item);
  let h = 0;
  for (const ch of title) h = (h * 31 + ch.codePointAt(0)) % 360;
  const letters = title.startsWith("#") ? title.slice(0, 3) : title.split(/\\s+/).slice(0, 2).map((w) => w[0]).join("").toUpperCase();
  const a = el("span", {{class: "avatar", "aria-hidden": "true", text: letters}});
  a.style.setProperty("--ah", h);
  return a;
}}

function matches(table, item, filter) {{
  if (!filter) return true;
  const refs = REF_FIELDS[table] || {{}};
  const text = Object.entries(item).map(([k, v]) => refs[k] ? refName(refs[k], v) : v).join(" ").toLowerCase();
  return text.includes(filter);
}}

function sortItems(table, items, how) {{
  const list = [...items];
  if (how === "old") list.sort((a, b) => a.id - b.id);
  else if (how === "az") list.sort((a, b) => titleOf(table, a).localeCompare(titleOf(table, b)));
  else list.sort((a, b) => b.id - a.id);
  return list;
}}

function linkedCounts(table, id) {{
  return (BACKLINKS[table] || []).map((link) => {{
    const n = (LOADED[link.table] || []).filter((x) => String(x[link.field]) === String(id)).length;
    return n ? n + " " + (n === 1 ? link.label.replace(/s$/, "") : link.label) : null;
  }}).filter(Boolean);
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

function markEmpty(form) {{
  let first = null;
  form.querySelectorAll("[required]").forEach((input) => {{
    const empty = !String(input.value || "").trim();
    if (empty) {{ input.setAttribute("aria-invalid", "true"); first = first || input; }}
    else input.removeAttribute("aria-invalid");
  }});
  first?.focus();
}}
document.addEventListener("input", (event) => event.target.removeAttribute?.("aria-invalid"));

function confirmThen(button, action) {{
  if (button.dataset.confirm) {{ action(); return; }}
  button.dataset.confirm = "1";
  button.classList.add("confirm");
  button.append(el("span", {{text: "Confirm delete"}}));
  setTimeout(() => {{ delete button.dataset.confirm; button.classList.remove("confirm");
    button.querySelector("span")?.remove(); }}, 4000);
}}

let errorTimer, noticeTimer;
function showError(message) {{
  const box = document.getElementById("error-message");
  box.textContent = message; box.hidden = false;
  clearTimeout(errorTimer); errorTimer = setTimeout(clearError, 6000);
}}
function clearError() {{ document.getElementById("error-message").hidden = true; }}
function showNotice(message) {{
  clearError();
  const box = document.getElementById("notice");
  box.textContent = message; box.hidden = false;
  clearTimeout(noticeTimer); noticeTimer = setTimeout(() => {{ box.hidden = true; }}, 2500);
}}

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
  [{", ".join(draws)}].forEach((draw) => draw());   // bağlı kayıt sayıları güncel olsun
}}

// ---- sekmeler ve tema (tercihler bu tarayıcıda hatırlanır)
function remember(key, value) {{ try {{ localStorage.setItem(key, value); }} catch (e) {{}} }}
function recall(key) {{ try {{ return localStorage.getItem(key); }} catch (e) {{ return null; }} }}

function showTab(name) {{
  const tabs = [...document.querySelectorAll(".tab")];
  if (!tabs.length) return;
  if (!tabs.some((t) => t.dataset.tab === name)) name = tabs[0].dataset.tab;
  for (const t of tabs) t.setAttribute("aria-selected", String(t.dataset.tab === name));
  for (const p of document.querySelectorAll(".panel")) p.hidden = p.dataset.tab !== name;
  remember("tab:" + document.title, name);
}}
document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => showTab(t.dataset.tab)));
document.querySelector(".tabs").addEventListener("keydown", (event) => {{
  const tabs = [...document.querySelectorAll(".tab")], i = tabs.indexOf(document.activeElement);
  if (i < 0 || !["ArrowLeft", "ArrowRight"].includes(event.key)) return;
  const next = tabs[(i + (event.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];
  next.focus(); showTab(next.dataset.tab);
}});
document.getElementById("theme-toggle").addEventListener("click", () => {{
  const dark = document.documentElement.dataset.theme === "dark" ||
    (!document.documentElement.dataset.theme && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.dataset.theme = dark ? "light" : "dark";
  remember("theme", document.documentElement.dataset.theme);
}});
if (recall("theme")) document.documentElement.dataset.theme = recall("theme");
function fitBar() {{   // sabit form üst çubuğun altında dursun (sekmeli/sekmesiz yükseklik farklı)
  document.documentElement.style.setProperty("--bar", document.querySelector(".appbar").offsetHeight + "px");
}}
fitBar(); addEventListener("resize", fitBar);
document.addEventListener("keydown", (event) => {{   // '/' görünen listenin filtresine
  if (event.key !== "/" || /input|textarea|select/i.test(document.activeElement.tagName)) return;
  const box = [...document.querySelectorAll(".panel:not([hidden]) .search")][0];
  if (box) {{ event.preventDefault(); box.focus(); }}
}});
{"showTab(recall('tab:' + document.title));" if tabbed else ""}

{entity_js}

{"" if paged else 'document.addEventListener("DOMContentLoaded", reloadAll);'}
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

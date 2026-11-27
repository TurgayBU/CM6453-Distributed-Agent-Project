"""
Parça parça yapım (Sprint 5): Master gereksinimden plan.md hazırlar.

Plan tek bir LLM cevabıyla yazılmaz. Küçük modeller uzun ve tutarlı bir belgeyi tek
seferde yazamıyor (tam denemelerde backend'in 250 satırı tek seferde yazılınca bir yer
düzelirken başka yer bozuluyordu). Önce parça listesi istenir, sonra her parça ayrı bir
istekle detaylandırılır; her istekte önceki parçaların kaynak ve alan adları verilir ki
plan kendi içinde tutarlı kalsın. Her cevap kodla doğrulanır ve sadeleştirilir.

    make_plan(llm, requirement) -> plan (worker-agents/common/plan_parts.py biçimi)
    plan_markdown(plan) -> plan.md metni
    save_plan(conn, requirement_id, plan) / load_plan(conn, requirement_id)
"""
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Callable, Optional

_COMMON = str(Path(__file__).resolve().parent.parent / "worker-agents" / "common")
if _COMMON not in sys.path:
    sys.path.insert(0, _COMMON)

from plan_parts import FIELD_TYPES, METHODS, endpoint_key, ident, normalize_path  # noqa: E402

MAX_PARTS = 5
TRIES = 2


def _json(raw) -> Optional[dict]:
    text = str(raw or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[4:] if text.startswith("json") else text
    try:
        data = json.loads(text)
    except ValueError:
        m = re.search(r"\{.*\}", text, flags=re.S)
        try:
            data = json.loads(m.group(0)) if m else None
        except ValueError:
            data = None
    return data if isinstance(data, dict) else None


def _ask(llm, prompt: str):
    try:
        return llm.generate(prompt, json_mode=True)
    except TypeError:  # json_mode bilmeyen (sahte) LLM
        return llm.generate(prompt)


# ------------------------------------------------------------------ 1. parça listesi
def parts_prompt(requirement: str, max_parts: int = MAX_PARTS) -> str:
    return "\n".join([
        "You are the Master agent of a software team. Plan the project below as a list of "
        "small features that will be built one after another.",
        "",
        f"Project requirement:\n{requirement}",
        "",
        "Rules:",
        f"1. 2 to {max_parts} features. Each feature is ONE user-visible capability that can be "
        "built and tested on its own, e.g. 'Add a note', 'List notes', 'Delete a note'.",
        "2. Order them so later features build on earlier ones (create before list, list before "
        "delete or update).",
        "3. Cover the whole requirement and nothing more. Do NOT make a feature for storage, "
        "the database or setup: the tables are created automatically.",
        '4. Reply with JSON only: {"parts": [{"name": "Add a note", "goal": "one sentence"}]}',
    ])


def parse_parts(raw, max_parts: int = MAX_PARTS) -> Optional[list]:
    data = _json(raw)
    items = data.get("parts") if data else None
    if not isinstance(items, list):
        return None
    out = []
    for item in items:
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict):
            continue
        name = " ".join(str(item.get("name") or item.get("title") or "").split())[:80]
        if name and name.lower() not in {p["name"].lower() for p in out}:
            out.append({"name": name, "goal": " ".join(str(item.get("goal") or item.get("description")
                                                           or "").split())[:200]})
    return out[:max_parts] or None


# ------------------------------------------------------------------ 2. parçayı detaylandırma
def part_prompt(requirement: str, part: dict, number: int, total: int, plan_so_far: dict) -> str:
    known = []
    for name, fields in plan_so_far.get("resources", {}).items():
        known.append(f"- table {name}: " + ", ".join(f"{f['name']} {f['type']}" for f in fields))
    done = [f"- {endpoint_key(ep)[0]} {endpoint_key(ep)[1]}"
            for p in plan_so_far.get("parts", []) for ep in p.get("endpoints", [])]
    return "\n".join([
        "You are the Master agent of a software team. Describe ONE feature of the project in "
        "detail so that the database, backend, frontend and testing agents can build it.",
        "",
        f"Project requirement:\n{requirement}",
        "",
        f"Feature {number} of {total}: {part['name']}" + (f" - {part['goal']}" if part.get("goal") else ""),
        "",
        *(["Tables already planned (reuse these names and fields, add fields only if needed):", *known, ""]
          if known else []),
        *(["Endpoints already planned by earlier features (do not repeat them):", *done, ""]
          if done else []),
        "Rules:",
        "1. resource: the SQLite table this feature works on, plural lowercase English "
        "(e.g. notes, books, members).",
        "2. fields: the table columns this feature needs, without id (it is added automatically). "
        f"type is one of {', '.join(FIELD_TYPES)}.",
        "3. endpoints: ONLY the REST endpoints this feature needs. Paths start with /api/<resource>; "
        "a single record is /api/<resource>/<id>. method is GET, POST, PUT or DELETE. body lists "
        "the JSON fields sent with POST/PUT.",
        "4. ui: one sentence describing the part of the web page for this feature.",
        "5. acceptance: 2 or 3 short checks that prove the feature works, with status codes.",
        "6. Reply with JSON only:",
        '{"resource": "notes", "fields": [{"name": "title", "type": "TEXT"}], '
        '"endpoints": [{"method": "POST", "path": "/api/notes", "body": ["title"]}], '
        '"ui": "A form with a title box and an Add button", '
        '"acceptance": ["POST /api/notes with a title returns 201 and the new id", '
        '"POST /api/notes without a title returns 400"]}',
    ])


def parse_part(raw, plan_so_far: dict) -> Optional[dict]:
    data = _json(raw)
    if not data:
        return None
    endpoints, seen = [], {endpoint_key(ep) for p in plan_so_far.get("parts", [])
                           for ep in p.get("endpoints", [])}
    for ep in data.get("endpoints") or []:
        if not isinstance(ep, dict):
            continue
        method = str(ep.get("method", "")).upper().strip()
        path = normalize_path(ep.get("path"))
        if method not in METHODS or len(path.split("/")) < 3:
            continue
        key = (method, path)
        if key in seen:
            continue
        seen.add(key)
        body = [ident(b) for b in ep.get("body") or [] if ident(b)] if method in ("POST", "PUT", "PATCH") else []
        endpoints.append({"method": method, "path": path, **({"body": body} if body else {})})
    resource = ident(data.get("resource"))
    if not resource and endpoints:
        resource = endpoints[0]["path"].split("/")[2]
    fields = []
    for f in data.get("fields") or []:
        if isinstance(f, str):
            f = {"name": f}
        if not isinstance(f, dict):
            continue
        name = ident(f.get("name"))
        kind = str(f.get("type") or "TEXT").upper().split("(")[0].strip()
        if name and name != "id" and name not in {x["name"] for x in fields}:
            fields.append({"name": name, "type": kind if kind in FIELD_TYPES else "TEXT"})
    if not endpoints and not data.get("ui"):
        return None  # ne endpoint ne ekran: bu cevap işe yaramaz
    return {
        "resource": resource,
        "fields": fields,
        "endpoints": endpoints,
        "ui": " ".join(str(data.get("ui") or "").split())[:240],
        "acceptance": [" ".join(str(a).split())[:200] for a in data.get("acceptance") or []
                       if str(a).strip()][:4],
    }


# Parça adındaki niyet → endpoint türü (İngilizce ve Türkçe)
INTENTS = (
    (("POST", False), ("add", "create", "new", "register", "ekle", "olustur",
                       "oluştur", "kaydet", "yeni")),
    (("DELETE", True), ("delete", "remove", "sil", "kaldir", "kaldır")),
    (("PUT", True), ("update", "edit", "change", "modify", "guncelle", "güncelle", "duzenle",
                     "düzenle", "degistir", "değiştir")),
    (("GET", True), ("detail", "view", "open", "single", "detay", "ayrinti", "ayrıntı", "goruntule",
                     "görüntüle")),
    (("GET", False), ("list", "display", "show", "browse", "search", "listele", "goster", "göster",
                      "ara", "liste")),
)


def _intent_of(part: dict) -> set:
    text = f"{part.get('name', '')} {part.get('goal', '')}".lower()
    words = set(re.findall(r"[a-zçğıöşü]+", text))
    return {kind for kind, keys in INTENTS if any(k in words or any(w.startswith(k) for w in words)
                                                    for k in keys)}


def rebalance(plan: dict) -> dict:
    """Model çoğu zaman bütün endpoint'leri ilk parçaya yazıyor (tam deneme: 'Store note data'
    parçası 5 endpoint'in 5'ini aldı, 'Not ekle / listele / sil' parçaları boş kaldı; backend ve
    testler fiilen tek seferde yazıldı). Her endpoint, adı o işi anlatan (ekle → POST, sil →
    DELETE, güncelle → PUT, detay → GET /<id>) ilk parçaya taşınır. Liste endpoint'i, kaynağın
    ilk parçasında kalır: eklenen kayıt görülsün ve backend her parçada denenebilsin."""
    parts = plan.get("parts") or []
    intents = [_intent_of(p) for p in parts]
    first_of = {}
    for i, part in enumerate(parts):
        for ep in part.get("endpoints", []):
            first_of.setdefault(ep["path"].split("/")[2], i)
    for i, part in enumerate(parts):
        keep = []
        for ep in part.get("endpoints", []):
            resource = ep["path"].split("/")[2]
            kind = (ep["method"], "<" in ep["path"])
            target = next((j for j, wants in enumerate(intents) if kind in wants), None)
            is_list = kind == ("GET", False)
            if is_list and target is not None and target > first_of.get(resource, i):
                target = first_of.get(resource, i)
            if target is not None and target != i and not (is_list and i == first_of.get(resource)):
                parts[target].setdefault("endpoints", []).append(ep)
                if not parts[target].get("resource"):
                    parts[target]["resource"] = part.get("resource", resource)
            else:
                keep.append(ep)
        part["endpoints"] = keep
    order = {"GET": 0, "POST": 1, "PUT": 2, "DELETE": 3}
    for part in parts:
        part["endpoints"].sort(key=lambda ep: ("<" in ep["path"], order.get(ep["method"], 9)))
    return plan


def _ensure_list_endpoint(detail: dict, plan: dict) -> None:
    """Bir kaynağın ilk parçası liste endpoint'ini de (GET /api/<kaynak>) içerir. Parça
    'Not ekleme' gibi yalnızca POST olsa bile: eklenen kaydın görüldüğü (ve backend'in her
    parçada denendiği) bir liste gerekir; sonraki 'Notları listele' parçası ekrana kalır."""
    eps = detail.get("endpoints") or []
    resources = {ep["path"].split("/")[2] for ep in eps if len(ep["path"].split("/")) > 2}
    planned = {endpoint_key(ep) for p in plan.get("parts", []) for ep in p.get("endpoints", [])}
    for res in sorted(resources):
        key = ("GET", f"/api/{res}")
        if key not in planned and key not in {endpoint_key(ep) for ep in eps}:
            eps.insert(0, {"method": "GET", "path": f"/api/{res}"})
    detail["endpoints"] = eps


# ------------------------------------------------------------------ plan
def fallback_plan(requirement: str) -> dict:
    """LLM parça listesi veremezse: tek parça, gereksinimin kendisi (roller tek parçayı
    tek seferde yapımla aynı şekilde yapar)."""
    return {"requirement": requirement, "resources": {}, "fallback": True,
            "parts": [{"no": 1, "name": "Gereksinimin tamamı", "goal": requirement[:200],
                       "resource": "", "fields": [], "endpoints": [], "ui": "", "acceptance": []}]}


def make_plan(llm, requirement: str, max_parts: int = MAX_PARTS,
              on_step: Optional[Callable[[str], None]] = None) -> dict:
    """Önce parça listesi, sonra her parça için ayrı bir detaylandırma isteği."""
    say = on_step or (lambda _msg: None)
    names = None
    for _ in range(TRIES):
        try:
            names = parse_parts(_ask(llm, parts_prompt(requirement, max_parts)), max_parts)
        except Exception:  # noqa: BLE001  LLM kapalı / zaman aşımı
            names = None
        if names:
            break
    if not names:
        say("Plan: parça listesi çıkarılamadı; tek parçalık plan kullanılıyor")
        return fallback_plan(requirement)
    say(f"Plan: {len(names)} parça — " + ", ".join(p["name"] for p in names))

    plan = {"requirement": requirement, "parts": [], "resources": {}}
    for number, item in enumerate(names, 1):
        detail = None
        for _ in range(TRIES):
            try:
                detail = parse_part(_ask(llm, part_prompt(requirement, item, number, len(names), plan)), plan)
            except Exception:  # noqa: BLE001
                detail = None
            if detail:
                break
        detail = detail or {"resource": "", "fields": [], "endpoints": [], "ui": "", "acceptance": []}
        _ensure_list_endpoint(detail, plan)
        part = {"no": number, "name": item["name"], "goal": item.get("goal", ""), **detail}
        plan["parts"].append(part)
        if part["resource"]:
            fields = plan["resources"].setdefault(part["resource"], [])
            for f in part["fields"]:
                if f["name"] not in {x["name"] for x in fields}:
                    fields.append(f)
        eps = ", ".join(f"{e['method']} {e['path']}" for e in part["endpoints"]) or "yalnızca ekran"
        say(f"Plan: {number}. parça detaylandırıldı ({part['name']}: {eps})")
    if not any(p["endpoints"] for p in plan["parts"]):
        say("Plan: hiçbir parçada endpoint yok; tek parçalık plan kullanılıyor")
        return fallback_plan(requirement)
    before = [len(p["endpoints"]) for p in plan["parts"]]
    rebalance(plan)
    after = [len(p["endpoints"]) for p in plan["parts"]]
    if after != before:
        say("Plan: endpoint'ler parçaların adına göre dağıtıldı (" +
            ", ".join(f"{p['no']}. parça: {n}" for p, n in zip(plan["parts"], after)) + ")")
    return plan


def plan_markdown(plan: dict) -> str:
    lines = ["# Yapım planı (parça parça)", "", f"Gereksinim: {plan.get('requirement', '')}", ""]
    if plan.get("resources"):
        lines += ["## Tablolar", ""]
        for name, fields in plan["resources"].items():
            cols = ", ".join(f"`{f['name']}` {f['type']}" for f in fields) or "-"
            lines.append(f"- **{name}**: `id` INTEGER, {cols}")
        lines.append("")
    lines += ["## Parçalar", ""]
    for part in plan.get("parts", []):
        lines.append(f"### {part['no']}. {part['name']}")
        if part.get("goal"):
            lines += ["", part["goal"]]
        if part.get("endpoints"):
            lines += ["", "Endpoint'ler:"]
            for ep in part["endpoints"]:
                body = f" — gövde: {', '.join(ep['body'])}" if ep.get("body") else ""
                lines.append(f"- `{ep['method']} {ep['path']}`{body}")
        if part.get("ui"):
            lines += ["", f"Ekran: {part['ui']}"]
        if part.get("acceptance"):
            lines += ["", "Bitti sayılır:"] + [f"- {a}" for a in part["acceptance"]]
        lines.append("")
    return "\n".join(lines)


# ------------------------------------------------------------------ veritabanı
def _ensure(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS build_plans (
        requirement_id INTEGER PRIMARY KEY REFERENCES requirements(id) ON DELETE CASCADE,
        mode TEXT NOT NULL, plan TEXT NOT NULL)""")


def save_plan(conn, requirement_id: int, plan: dict, mode: str = "parca") -> None:
    _ensure(conn)
    conn.execute("INSERT OR REPLACE INTO build_plans(requirement_id, mode, plan) VALUES (?, ?, ?)",
                 (requirement_id, mode, json.dumps(plan, ensure_ascii=False)))


def load_plan(conn, requirement_id) -> Optional[dict]:
    try:
        row = conn.execute("SELECT plan FROM build_plans WHERE requirement_id = ?",
                           (requirement_id,)).fetchone()
        return json.loads(row[0]) if row else None
    except (sqlite3.Error, ValueError, TypeError):
        return None

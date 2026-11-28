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
import spec_docs  # noqa: E402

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


# ------------------------------------------------------------------ katmanlı plan
ACTIONS = ("list", "create", "view", "update", "delete")
ACTION_ENDPOINT = {"list": ("GET", ""), "create": ("POST", ""), "view": ("GET", "/<id>"),
                   "update": ("PUT", "/<id>"), "delete": ("DELETE", "/<id>")}
ACTION_LABEL = {"list": "listeleme", "create": "ekleme", "view": "ayrıntı", "update": "güncelleme",
                "delete": "silme"}
MAX_FEATURES = 8


def analysis_prompt(requirement: str) -> str:
    # Örnek cevap bilerek yer tutuculu: somut bir örnek (notes, books) verilince modeller onu
    # kopyaladı (ölçüm: not uygulamasına books/members, yapılacaklar listesine notes yazıldı)
    return "\n".join([
        "You are the Master agent of a software team. Analyse ONLY the requirement below before "
        "anything is built. The team builds a small web app: a JSON REST API, a SQLite database "
        "and one HTML page.",
        "",
        f"Requirement:\n<<<\n{requirement}\n>>>",
        "",
        "Write:",
        "1. app_name: a short English name for this app.",
        "2. entities: the kinds of records THIS requirement talks about, nothing else. name: plural "
        "lowercase English table name; singular: its singular; source: the word of the "
        "requirement it comes from, copied exactly as written there. fields: the columns "
        f"(without id and created_at); type is one of {', '.join(FIELD_TYPES)}; required: true if "
        "a record makes no sense without it; max_length for TEXT. A link to another table is a "
        "field named <singular>_id with type INTEGER.",
        "3. operations: what the users of THIS requirement must be able to do, each written as "
        f"ONE action on an entity: {', '.join(ACTIONS)}. A domain action becomes one of these "
        "(borrowing = create on the loans table, returning = update on it, cancelling an "
        "appointment = delete, searching = list, marking as done = update). title: short English "
        "name; ui: one short sentence about this part of the page.",
        "4. rules: every restriction the requirement states (look for words like no, not, only, "
        "never, same, twice, at most, cannot, olmasın, verilmesin, sadece, en fazla, aynı). rule: "
        "the restriction in English; source: the words of the requirement, copied exactly; "
        "error: the English message shown when it is broken. Empty list if there is none.",
        "5. Do NOT add tables, operations or rules that the requirement does not mention. No "
        "users, login, permissions, pagination or search unless the requirement asks for them.",
        "",
        "Reply with JSON only, in this shape (replace every <...>):",
        '{"app_name": "<name>", "entities": [{"name": "<plural table>", "singular": "<singular>", '
        '"source": "<word from the requirement>", "fields": [{"name": "<column>", "type": "TEXT", '
        '"required": true, "max_length": 200}]}], "operations": [{"entity": "<plural table>", '
        '"action": "<list|create|view|update|delete>", "title": "<short name>", "ui": "<sentence>"}], '
        '"rules": [{"entity": "<plural table>", "action": "<create|update|delete>", "rule": "<restriction>", '
        '"source": "<words from the requirement>", "error": "<message>"}]}',
    ])


def from_requirement(source, requirement: str) -> Optional[bool]:
    """Modelin 'gereksinimdeki şu sözcükten' dediği gerçekten gereksinimde geçiyor mu?
    None: kaynak yazılmamış (karar verilemez). Ek almış Türkçe sözcükler için ilk 4 harf yeter."""
    text = str(source or "").strip().lower()
    if not text or "<" in text:
        return None
    req = str(requirement or "").lower()
    words = re.findall(r"[a-zçğıöşü0-9]+", text)
    req_words = re.findall(r"[a-zçğıöşü0-9]+", req)
    return bool(words) and all(any(r.startswith(w[:4]) or w.startswith(r[:4]) for r in req_words if len(r) >= 3)
                               for w in words if len(w) >= 3)


# Gereksinimde geçmesi gereken sözcükler: model istenmeyen işlemleri de ekliyor (tam deneme:
# 'not ekle, listele, sil' için ayrıntı ve güncelleme de eklendi, backend 16 dk sürdü)
ACTION_WORDS = {
    "create": ("add", "create", "new", "register", "write", "post", "ekle", "oluştur", "olustur",
               "kaydet", "yaz", "yeni", "ödünç", "odunc", "borrow", "kayıt", "kayit", "alabil",
               "alsın", "alsin", "rezerv", "reserv", "booking", "sipariş", "siparis", "order"),
    "view": ("view", "detail", "open", "show", "see", "read", "ayrıntı", "ayrinti", "detay",
             "görüntüle", "goruntule", "gör", "gor", "aç", "oku", "incele"),
    "update": ("update", "edit", "change", "modify", "return", "complete", "mark", "güncelle",
               "guncelle", "düzenle", "duzenle", "değiştir", "degistir", "iade", "tamamla",
               "işaretle", "isaretle", "takip"),
    "delete": ("delete", "remove", "cancel", "sil", "kaldır", "kaldir", "iptal"),
}


def _has_action(text: str, action: str) -> bool:
    words = re.findall(r"[a-zçğıöşü]+", str(text or "").lower())
    return any(w.startswith(k) for w in words for k in ACTION_WORDS.get(action, ()))


def _words(text: str) -> list:
    return [w for w in re.findall(r"[a-zçğıöşü0-9]+", str(text or "").lower()) if len(w) >= 3]


def _same(a: str, b: str) -> bool:
    return a.startswith(b[:4]) or b.startswith(a[:4])


def _noun_in_requirement(source, requirement: str) -> bool:
    """Kaynağın asıl ismi (işlem sözcüğü olmayan ilk kelime) gereksinimde geçiyor mu? Model kaynağı
    "kitap kaydı" yazınca bütün kelimeler aranırsa tablo düşüyordu."""
    verbs = [k for ks in ACTION_WORDS.values() for k in ks if k not in NOUN_ACTIONS]
    nouns = [w for w in _words(source) if not any(w.startswith(v) for v in verbs)]
    req = _words(requirement)
    return bool(nouns) and any(_same(nouns[0], r) for r in req)


def _key_words(source: str, others: list) -> list:
    """Varlığı tanıtan kelimeler: işlem kelimesi olmayan ve başka varlığın kaynağında geçmeyen.
    Model kaynağı "kitap ekle" ya da "kitap ödünç ver" gibi birkaç kelimeyle verebiliyor."""
    verbs = [k for ks in ACTION_WORDS.values() for k in ks if k not in NOUN_ACTIONS]
    nouns = [w for w in _words(source) if not any(w.startswith(v) for v in verbs)]
    other = [w for o in others for w in _words(o)]
    own = [w for w in nouns if not any(_same(w, x) for x in other)]
    return own or nouns or _words(source)


# Hem varlık adı hem işlem sözcüğü olabilenler ("ödünç" = ödünç kaydı ve ödünç verme)
NOUN_ACTIONS = ("ödünç", "odunc", "kayıt", "kayit", "sipariş", "siparis", "order", "booking", "rezerv",
                "reserv")


def _owner_tokens(clause: str, source: str, sources: list) -> str:
    """Cümle parçasında, en yakın önceki varlık kelimesi source olan kelimeler. "kitap ödünç ver,
    iade al" → kitap: "kitap"; ödünç: "ödünç ver iade al" (tam deneme 171039: "iade" kitaba da
    yazıldı ve plana istenmemiş "Kitap bilgi güncelle" girdi)."""
    keys = {s: _key_words(s, [o for o in sources if o != s]) for s in sources if s}
    owner, mine = None, []
    for word in re.findall(r"[a-zçğıöşü]+", clause.lower()):
        hit = [s for s, ks in keys.items() if any(_same(word, k) for k in ks)]
        if hit:
            owner = source if source in hit else hit[0]
        if owner == source:
            mine.append(word)
    return " ".join(mine)


def requested(requirement: str, action: str, source: str = "", sources: Optional[list] = None) -> bool:
    """İşlem gereksinimde isteniyor mu? Liste her zaman (kayıtlar görülsün). source (varlığın
    gereksinimdeki sözcüğü) verilirse önce o varlığın geçtiği cümle parçalarına bakılır: tam
    deneme 123805'te "kitap ekle, listele, sil; üye ekle, listele" için "sil" kitaba ait olduğu
    halde "üye sil" de plana girdi. Varlık hiçbir parçada geçmiyorsa bütün metne bakılır."""
    if action == "list":
        return True
    if source and "<" not in str(source):
        clauses = [c for c in re.split(r"[;.\n]+", str(requirement or "")) if c.strip()]
        keys = _key_words(source, [x for x in (sources or []) if x and x != source])
        mine = [c for c in clauses if any(_same(w, k) for w in _words(c) for k in keys)]
        if mine and len(mine) < len(clauses):
            others = [x for x in (sources or []) if x and x != source]
            if others:
                return any(_has_action(_owner_tokens(c, source, [source] + others), action) for c in mine)
            return any(_has_action(c, action) for c in mine)
    return _has_action(requirement, action)


def parse_analysis(raw, requirement: str = "") -> Optional[dict]:
    data = _json(raw)
    if not data:
        return None
    entities, singulars, sources = {}, {}, {}
    for ent in data.get("entities") or []:
        if not isinstance(ent, dict):
            continue
        name = ident(ent.get("name"))
        if not name or name in entities:
            continue
        fields = []
        for f in ent.get("fields") or []:
            f = {"name": f} if isinstance(f, str) else f
            if not isinstance(f, dict):
                continue
            fname = ident(f.get("name"))
            kind = str(f.get("type") or "TEXT").upper().split("(")[0].strip()
            if fname and fname not in ("id", "created_at") and fname not in {x["name"] for x in fields}:
                field = {"name": fname, "type": kind if kind in FIELD_TYPES else "TEXT"}
                if "required" in f:
                    field["required"] = f.get("required") not in (False, "false", "no", 0)
                try:
                    length = int(f.get("max_length"))
                    if field["type"] == "TEXT" and 1 <= length <= 10000:
                        field["max_length"] = length
                except (TypeError, ValueError):
                    pass
                fields.append(field)
        if requirement and from_requirement(ent.get("source"), requirement) is False and \
                not _noun_in_requirement(ent.get("source"), requirement):
            continue  # gereksinimde olmayan tablo (model örnek ya da başka uygulama uydurdu)
        entities[name] = fields
        sources[name] = str(ent.get("source") or "")
        sing = ident(ent.get("singular"))
        if sing and sing != name:
            singulars[name] = sing
    ops = []
    raw_ops = [op for op in data.get("operations") or [] if isinstance(op, dict)]
    # Güvenlik ağı: gereksinimde adı geçen bir varlığın ekleme/güncelleme/silme işlemlerinin
    # hepsi varlığa göre okuma yüzünden düşerse o varlık için genel okumaya dönülür (tam deneme
    # 180804: kaynak "kitap ekle" gibi yazıldı, kitap ve üye tabloları plandan tamamen düştü).
    strict = {e for e in entities if any(
        requested(requirement, str(op.get("action") or "").lower().strip(), sources.get(e, ""), list(sources.values()))
        for op in raw_ops if ident(op.get("entity")) == e and str(op.get("action") or "").lower().strip() != "list")} \
        if requirement else set(entities)
    for op in raw_ops:
        entity, action = ident(op.get("entity")), str(op.get("action") or "").lower().strip()
        if requirement and entity in strict and \
                not requested(requirement, action, sources.get(entity, ""), list(sources.values())):
            continue
        if requirement and entity not in strict and not requested(requirement, action):
            continue
        if entity in entities and action in ACTIONS and (entity, action) not in {(o["entity"], o["action"]) for o in ops}:
            title = " ".join(str(op.get("title") or "").split())[:80]
            ops.append({"entity": entity, "action": action,
                        "title": title or f"{entity} {ACTION_LABEL[action]}",
                        "ui": " ".join(str(op.get("ui") or "").split())[:200]})
    if not entities or not ops:
        return None
    for entity in entities:  # her varlığın bir liste işlemi olmalı (kayıtlar görülsün)
        if not any(o["entity"] == entity for o in ops):
            continue
        if (entity, "list") not in {(o["entity"], o["action"]) for o in ops}:
            ops.append({"entity": entity, "action": "list", "title": f"List {entity.replace('_', ' ')}",
                        "ui": ""})
    used = {o["entity"] for o in ops}
    for e in list(used):  # bağlanılan tablo da kalır (loans.member_id → members)
        for f in entities.get(e, []):
            m = re.fullmatch(r"(\w+)_id", f["name"])
            if m:
                used |= {x for x in entities if singulars.get(x) == m.group(1) or x in (m.group(1) + "s", m.group(1))}
    entities = {e: f for e, f in entities.items() if e in used}
    have = {(o["entity"], o["action"]) for o in ops}
    rules = []
    for r in data.get("rules") or []:
        if not isinstance(r, dict):
            continue
        entity, action = ident(r.get("entity")), str(r.get("action") or "").lower().strip()
        text = " ".join(str(r.get("rule") or "").split())[:200]
        if requirement and from_requirement(r.get("source"), requirement) is False:
            continue
        if (entity, action) in have and action != "list" and text:
            rules.append({"entity": entity, "action": action, "rule": text,
                          "error": " ".join(str(r.get("error") or "Not allowed").split())[:120]})
    app = " ".join(str(data.get("app_name") or "").split())[:40]
    return {"entities": entities, "operations": ops, "rules": rules[:5], "app_name": app,
            "singulars": singulars, "sources": {e: sources.get(e, "") for e in entities}}


def features_from(analysis: dict, max_features: int = MAX_FEATURES) -> list:
    """İşlemlerden parçalar: her işlem bir parça, endpoint'i kodla belirlenir. Sıra: varlıklar
    yazıldığı sırayla, her varlıkta önce liste (kayıtlar görülür, backend her parçada denenir),
    sonra ekleme, ayrıntı, güncelleme, silme. Çok parça olursa aynı varlığın ardışık parçaları
    birleşir."""
    rank = {a: i for i, a in enumerate(ACTIONS)}
    order = list(analysis["entities"])
    ops = sorted(analysis["operations"], key=lambda o: (order.index(o["entity"]), rank[o["action"]]))
    feats = []
    for op in ops:
        method, suffix = ACTION_ENDPOINT[op["action"]]
        ep = {"method": method, "path": f"/api/{op['entity']}{suffix}"}
        if method in ("POST", "PUT"):
            body = [f["name"] for f in analysis["entities"][op["entity"]]]
            if body:
                ep["body"] = body
        feats.append({"name": op["title"], "resource": op["entity"], "actions": [op["action"]],
                      "endpoints": [ep]})
    while len(feats) > max_features:
        # önce ayrıntı (GET /<id>) aynı tablonun liste parçasına katılır: ikisi aynı ekranda
        lists = {f["resource"]: j for j, f in enumerate(feats) if "list" in f["actions"]}
        views = [i for i, f in enumerate(feats) if f["actions"] == ["view"] and f["resource"] in lists]
        if views:
            i = views[-1]
            target = feats[lists[feats[i]["resource"]]]
            target["name"] = f"{target['name']} + {feats[i]['name']}"
            target["actions"] += feats[i]["actions"]
            target["endpoints"] += feats[i]["endpoints"]
            del feats[i]
            continue
        for i in range(len(feats) - 1, 0, -1):  # sondan başa: aynı varlığın son iki parçası birleşir
            if feats[i]["resource"] == feats[i - 1]["resource"]:
                prev = feats[i - 1]
                prev["name"] = f"{prev['name']} + {feats[i]['name']}"
                prev["actions"] += feats[i]["actions"]
                prev["endpoints"] += feats[i]["endpoints"]
                del feats[i]
                break
        else:
            del feats[max_features:]
    return feats


def _texts(value, limit: int = 4) -> list:
    """Metin listesi; model bazen sözlük yazıyor ({'endpoint': ..., 'status': 500}): değerleri
    düz metne çevrilir."""
    if isinstance(value, (str, dict)):
        value = [value]
    out = []
    for v in value or []:
        if isinstance(v, dict):
            v = " ".join(str(x) for x in v.values() if str(x).strip())
        text = " ".join(str(v).split())[:200]
        if text:
            out.append(text)
    return out[:limit]


def review_prompt(requirement: str, plan: dict) -> str:
    lines = [f"{p['no']}. {p['name']}: " + ", ".join(f"{e['method']} {e['path']}" for e in p["endpoints"])
             for p in plan["parts"]]
    return "\n".join([
        "You are the Master agent of a software team. Review the build plan below against the "
        "requirement before the team starts.",
        "",
        f"Project requirement:\n{requirement}",
        "",
        "Plan:", *lines,
        "",
        "Is any operation the requirement asks for missing from the plan? Write each missing one "
        f"as an action ({', '.join(ACTIONS)}) on an existing table "
        f"({', '.join(plan['resources'])}). Do not repeat planned ones; an empty list is fine.",
        'Reply with JSON only: {"missing": [{"entity": "notes", "action": "update", "title": "Not düzenle"}]}',
    ])


def plan_from_analysis(llm, requirement: str, say: Callable[[str], None]) -> Optional[dict]:
    """Katmanlı plan: (1) analiz: tablolar, alanlar, işlemler, iş kuralları (modelin tek kısa
    cevabı, kodla doğrulanır); (2) parçalar ve endpoint'leri kodla; (3) Master planı gereksinime
    göre gözden geçirir, eksik işlem varsa eklenir; (4) belge seti (ortak sözleşme + database,
    backend, frontend, testing belgeleri) analizden kodla yazılır. Analiz çıkmazsa None."""
    analysis = None
    for _ in range(TRIES):
        try:
            analysis = parse_analysis(_ask(llm, analysis_prompt(requirement)), requirement)
        except Exception:  # noqa: BLE001
            analysis = None
        if analysis:
            break
    if not analysis:
        return None
    # Başka tablonun bağlandığı tabloya kayıt eklenebilmeli: ödünç (loans.book_id) için kitap
    # eklenemiyorsa uygulama kullanılamaz. Gereksinim söylemese de 'ekle' işlemi eklenir.
    have = {(o["entity"], o["action"]) for o in analysis["operations"]}
    for entity, fields in analysis["entities"].items():
        if (entity, "create") not in have:
            continue
        for f in fields:
            m = re.fullmatch(r"(\w+)_id", f["name"])
            target = next((e for e in analysis["entities"]
                           if m and (analysis["singulars"].get(e) == m.group(1) or e in (m.group(1) + "s", m.group(1)))), None)
            for action in ("list", "create"):
                if target and (target, action) not in have:
                    have.add((target, action))
                    analysis["operations"].append({
                        "entity": target, "action": action, "ui": "",
                        "title": f"{'List' if action == 'list' else 'Add'} {target.replace('_', ' ')}"})
    say("Plan 1/4 analiz: " + "; ".join(
        f"{e} ({', '.join(f['name'] for f in fs) or '-'})" for e, fs in analysis["entities"].items())
        + " · işlemler: " + ", ".join(o["title"] for o in analysis["operations"]))

    def build(analysis):
        feats = features_from(analysis)
        plan = {"requirement": requirement, "resources": dict(analysis["entities"]), "parts": [],
                "layered": True}
        for no, feat in enumerate(feats, 1):
            plan["parts"].append({"no": no, "name": feat["name"], "goal": "", "resource": feat["resource"],
                                  "fields": list(analysis["entities"][feat["resource"]]),
                                  "endpoints": feat["endpoints"], "actions": feat["actions"],
                                  "rules": [], "errors": [], "ui": "", "acceptance": []})
        return plan

    plan = build(analysis)
    # 4. gözden geçirme (detaydan önce: eklenecek parça varsa o da detaylandırılsın)
    try:
        review = _json(_ask(llm, review_prompt(requirement, plan))) or {}
    except Exception:  # noqa: BLE001
        review = {}
    added = []
    have = {(o["entity"], o["action"]) for o in analysis["operations"]}
    for op in review.get("missing") or []:
        if not isinstance(op, dict):
            continue
        entity, action = ident(op.get("entity")), str(op.get("action") or "").lower().strip()
        if entity in analysis["entities"] and action in ACTIONS and (entity, action) not in have \
                and requested(requirement, action, (analysis.get("sources") or {}).get(entity, ""),
                              list((analysis.get("sources") or {}).values())):
            have.add((entity, action))
            title = " ".join(str(op.get("title") or "").split())[:80] or f"{entity} {ACTION_LABEL[action]}"
            analysis["operations"].append({"entity": entity, "action": action, "title": title})
            added.append(title)
    if added:
        plan = build(analysis)
    say(f"Plan 2/4 parçalar: {len(plan['parts'])} — " + ", ".join(p["name"] for p in plan["parts"]))
    say("Plan 3/4 gözden geçirme: " + (f"eksik bulundu, eklendi: {', '.join(added)}" if added
                                       else "eksik işlem yok"))
    # 4. belgeler: sözleşme + ajan belgeleri kodla yazılır (her seferinde tutarlı)
    feats = features_from(analysis)
    contract = spec_docs.build_contract(analysis, feats, requirement)
    docs = spec_docs.render_docs(contract)
    plan["spec"] = docs
    plan["contract"] = contract   # backend iskeleti (fonksiyon fonksiyon yazım) bundan üretilir
    plan["app_name"] = contract["app_name"]
    errors = {e["id"]: e for e in contract["errors"]}
    for part, row in zip(plan["parts"], contract["parts"]):
        eps = [e for e in contract["endpoints"] if e["id"] in row["endpoints"]]
        part["id"] = row["id"]
        part["ui"] = row["ui"]
        part["errors"] = [f"{errors[h]['id']}: {errors[h]['when']} -> {errors[h]['status']} "
                          f"\"{errors[h]['message']}\"" for ep in eps for h in ep["errors"]
                          if errors[h]["status"] != 500][:8]
        part["acceptance"] = [f"{ep['id']} {ep['method']} {ep['path']} -> {ep['ok']}" for ep in eps]
        part["rules"] = [f"{r['id']}: {r['rule']}" for r in contract["rules"]
                         if r["entity"] == part["resource"] and r["action"] in part["actions"]]
        for ep in part["endpoints"]:
            ent = analysis["entities"][part["resource"]]
            if ep["method"] in ("POST", "PUT"):
                ep["body"] = [f["name"] for f in ent]
    plan["resources"] = {e["name"]: [{"name": f["name"], "type": f["type"]} for f in e["fields"]]
                         for e in contract["entities"]}
    say(f"Plan 4/4 belgeler: {', '.join(docs)} ({len(contract['endpoints'])} endpoint, "
        f"{len(contract['errors'])} hata kodu, {len(contract['rules'])} iş kuralı)")
    return plan


def make_plan(llm, requirement: str, max_parts: int = MAX_PARTS,
              on_step: Optional[Callable[[str], None]] = None) -> dict:
    """Önce katmanlı plan (analiz → parçalar → gözden geçirme → detay); analiz çıkmazsa
    parça listesi + her parça için ayrı detaylandırma isteği."""
    say = on_step or (lambda _msg: None)
    layered = plan_from_analysis(llm, requirement, say)
    if layered:
        return layered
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
    if plan.get("spec"):
        lines += ["Ajanların uyduğu belgeler: " + ", ".join(f"[`{n}`](docs/{n})" for n in plan["spec"]), ""]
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
        if part.get("rules"):
            lines += ["", "Kurallar:"] + [f"- {r}" for r in part["rules"]]
        if part.get("errors"):
            lines += ["", "Hata durumları:"] + [f"- {e}" for e in part["errors"]]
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

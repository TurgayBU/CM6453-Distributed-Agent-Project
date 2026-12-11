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
import os
import re
import sqlite3
import sys
import time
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
        "field named <singular>_id with type INTEGER. A record that connects other records (a "
        "booking connects a customer and a room, a loan connects an item and a person) MUST have "
        "one <singular>_id field for each table it connects. Every table MUST also have at least "
        "one field that says which record it is (a name, a title ...), otherwise its records "
        "cannot be told apart. messages (optional): only if the requirement gives the exact text "
        "shown when this field is wrong, copy it exactly: required (empty), too_long (over "
        "max_length), invalid (wrong type). Leave messages out when the requirement gives no text.",
        "3. operations: what the users of THIS requirement must be able to do, each written as "
        f"ONE action on an entity: {', '.join(ACTIONS)}. A domain action becomes one of these "
        "(borrowing = create on the loans table, returning = update on it, cancelling an "
        "appointment = delete, searching = list, marking as done = update). title: short English "
        "name; ui: one short sentence about this part of the page; source: the words of the "
        "requirement that ask for THIS action on THIS table, copied exactly (not the words about "
        "another table). An action no words ask for is not written. For a list, only when the "
        "requirement fixes these API details, also write: query_param (the URL parameter used for "
        "searching, e.g. search in ?search=), sort_by (a field name for alphabetical order, or newest), "
        "count_key and items_key (when the list answer is an object such as {\"count\": 2, \"<items>\": "
        "[...]}), extra_lists (other list addresses of this table, e.g. [{\"path\": \"recent\", "
        "\"limit\": 3}] for /api/<table>/recent). Leave them out otherwise.",
        "4. rules: every restriction the requirement states (look for words like no, not, only, "
        "never, same, twice, at most, cannot, olmasın, verilmesin, sadece, en fazla, aynı). rule: "
        "the restriction in English; source: the words of the requirement, copied exactly; "
        "error: the message shown when it is broken; if the requirement gives this message, copy it "
        "exactly (same words, case and punctuation). Empty list if there is none.",
        "5. Do NOT add tables, operations or rules that the requirement does not mention. No "
        "users, login, permissions, pagination or search unless the requirement asks for them.",
        "",
        "Reply with JSON only, in this shape (replace every <...>):",
        '{"app_name": "<name>", "entities": [{"name": "<plural table>", "singular": "<singular>", '
        '"source": "<word from the requirement>", "fields": [{"name": "<column>", "type": "TEXT", '
        '"required": true, "max_length": 200, "messages": {"required": "<exact text or leave out>"}}]}], '
        '"operations": [{"entity": "<plural table>", '
        '"action": "<list|create|view|update|delete>", "title": "<short name>", "ui": "<sentence>", '
        '"source": "<words from the requirement>"}], '
        '"rules": [{"entity": "<plural table>", "action": "<create|update|delete>", "rule": "<restriction>", '
        '"source": "<words from the requirement>", "error": "<message>"}]}',
    ])


def from_requirement(source, requirement: str) -> Optional[bool]:
    """Modelin 'gereksinimdeki şu sözcükten' dediği gerçekten gereksinimde geçiyor mu?
    None: kaynak yazılmamış (karar verilemez). Ek almış Türkçe sözcükler için ilk 4 harf yeter."""
    text = tr_lower(source or "").strip()
    if not text or "<" in text:
        return None
    req = tr_lower(requirement or "")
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
    words = re.findall(r"[a-zçğıöşü]+", tr_lower(text or ""))
    return any(w.startswith(k) for w in words for k in ACTION_WORDS.get(action, ()))


def _words(text: str) -> list:
    return [w for w in re.findall(r"[a-zçğıöşü0-9]+", tr_lower(text or "")) if len(w) >= 3]


def _same(a: str, b: str) -> bool:
    return a.startswith(b[:4]) or b.startswith(a[:4])


# Hem varlık adı hem işlem sözcüğü olabilenler ("ödünç" = ödünç kaydı ve ödünç verme)
NOUN_ACTIONS = ("ödünç", "odunc", "kayıt", "kayit", "sipariş", "siparis", "order", "booking", "rezerv",
                "reserv")


def _noun_in_requirement(source, requirement: str) -> bool:
    """Kaynağın asıl ismi (işlem sözcüğü olmayan ilk kelime) gereksinimde geçiyor mu? Model kaynağı
    "kitap kaydı" yazınca bütün kelimeler aranırsa tablo düşüyordu."""
    verbs = [k for ks in ACTION_WORDS.values() for k in ks if k not in NOUN_ACTIONS]
    nouns = [w for w in _words(source) if not any(w.startswith(v) for v in verbs)]
    req = _words(requirement)
    return bool(nouns) and any(_same(nouns[0], r) for r in req)


def tr_lower(text) -> str:
    """Türkçe küçük harf: Python "İ".lower() → "i" + birleşen nokta (U+0307) verir; kelime ikiye
    bölünüyordu (tam deneme 20261202-113330: model kanıtı "İade al" yazdı, "iade" eşleşmedi ve
    "iade al" plandan düştü)."""
    return str(text or "").replace("İ", "i").lower().replace("\u0307", "")


# Bir kural bir kısıtlamadır; kanıtı (gereksinimden alıntı) bir kısıtlama ifadesi içermeli. Yapım
# 14: DGX'e ulaşılamadı, planı yerel 7B yaptı ve gereksinimde olmayan üç kural uydurdu ("unique
# email", "aynı anda bir derse"); kanıt olarak gereksinimdeki "a member" gibi sözcükleri yazdı.
RESTRICTION_WORDS = (
    "no", "not", "never", "only", "cannot", "can't", "must", "unique", "same", "twice", "once", "more than",
    "at most", "at least", "maximum", "minimum", "limit", "before", "after", "unless", "except", "until",
    "değil", "olamaz", "yapamaz", "edemez", "alamaz", "veremez", "sadece", "yalnızca", "yalnız", "aynı",
    "iki kez", "bir kez", "birden fazla", "en fazla", "en az", "önce", "sonra", "dışında", "hariç", "zorunlu",
    "gerek", "mutlaka", "benzersiz", "tekrar")


def restriction_quote(quote, requirement: str) -> bool:
    """Kuralın kanıtı gereksinimde geçiyor (quoted) ve bir kısıtlama ifadesi içeriyor mu?"""
    if not quoted(quote, requirement):
        return False
    text = tr_lower(str(quote))
    words = " " + " ".join(re.findall(r"[\w']+", text)) + " "
    # olumsuz fiil ekleri de kısıtlamadır: "silinemez", "alamaz", "verilmesin", "olmamalı"
    return any(f" {w} " in words for w in RESTRICTION_WORDS) or bool(
        re.search(r"\w(?:ma|me)(?:z|s[ıiuü]n|l[ıi])\b", text))


def quoted(quote, requirement: str) -> bool:
    """Alıntının kelimeleri gereksinimin AYNI cümle parçasında, bu sırayla geçiyor mu (aradaki
    kelimeler atlanabilir; Türkçe ekler için kelime başı 4 harf yeter)? Tam deneme 125321: model
    "kitap ekle, listele, sil" için "kitap sil" yazdı (doğru), bitişik arayan denetim reddetti.
    "üye sil" ise reddedilir: üye cümlesinde "sil" yok."""
    if not str(quote or "").strip() or "<" in str(quote):
        return False
    # Model kanıtı parçalayabilir: "kitap ... sil", "kitap ödünç ver ... üye ekle" (tam deneme
    # 140615: ikincisi iki cümleden birleştirildi, reddedilince "ödünç ver" plandan düştü).
    # Parçalardan biri gerçekten yazıyorsa yeter: istenen özelliğin kaybı, fazladan bir
    # özellikten çok daha kötü. Tamamen uydurulmuş kanıt ("üye sil") yine reddedilir.
    pieces = [x for x in re.split(r"\.\.\.|…|;", str(quote)) if x.strip()]
    if len(pieces) > 1:
        return any(quoted(x, requirement) for x in pieces)
    q = re.findall(r"[a-zçğıöşü0-9]+", tr_lower(quote or ""))
    if not q:
        return False

    def same(a, b):
        return _same(a, b) if len(a) >= 3 and len(b) >= 3 else a == b
    for clause in re.split(r"[;.\n]+", tr_lower(requirement or "")):
        words, i = re.findall(r"[a-zçğıöşü0-9]+", clause), 0
        for w in words:
            if i < len(q) and same(q[i], w):
                i += 1
        if i == len(q):
            return True
    return False


def requested(requirement: str, action: str, quote: str = "") -> bool:
    """İşlem gereksinimde isteniyor mu? Liste her zaman (kayıtlar görülsün).
    Kararı model verir: her işlem için gereksinimden kanıtını alıntılar ("iade al"). Kod yalnızca
    alıntının gereksinimde gerçekten yazdığını ve bu türden bir işlem sözcüğü içerdiğini denetler.
    (Önceki kelime kuralları, "bu işlem hangi tabloya ait" sorusunu kodla çözmeye çalışıyordu;
    tam deneme 171039'da iade kitaba yazıldı, 180804'te kitap ve üye tabloları düştü.)
    Model alıntı yazmadıysa yalnızca işlem sözcüğünün gereksinimde geçmesine bakılır."""
    if action == "list":
        return True
    if quote and "<" not in str(quote):
        return quoted(quote, requirement) and _has_action(quote, action)
    return _has_action(requirement, action)


def _all_objects(raw) -> list:
    """Cevaptaki bütün JSON nesneleri, iç içe olanlar dahil (bozuk bütünlükte de)."""
    text = str(raw or "")
    dec, found, seen = json.JSONDecoder(), [], set()
    for i, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            obj, _end = dec.raw_decode(text, i)
        except ValueError:
            continue
        queue, k = [obj], 0   # metindeki sırayı koru (tablo sırası parçaların sırasını belirler)
        while k < len(queue):
            x = queue[k]
            k += 1
            if isinstance(x, dict):
                key = json.dumps(x, sort_keys=True, ensure_ascii=False)
                if key not in seen:
                    seen.add(key)
                    found.append(x)
                queue.extend(x.values())
            elif isinstance(x, list):
                queue.extend(x)
    return found


def _salvage(raw, data: dict) -> dict:
    """Model tabloları ya da işlemleri yanlış yere koyduysa (tam deneme 20261202-115533: üye ve
    ödünç tabloları "operations" listelerinin içinde, geçersiz JSON) hepsi toplanır. Yalnızca
    düzgün okunan kısım kullanılınca uygulama tek tabloya inmişti."""
    objs = _all_objects(raw)
    ents = [{**o, "name": o.get("name") or o.get("entity")} for o in objs
            if isinstance(o.get("fields"), list) and (o.get("name") or o.get("entity"))]
    ops = [o for o in objs if o.get("entity") and o.get("action") and "rule" not in o]
    have_e = {ident(e.get("name")) for e in data.get("entities") or [] if isinstance(e, dict)}
    have_o = {(ident(o.get("entity")), str(o.get("action"))) for o in data.get("operations") or []
              if isinstance(o, dict)}
    if {ident(e["name"]) for e in ents} <= have_e and {(ident(o["entity"]), str(o["action"])) for o in ops} <= have_o:
        return data
    rules = [o for o in objs if o.get("entity") and o.get("action") and "rule" in o]
    return {**data, "entities": ents, "operations": ops, "rules": data.get("rules") or rules}


def undefined_entities(raw, requirement: str = "") -> list:
    """İstenen işlemlerde ya da kurallarda geçip "entities"te tanımlanmayan tablolar. Kütüphane
    (iş 60): model dört tablonun işlemlerini ve kurallarını yazdı, entities'e yalnızca books'u koydu;
    tanımsız tabloların işlemleri atıldı ve uygulama tek tablo çıktı."""
    data = _json(raw)
    if not isinstance(data, dict):
        return []
    defined = {ident(e.get("name")) for e in data.get("entities") or [] if isinstance(e, dict)}
    used = set()
    for op in data.get("operations") or []:
        if isinstance(op, dict) and (not requirement or requested(
                requirement, str(op.get("action") or "").lower().strip(), str(op.get("source") or ""))):
            used.add(ident(op.get("entity")))
    for rule in data.get("rules") or []:
        if isinstance(rule, dict) and (not requirement or restriction_quote(rule.get("source"), requirement)):
            used.add(ident(rule.get("entity")))
    text = tr_lower(requirement) if requirement else ""
    # gereksinimde adı geçmeyen tablo uydurmadır; parse_analysis zaten atar, yeniden istenmez
    return sorted(u for u in used - defined if u and (not text or u[:max(4, len(u) - 3)] in text))


FIELD_MESSAGES = ("required", "too_long", "invalid")


def _plain(text) -> str:
    """Karşılaştırma için: akıllı tırnaklar düz, boşluklar tek."""
    t = str(text or "").replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return " ".join(t.split())


def exact_message(message, requirement: str) -> str:
    """Model 'gereksinimdeki mesaj' dediği metni gerçekten gereksinimden birebir mi aldı? Öyleyse
    metni (gereksinimdeki yazımıyla) döndürür, değilse "". Örnek belge (SLMS): "Book name cannot
    be empty." gibi mesajlar kabul testlerinde birebir aranıyor; varsayılan "Title is required"
    testi geçmez. Kod içine yazılacağı için çift tırnak, ters bölü ve satır sonu kabul edilmez."""
    msg = _plain(message).strip().strip('"').strip()
    if not requirement or len(msg) < 3 or len(msg) > 200 or any(c in msg for c in '"\\'):
        return ""
    req = _plain(requirement)
    # model sondaki noktayı atmış ya da eklemiş olabilir; gereksinimdeki yazım esastır
    if not msg.endswith(".") and msg + "." in req:
        return msg + "."
    if msg in req:
        return msg
    return msg[:-1] if msg.endswith(".") and msg[:-1] in req else ""


def _said(token: str, requirement: str, *forms: str) -> bool:
    """Belirteç gereksinimde bu biçimlerden biriyle geçiyor mu (ör. '?search=', '"count"', '/recent')."""
    t, req = str(token or "").strip(), _plain(requirement).lower()
    return bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,30}", t)) and any(f.format(t.lower()) in req for f in forms)


def list_options(op: dict, fields: list, requirement: str) -> dict:
    """Liste ucunun gereksinimde açıkça yazan ayrıntıları; her biri gereksinimde geçmeli.
    Örnek belge (SLMS): GET /api/books?search=<text> alfabetik, {"count", "books"} döner;
    GET /api/books/recent son 3 kitabı döner. Önceden hepsi düz dizi ve en yeni önceydi."""
    out = {}
    param = op.get("query_param")
    if _said(param, requirement, "?{}=", "&{}=", "`{}`"):
        out["param"] = str(param).strip()
    sort = ident(op.get("sort_by"))
    names = {f["name"] for f in fields}
    low = _plain(requirement).lower()
    if sort in names and any(k in low for k in ("alphabetic", "alfabetik", "sorted by", "a-z", "a–z")):
        out["order"] = [sort, "asc"]
    count_key, items_key = op.get("count_key"), op.get("items_key")
    if _said(count_key, requirement, '"{}"') and _said(items_key, requirement, '"{}"') and count_key != items_key:
        out["wrap"] = [str(count_key).strip(), str(items_key).strip()]
    extra = []
    for x in op.get("extra_lists") or []:
        if not isinstance(x, dict):
            continue
        path = str(x.get("path") or "").strip().strip("/").split("/")[-1]
        try:
            limit = int(x.get("limit"))
        except (TypeError, ValueError):
            limit = 0
        if _said(path, requirement, "/{}") and path not in {e["path"] for e in extra} and not path.isdigit():
            extra.append({"path": path, "limit": limit if 1 <= limit <= 100 else None})
    if extra:
        out["extra"] = extra
    return out


REAL_RULE = re.compile(r"already exist|duplicate|unique|\bsame\b|twice|zaten|aynı|tekrar|at most \d+ (?!char)|"
                       r"en fazla \d+ (?!karakter)", re.I)
FIELD_CHECK = re.compile(r"leading|trailing|\btrim|spaces? (?:shall|should|are|is) (?:be )?removed|"
                         r"empty (?:\w+ ){0,3}(?:name|title|field|text|value)|"
                         r"(?:name|title|field|text|value)[^.;]{0,30}\b(?:empty|blank|required|missing)\b|"
                         r"only spaces|boş|(?:longer|more) than \d+ (?:characters|chars)|\d+ characters|"
                         r"characters or fewer|max(?:imum)? length|\d+ karakter", re.I)


def restates_field_check(rule: dict, entity_fields: list) -> bool:
    """Kural yalnızca alan denetimini mi tekrarlıyor (boş olamaz, en fazla 200 karakter, boşluklar
    kırpılır)? Bunları iskelet alanlardan zaten 400 ile yapar. 11 Ara (SLMS, DGX qwen3:30b-a3b): üç
    alan denetimi bir de 409'lu kural olarak yazıldı; testler boş ad için 409 bekledi, backend
    belgedeki gibi 400 döndü ve entegrasyon başarısız göründü. 'Zaten var' gibi gerçek kural kalır."""
    text = " ".join(str(rule.get(k) or "") for k in ("rule", "source"))
    if REAL_RULE.search(text):
        return False
    messages = {m for f in entity_fields for m in (f.get("messages") or {}).values()}
    return bool(FIELD_CHECK.search(text)) or (bool(rule.get("error")) and str(rule["error"]).strip() in messages)


def parse_analysis(raw, requirement: str = "") -> Optional[dict]:
    data = _json(raw)
    if not data:
        return None
    data = _salvage(raw, data)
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
                msgs = {k: exact_message(v, requirement) for k, v in (f.get("messages") or {}).items()
                        if k in FIELD_MESSAGES} if isinstance(f.get("messages"), dict) else {}
                msgs = {k: v for k, v in msgs.items() if v}
                if msgs:
                    field["messages"] = msgs
                fields.append(field)
        if requirement and from_requirement(ent.get("source"), requirement) is False and \
                not _noun_in_requirement(ent.get("source"), requirement):
            continue  # gereksinimde olmayan tablo (model örnek ya da başka uygulama uydurdu)
        if not fields:
            # Hiç alanı olmayan tablo: kayıtlar ayırt edilemez ve ekleme fonksiyonu yazılamaz (panel
            # denemesi 20261203: members ve books yalnızca id ile geldi, model 11 denemede ekleme
            # yazamadı, sayfada form çıkmadı). Yalnızca bağlantı alanı olan tabloya (ödünç) ad
            # eklenmez: bağlı kayıtların adıyla gösterilir.
            fields.append({"name": "name", "type": "TEXT", "required": True, "max_length": 200})
        entities[name] = fields
        sources[name] = str(ent.get("source") or "")
        sing = ident(ent.get("singular"))
        if sing and sing != name:
            singulars[name] = sing
    ops, list_opts = [], {}
    for op in data.get("operations") or []:
        if not isinstance(op, dict):
            continue
        entity, action = ident(op.get("entity")), str(op.get("action") or "").lower().strip()
        if requirement and not requested(requirement, action, str(op.get("source") or "")):
            continue
        if action == "list" and entity in entities and requirement:
            opts = list_options(op, entities[entity], requirement)
            if opts:
                list_opts[entity] = opts
        if entity in entities and action in ACTIONS and (entity, action) not in {(o["entity"], o["action"]) for o in ops}:
            title = " ".join(str(op.get("title") or "").split())[:80]
            ops.append({"entity": entity, "action": action,
                        "title": title or f"{entity} {ACTION_LABEL[action]}",
                        "ui": " ".join(str(op.get("ui") or "").split())[:200]})
    # İşlemi yazılmamış tablo: işlemler modelin bu tablo için gösterdiği kanıttan çıkarılır
    # (tam deneme 20261202-134114: randevu tablosu bozuk JSON'da işlemsiz geldi, kanıtı
    # "randevu oluştur, listele, iptal et"; işlemsiz tablo atıldığı için plan yalnızca müşteri oldu).
    if requirement:
        for entity in entities:
            if any(o["entity"] == entity for o in ops) or not sources.get(entity):
                continue
            for action in ("list", "create", "update", "delete"):
                if requested(requirement, action, sources[entity]) and \
                        (action != "list" or _has_action(sources[entity], "list")):
                    ops.append({"entity": entity, "action": action,
                                "title": f"{action.title()} {entity.replace('_', ' ')}", "ui": ""})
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
    # Her tablonun bir ekleme işlemi olmalı: kayıt oluşturulamayan tablo uygulamayı kullanılamaz
    # yapar (liste kuralının aynısı). Serbest yazılmış gereksinimlerde ("üyeler kitap arayıp ödünç
    # alabilsin") model "kitap ekle" diyen bir kanıt bulamıyor ve kitap/üye ekleme düşüyordu.
    for entity in entities:
        have_e = {(o["entity"], o["action"]) for o in ops}
        if (entity, "create") not in have_e:
            ops.append({"entity": entity, "action": "create",
                        "title": f"Add {entity.replace('_', ' ')}", "ui": ""})
        if (entity, "list") not in have_e:   # eklenen kayıt görülebilsin
            ops.append({"entity": entity, "action": "list",
                        "title": f"List {entity.replace('_', ' ')}", "ui": ""})
    have = {(o["entity"], o["action"]) for o in ops}
    rules = []
    for r in data.get("rules") or []:
        if not isinstance(r, dict):
            continue
        entity, action = ident(r.get("entity")), str(r.get("action") or "").lower().strip()
        text = " ".join(str(r.get("rule") or "").split())[:200]
        if requirement and not restriction_quote(r.get("source"), requirement):
            continue   # kanıtı olmayan kural: gereksinimde böyle bir kısıtlama yazmıyor
        if entity in entities and restates_field_check(r, entities[entity]):
            continue   # alan denetimi (boş, uzunluk, kırpma): iskelet 400 ile yapar
        if (entity, action) in have and action != "list" and text:
            rules.append({"entity": entity, "action": action, "rule": text,
                          "error": exact_message(r.get("error"), requirement)
                          or " ".join(str(r.get("error") or "Not allowed").split())[:120]})
    app = " ".join(str(data.get("app_name") or "").split())[:40]
    return {"entities": entities, "operations": ops, "rules": rules[:5], "app_name": app,
            "singulars": singulars, "sources": {e: sources.get(e, "") for e in entities},
            "list_options": {e: o for e, o in list_opts.items() if (e, "list") in {(x["entity"], x["action"]) for x in ops}}}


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
        "source: the words of the requirement that ask for it, copied exactly.",
        'Reply with JSON only: {"missing": [{"entity": "<table>", "action": "<action>", "title": "<short name>", '
        '"source": "<words from the requirement>"}]}',
    ])


def _ready_analysis(say: Callable[[str], None]) -> Optional[str]:
    """CM_ANALYSIS_FILE ile verilen hazır analiz cevabı: planı başka bir bilgisayarda çalışan daha
    büyük bir modele yaptırmak için (RAIF DGX Spark: GPU job içinde Ollama). Dosya okunamazsa
    Master kendi modeliyle devam eder."""
    path = os.environ.get("CM_ANALYSIS_FILE", "").strip()
    if not path:
        return None
    try:
        raw = Path(path).read_text(encoding="utf-8-sig").strip()
    except OSError as exc:
        say(f"hazır analiz okunamadı ({exc}); Master kendi modeliyle planlıyor")
        return None
    if not raw:
        return None
    say(f"hazır analiz kullanılıyor: {Path(path).name}")
    return raw


def _raif_analysis(requirement: str, say: Callable[[str], None], info: Optional[dict] = None) -> Optional[str]:
    """shared/raif_local.json varsa analiz RAIF DGX'teki büyük modele GPU işi olarak yaptırılır
    (raif_client); yoksa ya da iş başarısız olursa None: Master kendi modeliyle planlar."""
    try:
        import raif_client
    except ImportError:
        return None
    if not raif_client.settings():
        return None
    if info is not None:
        info["tried"] = True
    return raif_client.analysis_via_raif(requirement, say, info=info)


def plan_from_analysis(llm, requirement: str, say: Callable[[str], None],
                       planner: Optional[dict] = None) -> Optional[dict]:
    """Katmanlı plan: (1) analiz: tablolar, alanlar, işlemler, iş kuralları (modelin tek kısa
    cevabı, kodla doğrulanır); (2) parçalar ve endpoint'leri kodla; (3) Master planı gereksinime
    göre gözden geçirir, eksik işlem varsa eklenir; (4) belge seti (ortak sözleşme + database,
    backend, frontend, testing belgeleri) analizden kodla yazılır. Analiz çıkmazsa None."""
    analysis, raws = None, []
    planner = {} if planner is None else planner
    ready = _ready_analysis(say)   # analiz başka yerde hazırlandı (dosya)
    if ready:
        planner.update(where="file", name=Path(os.environ.get("CM_ANALYSIS_FILE", "")).name)
    else:
        raif = {}
        ready = _raif_analysis(requirement, say, raif)   # RAIF DGX (shared/raif_local.json)
        if ready:
            planner.update(where="raif", **{k: v for k, v in raif.items() if k != "tried"})
        elif raif.get("tried"):
            planner["raif_error"] = raif.get("error") or "DGX'ten analiz alınamadı"
    feedback, partial = "", None
    for _ in range(TRIES):
        try:
            raw = ready or _ask(llm, analysis_prompt(requirement) + feedback)
            ready = None   # yalnızca ilk denemede; geçmezse model yeniden dener
            raws.append(str(raw)[:6000])
            analysis = parse_analysis(raw, requirement)
            missing = undefined_entities(raw, requirement)
            if analysis and missing:
                # tanımsız tablo: işlemleri ve kuralları sessizce atılmaz, cevap yeniden istenir
                say(f"Plan analizi eksik: {', '.join(missing)} işlemlerde/kurallarda var ama tablo olarak "
                    "tanımlanmamış; yeniden isteniyor")
                feedback = ("\n\nYour previous answer:\n" + str(raw)[:6000] + "\n\nIt is incomplete: "
                            + ", ".join(missing) + " are used in \"operations\" or \"rules\" but are not defined "
                            "in \"entities\". Reply again with the complete JSON: every table in \"entities\" "
                            "with all of its fields from the requirement.")
                partial, analysis = analysis, None
        except Exception:  # noqa: BLE001
            analysis = None
        if analysis:
            break
    if not analysis:
        analysis = partial   # yine eksikse elde olanla sürer (hiç plan yoksa da None)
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
                "layered": True, "analysis_raw": raws}   # modelin ham cevabı: plan neden böyle, sonra bakılabilsin
        for no, feat in enumerate(feats, 1):
            plan["parts"].append({"no": no, "name": feat["name"], "goal": "", "resource": feat["resource"],
                                  "fields": list(analysis["entities"][feat["resource"]]),
                                  "endpoints": feat["endpoints"], "actions": feat["actions"],
                                  "rules": [], "errors": [], "ui": "", "acceptance": []})
        return plan

    plan = build(analysis)
    # 4. gözden geçirme (detaydan önce: eklenecek parça varsa o da detaylandırılsın).
    # Analiz DGX'ten geldiyse atlanır: bu adım Master'ın yerel modelini (qwen3.5:9b, ~10 GB) yüklüyordu;
    # ekip üyesinin 7B modeli de bellekteyken 16 GB'lık Mac takasa girip dondu (5 Ara, kütüphane yapımı).
    skip_review = planner.get("where") == "raif"
    try:
        review = {} if skip_review else (_json(_ask(llm, review_prompt(requirement, plan))) or {})
    except Exception:  # noqa: BLE001
        review = {}
    added = []
    have = {(o["entity"], o["action"]) for o in analysis["operations"]}
    for op in review.get("missing") or []:
        if not isinstance(op, dict):
            continue
        entity, action = ident(op.get("entity")), str(op.get("action") or "").lower().strip()
        if entity in analysis["entities"] and action in ACTIONS and (entity, action) not in have \
                and requested(requirement, action, str(op.get("source") or "")):
            have.add((entity, action))
            title = " ".join(str(op.get("title") or "").split())[:80] or f"{entity} {ACTION_LABEL[action]}"
            analysis["operations"].append({"entity": entity, "action": action, "title": title})
            added.append(title)
    if added:
        plan = build(analysis)
    say(f"Plan 2/4 parçalar: {len(plan['parts'])} — " + ", ".join(p["name"] for p in plan["parts"]))
    say("Plan 3/4 gözden geçirme: " + ("DGX analizi kullanıldı, yerel model yüklenmedi" if skip_review else
                                       f"eksik bulundu, eklendi: {', '.join(added)}" if added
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
    planner, began = {}, time.monotonic()

    def with_planner(plan: dict) -> dict:
        """Panelin Plan kartı: planı kim yaptı (RAIF DGX / yerel model / dosya), ne kadar sürdü."""
        info = dict(planner)
        info.setdefault("where", "local")
        if info["where"] == "local":
            info["model"] = getattr(llm, "model", None) or type(llm).__name__
        info["total_seconds"] = round(time.monotonic() - began, 1)
        plan["planner"] = info
        return plan

    layered = plan_from_analysis(llm, requirement, say, planner)
    if layered:
        return with_planner(layered)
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
        return with_planner(fallback_plan(requirement))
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
        return with_planner(fallback_plan(requirement))
    before = [len(p["endpoints"]) for p in plan["parts"]]
    rebalance(plan)
    after = [len(p["endpoints"]) for p in plan["parts"]]
    if after != before:
        say("Plan: endpoint'ler parçaların adına göre dağıtıldı (" +
            ", ".join(f"{p['no']}. parça: {n}" for p, n in zip(plan["parts"], after)) + ")")
    return with_planner(plan)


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

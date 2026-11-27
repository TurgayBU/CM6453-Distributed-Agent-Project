"""
Parça parça yapım (Sprint 5): Master'ın hazırladığı plan ve ajanların ortak yardımcıları.

Tek seferde yapımda her ajan kendi dosyasını bir LLM cevabıyla baştan sona yazar. Parça
parça yapımda Master gereksinimi küçük özelliklere (parçalara) böler ve her parçayı ayrı
ayrı detaylandırır (plan.md). Database tabloları bir kez kurar; backend, testing ve frontend
dosyalarını parça parça büyütür: her parçada model yalnızca o parçayı ekler, eklenen kod
hemen denenir, geçmezse yalnızca o parça düzeltilir. Çalışan önceki parçalar bozulmaz.

Plan biçimi (TASK_ASSIGN.context["plan"]):

    {"requirement": "...",
     "parts": [{"no": 1, "name": "Not ekleme", "goal": "...", "resource": "notes",
                "fields": [{"name": "title", "type": "TEXT"}],
                "endpoints": [{"method": "POST", "path": "/api/notes", "body": ["title"]}],
                "ui": "...", "acceptance": ["..."]}],
     "resources": {"notes": [{"name": "title", "type": "TEXT"}]}}

context["build_mode"] == "parca" ve plan parçaları varsa roller parça parça çalışır.
Düzeltme turlarında (kod incelemesi, S4-07) dosya zaten var: roller tek seferde düzeltir.
"""
import re
from typing import Optional

BUILD_MODES = ("tek", "parca")
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
FIELD_TYPES = ("TEXT", "INTEGER", "REAL", "BOOLEAN", "DATE", "DATETIME")
IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,40}$")


def ident(name) -> str:
    """Tablo/alan adı: küçük harf, rakam, alt çizgi (Türkçe karakterler sadeleşir)."""
    text = str(name or "").strip().lower()
    text = text.translate(str.maketrans("çğıöşüâî -", "cgiosuai__"))
    text = re.sub(r"[^a-z0-9_]", "", text)
    text = re.sub(r"_+", "_", text).strip("_")
    if text and text[0].isdigit():
        text = "t_" + text
    return text[:40]


def normalize_path(path) -> str:
    """'/api/notes/{id}', 'api/notes/:noteId', '/api/notes/<note_id>' → '/api/notes/<id>'."""
    text = str(path or "").strip().split("?")[0]
    if not text:
        return ""
    if not text.startswith("/"):
        text = "/" + text
    pieces = []
    for piece in text.split("/")[1:]:
        if not piece:
            continue
        if re.fullmatch(r"\{[^}]*\}|:\w+|<[^>]*>|\d+", piece):
            pieces.append("<id>")
        else:
            pieces.append(ident(piece) or piece.lower())
    if not pieces or pieces[0] != "api":
        pieces.insert(0, "api")
    return "/" + "/".join(pieces)


def endpoint_key(ep: dict) -> tuple:
    return (str(ep.get("method", "")).upper(), normalize_path(ep.get("path", "")))


def incremental(context: Optional[dict]) -> bool:
    """Parça parça mı çalışılmalı? Düzeltme turlarında (inceleme yorumu, S4-07 önceki
    dosyalar) hayır: dosya zaten var, tek seferde düzeltilir."""
    context = context or {}
    if context.get("build_mode") != "parca" or not any(part_endpoints(p) for p in parts(context)):
        return False  # plan yok ya da yalnızca tek parçalık yedek plan: tek seferde yapım
    return not (context.get("revision_files") or context.get("review"))


def parts(context: Optional[dict]) -> list:
    plan = (context or {}).get("plan")
    found = plan.get("parts") if isinstance(plan, dict) else None
    return [p for p in found if isinstance(p, dict)] if isinstance(found, list) else []


def resources(context: Optional[dict]) -> dict:
    plan = (context or {}).get("plan")
    found = plan.get("resources") if isinstance(plan, dict) else None
    return found if isinstance(found, dict) else {}


def part_endpoints(part: dict) -> list:
    return [ep for ep in part.get("endpoints") or [] if isinstance(ep, dict)]


def endpoint_line(ep: dict) -> str:
    body = [str(b) for b in ep.get("body") or []]
    return f"{endpoint_key(ep)[0]} {endpoint_key(ep)[1]}" + (f" (JSON body: {', '.join(body)})" if body else "")


def part_text(part: dict) -> str:
    """Bir parçanın modele verilecek açıklaması (İngilizce talimatın içinde)."""
    lines = [f"Feature {part.get('no')}: {part.get('name')} - {part.get('goal') or ''}".rstrip(" -")]
    eps = part_endpoints(part)
    if eps:
        lines.append("Endpoints of this feature:")
        lines += [f"- {endpoint_line(ep)}" for ep in eps]
    rules = [str(r) for r in part.get("rules") or []] + [str(e) for e in part.get("errors") or []]
    if rules:
        lines.append("Rules and error cases:")
        lines += [f"- {r}" for r in rules]
    if part.get("ui"):
        lines.append(f"Screen part: {part['ui']}")
    acceptance = [str(a) for a in part.get("acceptance") or []]
    if acceptance:
        lines.append("Done when:")
        lines += [f"- {a}" for a in acceptance]
    return "\n".join(lines)


def tables_text(context: Optional[dict]) -> str:
    """'notes(title TEXT, content TEXT)' satırları: planın tabloları ve alanları."""
    out = []
    for name, fields in resources(context).items():
        cols = ", ".join(f"{f.get('name')} {f.get('type', 'TEXT')}" for f in fields or []
                         if isinstance(f, dict))
        out.append(f"- {name}({cols})")
    return "\n".join(out)


def plan_text(context: Optional[dict]) -> str:
    """Bütün planın kısa özeti (her parça için ad + endpoint'ler)."""
    lines = []
    for part in parts(context):
        eps = ", ".join(f"{m} {p}" for m, p in map(endpoint_key, part_endpoints(part)))
        lines.append(f"{part.get('no')}. {part.get('name')}" + (f": {eps}" if eps else ""))
    return "\n".join(lines)


def planned_endpoints(context: Optional[dict], upto: Optional[int] = None) -> list:
    """Planın (upto. parçaya kadarki) endpoint'leri, tekrarsız: [(METHOD, /api/x/<id>), ...]."""
    seen = []
    for part in parts(context):
        if upto is not None and int(part.get("no") or 0) > upto:
            break
        for ep in part_endpoints(part):
            key = endpoint_key(ep)
            if key[1] and key not in seen:
                seen.append(key)
    return seen


def missing_endpoints(code_endpoints: list, wanted: list) -> list:
    """Kodun ENDPOINTS listesinde olmayan plan endpoint'leri ('POST /api/notes')."""
    have = {endpoint_key(ep) for ep in code_endpoints or [] if isinstance(ep, dict)}
    return [f"{m} {p}" for m, p in wanted if (m, p) not in have]


SPEC_FILES = {"contract": "00-contract.md", "database": "01-database.md", "backend": "02-backend.md",
              "frontend": "03-frontend.md", "testing": "04-testing.md"}


def spec_text(context: Optional[dict], category: str) -> str:
    """Master'ın belge setinden bu ajana düşen kısım: ortak sözleşme + kendi belgesi."""
    plan = (context or {}).get("plan")
    docs = plan.get("spec") if isinstance(plan, dict) else None
    if not isinstance(docs, dict) or category not in SPEC_FILES:
        return ""
    return "\n\n".join(d for d in (docs.get(SPEC_FILES["contract"]), docs.get(SPEC_FILES[category]))
                       if isinstance(d, str) and d.strip())


def spec_block(context: Optional[dict], category: str) -> list:
    """Prompt'a eklenecek satırlar (belge yoksa boş liste)."""
    text = spec_text(context, category)
    if not text:
        return []
    return ["The Master agent wrote the project specification below. Follow it EXACTLY (names, "
            "addresses, status codes, error texts, element ids); the other agents build against "
            "the same contract. Where it differs from the general rules further down, the "
            "specification wins.", "", "<specification>", text, "</specification>", ""]

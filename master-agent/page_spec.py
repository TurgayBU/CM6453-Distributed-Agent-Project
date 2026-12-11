"""
Belgede yazılı sayfalar, sayfa metinleri ve kabul testleri — modeli değil KOD okur.

Hocanın örnek belgesi (SLMS) arayüzü ayrıntılı tarif ediyor: iki sayfa ve menü ("Page 1: Add Book",
"Page 2: Search Books"), sayfa başlıkları, etiketler, düğme adları, "Book saved.", "3 books found",
"No books found." gibi metinler ve bir kabul testleri tablosu (AC-1 … AC-12). Bunlar belgede tırnak
içinde birebir yazılı; küçük modele sormak yerine burada okunur. Belge sayfa tarif etmiyorsa
hiçbir şey dönmez ve sayfa eskisi gibi (tek sayfa, sekmeli) kurulur.

    pages_from(requirement)            # [{title, heading, kind, labels, button, ...}] (en az 2 sayfa)
    texts_from(requirement)            # {"server_error": ...}
    acceptance_from(requirement)       # [{"id": "AC-1", "steps": ..., "expected": ...}]
    resolve_pages(raw, contract)       # sözleşmedeki uçlara bağlanmış sayfalar
"""
import re

PAGE_HEAD = re.compile(r"^(#{2,5})\s*[\d.\\ ]*(?:Page|Sayfa)\s*\d*\s*[:\-–]\s*(.+?)\s*$", re.M | re.I)
ANY_HEAD = re.compile(r"^#{1,5}\s", re.M)
QUOTED = re.compile(r'"([^"\n]{1,120})"')
SEARCH_WORDS = re.compile(r"\b(search|find|arama|ara|bul)\b", re.I)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\\", "").replace("&nbsp;", " ")).strip()


def _sections(requirement: str) -> list:
    """[(başlık, bölüm metni)] — her 'Page N: …' başlığından bir sonraki başlığa kadar."""
    out = []
    for m in PAGE_HEAD.finditer(requirement or ""):
        nxt = ANY_HEAD.search(requirement, m.end())
        out.append((_clean(m.group(2)), requirement[m.end(): nxt.start() if nxt else len(requirement)]))
    return out


def _rows(text: str, keep_spaces: bool = False) -> list:
    """Tablo satırlarının hücreleri (başlık ve ayırıcı satırlar hariç). keep_spaces: tırnak içindeki
    boşluklar korunur (AC-5: "  Dune  " kırpılınca "Dune" olarak kaydedilmeli)."""
    rows = []
    for line in text.splitlines():
        if line.strip().startswith("|") and not re.match(r"^\|\s*:?-{2,}", line.strip()):
            cells = line.strip().strip("|").split("|")
            rows.append([c.replace("\\", "").replace("&nbsp;", " ").strip() if keep_spaces else _clean(c)
                         for c in cells])
    return rows


def _first(pattern: str, text: str):
    m = re.search(pattern, text, re.I)
    return _clean(m.group(1)) if m else None


def pages_from(requirement: str) -> list:
    pages = []
    for title, body in _sections(requirement):
        heading = _first(r'(?:page\s+)?(?:heading|title|başlı[gğ]ı?)\s*:\s*"([^"]+)"', body) or title
        labels = [_clean(x) for x in re.findall(r'(?:input|field|box|alan[ıi]?)\s+labell?ed\s+"([^"]+)"', body, re.I)]
        button = _first(r'\bA\s+"([^"]+)"\s+button', body) or _first(r'"([^"]+)"\s+(?:button|düğme)', body)
        kind = "search" if SEARCH_WORDS.search(title) else "form"
        page = {"title": title, "heading": heading, "kind": kind, "labels": labels, "button": button}
        recent = _first(r"\b(\d+)\s+most\s+recent", body)
        if recent:
            page["recent"] = int(recent)
        for row in _rows(body):
            text = " ".join(row)
            low = text.lower()
            if re.search(r"\bempty\b[^|]{0,40}\bno\b[^|]{0,40}\b(listed|shown)", low):
                page["empty_none"] = True
            quotes = [q for q in QUOTED.findall(text) if q not in labels and q != button]
            if not quotes:
                continue
            if "success" in low or "başarı" in low:
                page.setdefault("saved", quotes[0])
            ex = re.search(r'(?:for example|e\.g\.|örne[gğ]in)\s*,?\s*"(\d+)\s+([^"]+)"', text, re.I)
            if ex:
                page["found"] = "{n} " + ex.group(2).strip()
            if re.search(r"\b(?:no|nothing|none)\b[^|]{0,40}\bmatch|\bno results?\b|\bnot found\b", low) \
                    or "eşleşme" in low or "bulunamaz" in low:
                page["none"] = quotes[-1]
        pages.append(page)
    return pages if len(pages) >= 2 else []


def texts_from(requirement: str) -> dict:
    out = {}
    server = _first(r'server[^"\n|]{0,80}?"([^"]+)"', requirement or "")
    if server:
        out["server_error"] = server
    return out


def acceptance_from(requirement: str) -> list:
    out = []
    for row in _rows(requirement or "", keep_spaces=True):
        if len(row) >= 3 and re.fullmatch(r"(?:AC|KT|TC)-?\s*\d+", row[0], re.I):
            out.append({"id": row[0].replace(" ", ""), "steps": row[1], "expected": row[2]})
    return out


def _entity_for(contract: dict, page: dict, action: str):
    eps = [e for e in contract["endpoints"] if e["action"] == action and not e.get("reuse")]
    if not eps:
        return None
    words = (page["title"] + " " + page["heading"]).lower()
    for ep in eps:
        ent = next(e for e in contract["entities"] if e["name"] == ep["entity"])
        if ent["singular"].lower() in words or ent["name"].lower() in words:
            return ep
    return eps[0]


def resolve_pages(raw: list, contract: dict) -> list:
    """Belgedeki sayfaları sözleşmenin uçlarına bağlar; bağlanamayan sayfa düşer, ikiden az
    sayfa kalırsa sayfa düzeni kurulmaz (eski tek sayfa)."""
    out, seen = [], set()
    for page in raw:
        pid = re.sub(r"[^a-z0-9]+", "-", page["title"].lower()).strip("-") or f"page-{len(out) + 1}"
        if pid in seen:
            continue
        if page["kind"] == "search":
            ep = _entity_for(contract, page, "list")
            if ep is None:
                continue
            block = {"kind": "search", "endpoint": ep["id"], "label": (page["labels"] or ["Search"])[0],
                     "button": page.get("button") or "Search", "found": page.get("found"),
                     "none": page.get("none"), "empty_none": bool(page.get("empty_none"))}
            blocks = [block]
        else:
            ep = _entity_for(contract, page, "create")
            if ep is None:
                continue
            ent = next(e for e in contract["entities"] if e["name"] == ep["entity"])
            labels = dict(zip([f["name"] for f in ent["fields"]], page["labels"]))
            blocks = [{"kind": "form", "endpoint": ep["id"], "labels": labels,
                       "button": page.get("button") or "Save", "saved": page.get("saved")}]
            if page.get("recent"):
                lists = [e for e in contract["endpoints"] if e["entity"] == ent["name"] and e["action"] == "list"]
                main = next((e for e in lists if not e.get("reuse")), None)
                extra = next((e for e in lists if e.get("reuse")), None)
                # belgede sayfa "son 10", API "son 3" diyebiliyor: sayfa kendi sayısını ana listeden alır
                use = main or extra
                if use is not None:
                    blocks.append({"kind": "recent", "endpoint": use["id"], "limit": page["recent"]})
        seen.add(pid)
        out.append({"id": pid, "title": page["title"], "heading": page["heading"], "blocks": blocks})
    return out if len(out) >= 2 else []

import json

from prompts import build_prompt

CATEGORIES = ("frontend", "backend", "database", "testing")


def _temizle(raw):
    """Modelin eklediği ```json işaretlerini ayıklar."""
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.startswith("json"):
            raw = raw[4:]
    return raw.strip()


def _dogrula(tasks):
    """Her görevde gerekli alanlar var mı, 4 kategori de tam mı?"""
    if not isinstance(tasks, list):
        return False
    bulunan = set()
    for t in tasks:
        if not isinstance(t, dict):
            return False
        if t.get("category") not in CATEGORIES:
            return False
        if not t.get("title"):
            return False
        bulunan.add(t["category"])
    return bulunan == set(CATEGORIES)


def break_down(llm, requirement, max_retries=3):
    prompt = build_prompt(requirement)
    for _ in range(max_retries):
        raw = llm.generate(prompt)
        try:
            tasks = json.loads(_temizle(raw))["tasks"]
        except (json.JSONDecodeError, KeyError, TypeError):
            continue  # bozuk JSON, tekrar dene
        if _dogrula(tasks):
            return tasks
    raise ValueError("LLM geçerli bir alt görev listesi üretemedi")
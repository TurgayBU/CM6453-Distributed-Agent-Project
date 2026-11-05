import json
import math

from prompts import build_prompt
from task_dependencies import DependencyError, add_dependencies

CATEGORIES = ("frontend", "backend", "database", "testing")
CAPABILITIES = ("coding", "reasoning", "context")
WEIGHT_TOLERANCE = 0.02


def _temizle(raw):
    """Modelin eklediği ```json işaretlerini ayıklar."""
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.startswith("json"):
            raw = raw[4:]
    return raw.strip()


def _dogrula(tasks):
    """Her görevde gerekli alanlar var mı, 4 kategori tam mı ve yetenek ağırlıkları geçerli mi?"""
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

        # Yetenek ağırlıkları kontrolü
        weights = t.get("weights")
        if weights is None and "capabilities" in t:
            weights = t.get("capabilities")
        if weights is None and "capability_weights" in t:
            weights = t.get("capability_weights")

        if not isinstance(weights, dict) or not weights:
            return False

        # Bilinmeyen yetenek adı ve sayı kontrolü
        for cap, val in weights.items():
            if not isinstance(cap, str) or cap not in CAPABILITIES:
                return False
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                return False
            if math.isnan(val) or math.isinf(val):
                return False
            if val < 0.0 or val > 1.0:
                return False

        # Toplam 1 kontrolü (küçük tolerans ile)
        total = sum(weights.values())
        if abs(total - 1.0) > WEIGHT_TOLERANCE:
            return False

        # S3-07: LLM depends_on verdiyse en azından liste olmalı
        # (içeriğini task_dependencies.add_dependencies() kontrol eder)
        if "depends_on" in t and not isinstance(t["depends_on"], list):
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
            try:
                return add_dependencies(tasks)  # S3-07
            except DependencyError:
                continue  # LLM'in bağımlılıkları tutarsız (ör. döngü), tekrar dene
    raise ValueError("LLM geçerli bir alt görev listesi üretemedi")
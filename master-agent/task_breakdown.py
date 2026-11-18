import json
import math

from prompts import build_prompt
from task_dependencies import DependencyError, add_dependencies

# LLM'in üretmesi gereken 4 görev. Integration görevi (S4-02) her gereksinimde aynı
# olduğu için LLM'e bırakılmaz; break_down() sona kendisi ekler.
CATEGORIES = ("frontend", "backend", "database", "testing")
INTEGRATION = "integration"
ALL_CATEGORIES = CATEGORIES + (INTEGRATION,)
INTEGRATION_TASK = {
    "category": INTEGRATION,
    "title": "Entegrasyon kontrolü",
    "description": "Frontend, backend, şema ve testlerin birbirine uyduğunu kontrol et; "
                   "integration/report.md raporunu üret",
    "priority": 5,
    "weights": {"coding": 0.2, "reasoning": 0.6, "context": 0.2},
}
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
    """Her görevde gerekli alanlar var mı, 4 kategori tam mı ve yetenek ağırlıkları geçerli mi?
    LLM integration görevi de verdiyse kabul edilir (zorunlu değil)."""
    if not isinstance(tasks, list):
        return False
    bulunan = set()
    for t in tasks:
        if not isinstance(t, dict):
            return False
        if t.get("category") not in ALL_CATEGORIES:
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
    return set(CATEGORIES) <= bulunan


def add_integration_task(tasks):
    """S4-02: integration görevi yoksa listenin sonuna ekler (5. adım)."""
    if not any(t.get("category") == INTEGRATION for t in tasks):
        tasks.append(dict(INTEGRATION_TASK, weights=dict(INTEGRATION_TASK["weights"])))
    return tasks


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
                return add_dependencies(add_integration_task(tasks))  # S4-02 + S3-07
            except DependencyError:
                continue  # LLM'in bağımlılıkları tutarsız (ör. döngü), tekrar dene
    raise ValueError("LLM geçerli bir alt görev listesi üretemedi")
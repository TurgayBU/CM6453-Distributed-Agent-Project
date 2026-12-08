"""S3-07: Görev bağımlılığı (basit kategori sıralaması).

Bağımlılıklar kategori adıyla yazılır (her kategoriden bir görev var),
ör. backend görevi için depends_on = ["database"].

Sıra, S1-04 prompt hattındakiyle (requirements-service/prompt_builder.py
PIPELINE_ORDER) aynı: database -> backend -> frontend. Testing, backend'in
ürettiği kodu test ettiği için yalnızca backend'i bekler (Sprint 3 rehberi).
S4-02: integration, backend + frontend + testing çıktılarını birlikte kontrol
ettiği için hepsini bekler ve en son çalışır. database'e de doğrudan bağlıdır:
görevin context'ine yalnızca doğrudan bağımlılıkların dosyaları eklenir
(db_writer.dependency_context) ve tablo kontrolü için schema.sql gerekir.

Kontroller Sprint 2 plan doğrulamasındaki (model_eval/model_eval_zor.py
score_plan) kurallarla aynı: bilinen id, döngü yok, backend -> database,
testing -> en az bir başka iş.
"""

CATEGORY_DEPENDENCIES = {
    "database": [],
    "backend": ["database"],
    "frontend": ["backend"],
    "testing": ["backend"],
    "integration": ["database", "backend", "frontend", "testing"],
}


# Sprint 5, parça parça yapım: frontend sözleşmeden yazılır, backend'in dosyasına ihtiyacı yok.
# Database bitince backend (ekip modunda RAIF DGX) ve frontend (bilgisayar) aynı anda çalışır;
# önceden bilgisayar backend bitene kadar boş bekliyordu (yapım 12: 1:36 boşta). Backend bir
# endpoint'i yazamazsa entegrasyon bunu yakalar, çakışma çözümü (S4-07) düzeltme gönderir.
PLAN_DEPENDENCIES = {"frontend": ["database"]}


def parallel_with_plan(tasks):
    """Plan (sözleşme) varken frontend backend'i beklemez."""
    for t in tasks:
        if t.get("category") in PLAN_DEPENDENCIES:
            t["depends_on"] = list(PLAN_DEPENDENCIES[t["category"]])
    validate_dependencies(tasks)
    return tasks


class DependencyError(ValueError):
    """Görev sırası bağımlılık kuralını bozuyor."""


def _deps_of(task):
    """Görevin depends_on listesi; yoksa kategorinin varsayılanı."""
    deps = task.get("depends_on")
    if deps is None:
        return list(CATEGORY_DEPENDENCIES.get(task.get("category"), []))
    return list(deps)


def add_dependencies(tasks):
    """Her göreve `depends_on` listesi ekler ve doğrular.
    LLM geçerli bir liste verdiyse o kullanılır, vermediyse kategorinin
    varsayılanı (CATEGORY_DEPENDENCIES)."""
    for t in tasks:
        t["depends_on"] = _deps_of(t)
    validate_dependencies(tasks)
    return tasks


def validate_dependencies(tasks):
    """Bağımlılıkları kontrol eder; sorun varsa DependencyError fırlatır.
    Döndürür: {kategori: [bağımlı olduğu kategoriler]}"""
    by_cat = {t["category"]: t for t in tasks}
    graph = {}
    for t in tasks:
        cat = t["category"]
        deps = _deps_of(t)
        for d in deps:
            if not isinstance(d, str) or d not in by_cat:
                raise DependencyError(f"{cat}: bilinmeyen bağımlılık {d!r}")
            if d == cat:
                raise DependencyError(f"{cat} kendisine bağımlı olamaz")
        if len(set(deps)) != len(deps):
            raise DependencyError(f"{cat}: aynı bağımlılık birden fazla yazılmış")
        graph[cat] = deps

    if "backend" in graph and "database" in by_cat and "database" not in graph["backend"]:
        raise DependencyError("backend görevi database görevine bağımlı olmalı")
    if "testing" in graph and not any(d != "testing" for d in graph["testing"]):
        raise DependencyError("testing görevi en az bir başka işe bağımlı olmalı")
    if "integration" in graph:  # S4-02: diğer işlerin hepsi bittikten sonra çalışır
        missing = [c for c in CATEGORY_DEPENDENCIES["integration"]
                   if c in by_cat and c not in graph["integration"]]
        if missing:
            raise DependencyError(f"integration görevi {', '.join(missing)} görevine bağımlı olmalı")

    order_categories(graph)  # döngü varsa DependencyError
    return graph


def order_categories(graph):
    """Bağımlılık grafiğini sıralar (Kahn algoritması).
    graph: {kategori: [bağımlı olduğu kategoriler]}. Döngüde DependencyError.
    Aynı seviyedekiler CATEGORY_DEPENDENCIES sırasıyla gelir (deterministik)."""
    rank = {c: i for i, c in enumerate(CATEGORY_DEPENDENCIES)}
    remaining = {c: set(deps) for c, deps in graph.items()}
    order = []
    while remaining:
        ready = sorted((c for c, deps in remaining.items() if not deps),
                       key=lambda c: rank.get(c, len(rank)))
        if not ready:
            raise DependencyError("Bağımlılık döngüsü var: " + ", ".join(sorted(remaining)))
        for c in ready:
            order.append(c)
            del remaining[c]
        for deps in remaining.values():
            deps.difference_update(ready)
    return order


def order_tasks(tasks):
    """Görevleri bağımlılık sırasına dizer (aynı kategoride önceliğe göre)."""
    order = order_categories(validate_dependencies(tasks))
    rank = {c: i for i, c in enumerate(order)}
    return sorted(tasks, key=lambda t: (rank[t["category"]], t.get("priority") or 0))


def validate_order(tasks):
    """Bir görev, bağımlı olduğu kategoriden önce gelmişse hata verir."""
    seen = set()
    for t in tasks:
        missing = [d for d in t.get("depends_on", []) if d not in seen]
        if missing:
            raise DependencyError(
                f"'{t['category']}' görevi, {missing} tamamlanmadan önce geliyor."
            )
        seen.add(t["category"])


def missing_dependencies(task, completed):
    """Görevin henüz tamamlanmamış bağımlılıkları. completed: kategori kümesi."""
    return [d for d in task.get("depends_on") or [] if d not in completed]


def is_ready(task, tasks):
    """Bağımlı olduğu kategorilerin tüm görevleri 'done' mı?"""
    for dep in task.get("depends_on", []):
        dep_tasks = [x for x in tasks if x["category"] == dep]
        if any(x.get("status") != "done" for x in dep_tasks):
            return False
    return True


def ready_tasks(tasks):
    """Şu an gönderilebilecek (bekleyen ve bağımlılığı bitmiş) görevler."""
    return [
        t for t in tasks
        if t.get("status") in (None, "pending") and is_ready(t, tasks)
    ]

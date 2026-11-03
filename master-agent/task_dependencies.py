"""S3-07: Görev bağımlılığı (basit kategori sıralaması)."""

CATEGORY_DEPENDENCIES = {
    "database": [],
    "backend": ["database"],
    "frontend": ["backend"],
    "testing": ["backend", "frontend"],
}


class DependencyError(ValueError):
    """Görev sırası bağımlılık kuralını bozuyor."""


def add_dependencies(tasks):
    """Her göreve kategorisine göre `depends_on` listesi ekler."""
    for t in tasks:
        t["depends_on"] = list(CATEGORY_DEPENDENCIES[t["category"]])
    return tasks


def order_tasks(tasks):
    """Görevleri bağımlılık sırasına dizer (aynı kategoride önceliğe göre)."""
    rank = {c: i for i, c in enumerate(CATEGORY_DEPENDENCIES)}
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
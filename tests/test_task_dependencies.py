import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "master-agent"))

import task_dependencies as td  # noqa: E402


def _tasks():
    return [
        {"category": "testing", "title": "t"},
        {"category": "frontend", "title": "f"},
        {"category": "backend", "title": "b"},
        {"category": "database", "title": "d"},
    ]


def test_order_puts_database_first_and_testing_last():
    ordered = td.order_tasks(td.add_dependencies(_tasks()))
    assert [t["category"] for t in ordered] == [
        "database", "backend", "frontend", "testing"
    ]


def test_validate_order_accepts_ordered_tasks():
    ordered = td.order_tasks(td.add_dependencies(_tasks()))
    td.validate_order(ordered)


def test_validate_order_rejects_backend_before_database():
    tasks = td.add_dependencies(_tasks())
    bad = [t for t in tasks if t["category"] in ("backend", "database")]
    bad.sort(key=lambda t: t["category"] != "backend")
    with pytest.raises(td.DependencyError):
        td.validate_order(bad)


def test_backend_waits_for_database():
    tasks = td.order_tasks(td.add_dependencies(_tasks()))
    assert [t["category"] for t in td.ready_tasks(tasks)] == ["database"]


def test_backend_ready_after_database_done():
    tasks = td.order_tasks(td.add_dependencies(_tasks()))
    tasks[0]["status"] = "done"
    assert [t["category"] for t in td.ready_tasks(tasks)] == ["backend"]


def test_testing_waits_only_for_backend():
    tasks = td.order_tasks(td.add_dependencies(_tasks()))
    assert [t["category"] for t in td.ready_tasks(tasks)] == ["database"]
    for t in tasks:
        if t["category"] in ("database", "backend"):
            t["status"] = "done"
    cats = [t["category"] for t in td.ready_tasks(tasks)]
    assert cats == ["frontend", "testing"]   # ikisi de backend bitince gider


def test_sira_prompt_hattiyla_ayni():
    """S1-04 prompt hattındaki (prompt_builder.PIPELINE_ORDER) bağımlılıklarla aynı."""
    import importlib.util
    root = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location(
        "prompt_builder", root / "requirements-service" / "prompt_builder.py")
    pb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pb)
    stages = {step["stage"] for step in pb.PIPELINE_ORDER}
    for step in pb.PIPELINE_ORDER:
        if step["stage"] in td.CATEGORY_DEPENDENCIES:
            # prompt hattında testing aşaması yok; integration ayrıca testing'i de bekler
            ours = [d for d in td.CATEGORY_DEPENDENCIES[step["stage"]] if d in stages]
            assert ours == step["depends_on"]


# ---------------------------------------------------------------- S3-07 doğrulama
# Sprint 2 plan doğrulama kuralları: bilinen id, döngü yok,
# backend -> database, testing -> başka iş.

@pytest.mark.parametrize("degisiklik, mesaj", [
    ({"database": ["testing"]}, "döngü"),           # database -> testing -> ... -> database
    ({"backend": ["backend", "database"]}, "kendisine"),
    ({"frontend": ["mobile"]}, "bilinmeyen"),
    ({"backend": ["frontend"]}, "database"),        # backend database'e bağlı değil
    ({"testing": []}, "başka işe"),
])
def test_gecersiz_bagimliliklar_reddedilir(degisiklik, mesaj):
    tasks = _tasks()
    for t in tasks:
        if t["category"] in degisiklik:
            t["depends_on"] = degisiklik[t["category"]]
    with pytest.raises(td.DependencyError, match=mesaj):
        td.add_dependencies(tasks)


def test_llm_bagimliligi_gecerliyse_korunur():
    tasks = _tasks()
    tasks[0]["depends_on"] = ["backend", "frontend"]               # testing
    deps = {t["category"]: t["depends_on"] for t in td.add_dependencies(tasks)}
    assert deps["testing"] == ["backend", "frontend"]
    assert deps["backend"] == ["database"]                         # varsayılan


def test_eksik_bagimliliklar():
    backend = {"category": "backend", "depends_on": ["database"]}
    assert td.missing_dependencies(backend, set()) == ["database"]
    assert td.missing_dependencies(backend, {"database"}) == []

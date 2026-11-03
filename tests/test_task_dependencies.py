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


def test_testing_waits_for_backend_and_frontend():
    tasks = td.order_tasks(td.add_dependencies(_tasks()))
    for t in tasks:
        if t["category"] in ("database", "backend"):
            t["status"] = "done"
    cats = [t["category"] for t in td.ready_tasks(tasks)]
    assert cats == ["frontend"]
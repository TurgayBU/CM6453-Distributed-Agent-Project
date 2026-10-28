"""
Requirement Service tests (S1-04)
Gereksinim → prompt hattı üretimi ve HTTP API'si. Ollama veya Master Agent gerektirmez.
"""
import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

SERVICE_DIR = Path(__file__).resolve().parents[1] / "requirements-service"
sys.path.insert(0, str(SERVICE_DIR))

from prompt_builder import (  # noqa: E402
    ProjectSpec,
    ValidationError,
    build_pipeline,
    fill_placeholders,
)
from server import make_server  # noqa: E402

VALID = {
    "name": "Online Library",
    "description": "Members can search books, borrow and return them; librarians manage the catalog and see overdue loans.",
    "database_tech": "SQLite",
    "backend_tech": "Python FastAPI",
    "frontend_tech": "",
    "notes": "",
}


# ---------- prompt_builder ----------

def test_pipeline_order_is_database_backend_frontend_integration():
    pipeline = build_pipeline(ProjectSpec.from_dict(VALID))
    assert [s.stage for s in pipeline.steps] == ["database", "backend", "frontend", "integration"]
    assert [s.step for s in pipeline.steps] == [1, 2, 3, 4]


def test_each_step_depends_on_previous_outputs():
    steps = {s.stage: s for s in build_pipeline(ProjectSpec.from_dict(VALID)).steps}
    assert steps["database"].depends_on == []
    assert steps["backend"].depends_on == ["database"]
    assert steps["frontend"].depends_on == ["backend"]
    assert set(steps["integration"].depends_on) == {"database", "backend", "frontend"}
    # Bağımlılıklar prompt içinde yer tutucu olarak bulunmalı
    for step in steps.values():
        for dep in step.depends_on:
            assert f"{{{{{dep}.output}}}}" in step.prompt
    assert "{{" not in steps["database"].prompt


def test_prompts_contain_project_details():
    pipeline = build_pipeline(ProjectSpec.from_dict(VALID))
    for step in pipeline.steps:
        assert VALID["name"] in step.prompt
        assert VALID["description"] in step.prompt
        assert "SQLite" in step.prompt
        assert '"files"' in step.prompt  # ortak çıktı formatı


def test_missing_tech_is_marked_as_not_specified():
    prompt = build_pipeline(ProjectSpec.from_dict(VALID)).steps[0].prompt
    assert "- Frontend: not specified" in prompt


@pytest.mark.parametrize(
    "field, value",
    [("name", ""), ("name", "ab"), ("description", "too short"), ("description", "x" * 50_001)],
)
def test_invalid_input_is_rejected(field, value):
    with pytest.raises(ValidationError):
        ProjectSpec.from_dict({**VALID, field: value})


def test_non_string_field_is_rejected():
    with pytest.raises(ValidationError):
        ProjectSpec.from_dict({**VALID, "name": 123})


def test_fill_placeholders():
    backend = build_pipeline(ProjectSpec.from_dict(VALID)).steps[1]
    filled = fill_placeholders(backend.prompt, {"database": "CREATE TABLE books (...);"})
    assert "CREATE TABLE books" in filled
    assert "{{database.output}}" not in filled


def test_fill_placeholders_fails_when_output_missing():
    integration = build_pipeline(ProjectSpec.from_dict(VALID)).steps[3]
    with pytest.raises(KeyError):
        fill_placeholders(integration.prompt, {"database": "x"})


# ---------- HTTP server ----------

@pytest.fixture
def server_url(tmp_path):
    server = make_server("127.0.0.1", 0, output_dir=tmp_path)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", tmp_path
    server.shutdown()
    server.server_close()


def _request(url, data=None):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as res:
            return res.status, json.loads(res.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


def test_post_creates_and_saves_pipeline(server_url):
    url, out_dir = server_url
    status, data = _request(f"{url}/api/prompts", VALID)
    assert status == 201
    assert len(data["steps"]) == 4
    saved = out_dir / f"{data['requirement_id']}.json"
    assert saved.exists()

    status, again = _request(f"{url}/api/prompts/{data['requirement_id']}")
    assert status == 200 and again == data

    status, listing = _request(f"{url}/api/prompts")
    assert status == 200 and listing[0]["name"] == VALID["name"]


def test_post_invalid_returns_field_errors(server_url):
    url, out_dir = server_url
    status, data = _request(f"{url}/api/prompts", {**VALID, "description": "short"})
    assert status == 400
    assert "description" in data["fields"]
    assert list(out_dir.iterdir()) == []


def test_unknown_id_and_path_traversal_return_404(server_url):
    url, _ = server_url
    assert _request(f"{url}/api/prompts/req-20990101-000000-abcdef")[0] == 404
    assert _request(f"{url}/api/prompts/..%2F..%2Fserver")[0] == 404


def test_static_page_is_served(server_url):
    url, _ = server_url
    with urllib.request.urlopen(f"{url}/requirements.html", timeout=5) as res:
        assert res.status == 200
        assert b"requirement-form" in res.read()


def test_get_agents_returns_agent_list_with_statuses(server_url):
    url, _ = server_url
    status, agents = _request(f"{url}/api/agents")
    assert status == 200
    assert isinstance(agents, list)
    assert len(agents) > 0

    first = agents[0]
    assert "agent_name" in first
    assert "status" in first
    assert first["status"] in ("online", "busy", "offline")
    assert "skills" in first
    assert "coding_score" in first


def test_post_agents_refresh(server_url):
    url, _ = server_url
    status, res = _request(f"{url}/api/agents/refresh", {})
    assert status == 200
    assert res["status"] == "refreshed"
    assert "agents" in res


def test_update_agent_status(server_url):
    url, _ = server_url
    status, agents = _request(f"{url}/api/agents")
    agent_name = agents[0]["agent_name"]

    # Durumu busy yap
    status, res = _request(f"{url}/api/agents/status", {"agent_name": agent_name, "status": "busy"})
    assert status == 200
    assert res["new_status"] == "busy"

    # Kontrol et
    _, updated_agents = _request(f"{url}/api/agents")
    target = next(a for a in updated_agents if a["agent_name"] == agent_name)
    assert target["status"] == "busy"

    # Tekrar online yap
    status, res = _request(f"{url}/api/agents/status", {"agent_name": agent_name, "status": "online"})
    assert status == 200
    assert res["new_status"] == "online"


def test_invalid_agent_status_rejected(server_url):
    url, _ = server_url
    status, res = _request(f"{url}/api/agents/status", {"agent_name": "agent_merve", "status": "unknown"})
    assert status == 400


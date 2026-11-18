# Frontend Agent

The agent responsible for web interface development.

## Agent profile

| Field | Value |
| --- | --- |
| Agent name (database) | `agent_melisa` |
| Category | `frontend` |
| Model | `qwen2.5-coder:7b` |
| Port | `8101` |
| Measured scores (S2-02) | coding 79 · reasoning 73 · context 73 |

The scores come from `model_eval/model_eval_zor.py` and are stored in the `agents` table; the Master Agent uses them to pick this agent (S2-04).

## Tasks

- Build user interface screens
- Connect the interface to backend APIs

## Running the agent (S2-08)

From the repository root, on the machine that hosts this agent:

```bash
python3 worker-agents/common/agent_server.py --name agent_melisa --category frontend --port 8101 --model qwen2.5-coder:7b --master-url http://master:8000
```

Check it: `curl http://localhost:8101/heartbeat` returns a `HEARTBEAT` message with `"status": "online"`.

In Sprint 2 the agent validated and queued tasks it received from the Master Agent. Since Sprint 3 (S3-01) it executes them with its model; see below.

## Task execution (S3-01)

The role lives in [`role.py`](role.py) and follows the shared role interface used by the agent loop (`worker-agents/common/task_runner.py`, S3-05):

| Item | Value |
| --- | --- |
| Input | requirement + frontend task + the backend endpoint list. It arrives through the S3-07 dependency (`context["files"]["backend/app.py"]`); the `ENDPOINTS` list is read from that file without running it. A direct `context["endpoints"]` list is also accepted. |
| Output | `frontend/index.html`, a single-file interface (HTML + inline CSS + plain JavaScript) |
| Backend address | `const API_BASE = "http://localhost:9000"` (the backend agent's default port), can be changed with `context["api_base"]` |

`run(task, context, llm)` builds the prompt, calls the model with JSON mode **off**, pulls the HTML out of the answer and validates it. A rejected answer is retried (3 attempts at most), and each retry tells the model why the last answer failed.

Validation (`validate(code, context)`):

1. The answer is not empty and is HTML, not Python or plain text.
2. Python's `html.parser` reads it without errors and every opened tag is closed (void tags such as `<input>` and tags whose end tag is optional in HTML5, such as `<li>` and `<p>`, are allowed).
3. It is a full document (`<html>` / `<body>`) with a `<script>` that calls the backend with `fetch` (or `XMLHttpRequest`).
4. It uses at least one of the backend endpoints. A path with parameters such as `/api/loans/<id>/return` counts when its fixed parts appear, for example `` `/api/loans/${id}/return` ``.

The `TASK_RESULT` `details` field reports `endpoints_used`, `endpoints_unused`, `page_title`, `external_resources` (CDN links, reported but not rejected) and `lines`.

### Trying it without the Master

With Ollama running:

```bash
python3 worker-agents/frontend-agent/role.py --model qwen2.5-coder:7b
```

By default the endpoint list comes from `projects/manual/backend/app.py` (written by `backend-agent/role.py`). When that file is missing it falls back to the sample backend [`examples/library_app.py`](examples/library_app.py), so the frontend can be tried without waiting for the backend agent. The interface is written to `projects/manual/frontend/index.html`. Start the backend (`python3 worker-agents/frontend-agent/examples/library_app.py`) and open the file in a browser.

### Tests

```bash
python3 -m pytest -q tests/test_frontend_role.py
```

The tests use a fake LLM, so Ollama is not needed. The real model test is marked `@pytest.mark.integration` and only runs with `--run-integration`.

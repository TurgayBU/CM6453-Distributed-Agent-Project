# Backend Agent

The agent that develops the server-side business logic.

## Agent profile

| Field | Value |
| --- | --- |
| Agent name (database) | `agent_merve` |
| Category | `backend` |
| Model | `gemma3:4b` |
| Port | `8102` |
| Measured scores (S2-02) | coding 76 · reasoning 73 · context 73 |

The scores come from `model_eval/model_eval_zor.py` and are stored in the `agents` table; the Master Agent uses them to pick this agent (S2-04).

## Tasks

- Write API endpoints
- Implement business logic
- Communicate with the frontend

## Running the agent (S2-08)

From the repository root, on the machine that hosts this agent:

```bash
python3 worker-agents/common/agent_server.py --name agent_merve --category backend --port 8102 --model gemma3:4b --master-url http://master:8000
```

Check it: `curl http://localhost:8102/heartbeat` returns a `HEARTBEAT` message with `"status": "online"`.

In Sprint 2 the agent validates and queues tasks it receives from the Master Agent.

## Task execution (S3-02)

`role.py` turns a backend task into working code with the agent's model.

**Input:** the task, the requirement text and the schema written by the Database Agent (`context["files"]["database/schema.sql"]`).
**Output:** `backend/app.py`, a single-file REST API that uses only the Python standard library (`http.server` + `sqlite3`), plus an `ENDPOINTS` list the Frontend Agent (S3-01) will read.

How it works:

1. `build_prompt()` gives the model the requirement, the schema with its table names, fixed rules (stdlib only, `BaseHTTPRequestHandler`, JSON endpoints under `/api/`, CORS header, `executescript` for the schema, an `ENDPOINTS` list, server started only under `if __name__ == "__main__":`, port 9000) and a short code skeleton to complete.
2. The answer's code block is extracted (`common/codegen.py` → `extract_code`).
3. `validate()` checks, cheapest first:
   - static: not empty → compiles → no non-stdlib imports (Flask etc.) → has the main guard → readable `ENDPOINTS` with valid methods/paths → no `SimpleHTTPRequestHandler` → a handler class with `do_GET` → no `input()` → uses at least one schema table
   - import: imports cleanly in a separate process (10 s timeout)
   - **smoke test:** actually starts the server in an empty temp folder on a free port and calls every parameter-free `GET` endpoint; each must answer `200` with JSON. This catches crashes at startup (e.g. `cursor.execute` on a multi-statement schema) and servers that never route to the API.
4. If a check fails, the reason is added to the prompt and the model tries again (3 attempts by default). If Ollama is unreachable it stops at once.

`examples/rejected_gemma3_app.py.txt` is a real `gemma3:4b` answer that passed the first version of these checks but crashed when run; it is kept as a regression test.

`run()` returns a dictionary that S3-05 turns into a `TASK_RESULT`:

```python
{"status": "done", "files": {"backend/app.py": "..."}, "endpoints": [...],
 "attempts": 2, "error": "", "summary": "6 endpoint, tablolar: members, books, loans"}
```

### Try it without the Master Agent

Ollama must be running with the model pulled (`ollama pull gemma3:4b`):

```bash
python3 worker-agents/backend-agent/role.py
python3 worker-agents/backend-agent/role.py --model qwen2.5-coder:7b --schema my_schema.sql --requirement "Todo app"
python3 worker-agents/backend-agent/role.py --ollama http://<tailscale-device-name>:11434
```

By default it uses `examples/library_schema.sql` and writes to `projects/manual/backend/app.py` (git-ignored). Run the result with `python3 projects/manual/backend/app.py` and open `http://localhost:9000/api/...`.

Tests: `pytest tests/test_backend_role.py` (uses a fake LLM, no Ollama needed).

Not in S3-02: receiving the task over HTTP, calling `run()` and sending `TASK_RESULT` back to the Master is the shared agent loop in S3-05.

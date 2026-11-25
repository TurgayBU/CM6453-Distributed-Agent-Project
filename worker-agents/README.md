# Worker Agents

Specialized task-executing agents.

## Agents

- `frontend-agent/`: Frontend development
- `backend-agent/`: Backend development
- `database-agent/`: Database operations
- `testing-agent/`: Test automation
- `integration-agent/`: Code integration
- `review-agent/`: Code review (S4-04): security and error-handling review of every code step; sends serious problems back to the author agent

## Agent Communication Protocol (S2-08)

Every worker agent runs `common/agent_server.py`, which speaks the message protocol in `shared/protocol.py`:

- `GET /heartbeat` → `HEARTBEAT` (`online` / `busy`, current task)
- `POST /task` ← `TASK_ASSIGN`, replies `TASK_ACK` (202 accepted / 409 rejected: wrong category or full queue)
- `GET /tasks`, `POST /tasks/clear` → inspect / clear the agent's queue
- `GET /results` → the last `TASK_RESULT` messages this agent produced (debugging)

Run one agent on your own machine (`--master-url` is where results are sent):

```bash
python worker-agents/common/agent_server.py --name agent_melisa --category frontend --port 8101 --model qwen2.5-coder:7b --master-url http://master:8000
```

## Task execution and results (S3-05)

`common/task_runner.py` runs in the background next to the agent server and works through the queue one task at a time:

```
take the next task → load worker-agents/<category>-agent/role.py → call the agent's model
→ check the output → POST TASK_RESULT to {master-url}/api/results → remove the task from the queue
```

- The task stays in the queue while it runs, so the agent reports `busy`; when the queue is empty it is `online` again.
- `TASK_RESULT` carries the produced files (`files: {"backend/app.py": "..."}`), `summary`, `error`, `attempts`, `model_name`, `details` (role-specific extras such as the backend's endpoint list) and timing (`started_at`, `finished_at`, `duration_ms`). Agents do not share a disk, so the code travels inside the message.
- Errors never stop the agent: a missing `role.py`, an unreachable Ollama or a role exception becomes a `failed` result with a readable reason.
- If the Master cannot be reached, or answers 5xx / 404 (the task may not be saved yet), the result is retried after 1, 2, 4, 8 and 16 seconds. Other 4xx answers (for example 409, task assigned to another agent) are not retried.
- `TASK_ASSIGN.context` (optional) holds what the task needs: `{"requirement": "...", "llm": "ollama" | "mock", "files": {...}}`. With `"llm": "mock"` (the "Sahte LLM" option in the dashboard) no model is called; the task is marked done after a short wait and the summary says it was simulated. This lets the whole message flow run without Ollama.

`python3 start.py` starts the local agents with their task runners. `run_local_agents.py` (Sprint 2) still starts agents without runners.

Run all four locally for a demo: `python worker-agents/run_local_agents.py` (addresses from `shared/config.py` → `AGENT_ENDPOINTS`).

## Role interface (Sprint 3)

Each agent folder gets a `role.py` with the same shape, so the shared agent loop (S3-05, `common/task_runner.py`) can call any of them. A role needs either `run(...)`, or `OUTPUT_FILE` + `build_prompt(...)` + `validate(...)`; in the second case the loop generates code, extracts it, validates it and retries up to 3 times, telling the model why the previous answer was rejected:

```python
CATEGORY = "backend"            # matches the agent's category
OUTPUT_FILE = "backend/app.py"  # path inside projects/<requirement_id>/
def build_prompt(task, context, previous_error=None) -> str
def validate(code, context) -> Validation   # ok, reason, details
def run(task, context, llm, max_attempts=3) -> dict  # status, files, error, attempts, ...
```

`context` is `{"requirement": "...", "files": {"database/schema.sql": "..."}}`: the outputs of earlier agents (database → backend → frontend; testing after backend).

Shared helpers for all roles are in `common/codegen.py`: `extract_code`, `compile_error`, `non_stdlib_imports`, `has_main_guard`, `import_check`. Call `llm.generate(prompt, json_mode=False)` for code; JSON mode wraps code inside a JSON field and breaks it.

Done: `frontend-agent/role.py` (S3-01), `backend-agent/role.py` (S3-02), `testing-agent/role.py` (S3-04). Use them as the reference for S3-03.

Sprint 2 details: [`docs/sprint-2-implementation.md`](../docs/sprint-2-implementation.md)

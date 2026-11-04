# Worker Agents

Specialized task-executing agents.

## Agents

- `frontend-agent/`: Frontend development
- `backend-agent/`: Backend development
- `database-agent/`: Database operations
- `testing-agent/`: Test automation
- `integration-agent/`: Code integration

## Agent Communication Protocol (S2-08)

Every worker agent runs `common/agent_server.py`, which speaks the message protocol in `shared/protocol.py`:

- `GET /heartbeat` → `HEARTBEAT` (`online` / `busy`, current task)
- `POST /task` ← `TASK_ASSIGN`, replies `TASK_ACK` (202 accepted / 409 rejected: wrong category or full queue)
- `GET /tasks`, `POST /tasks/clear` → inspect / clear the agent's queue

Run one agent on your own machine:

```bash
python worker-agents/common/agent_server.py --name agent_melisa --category frontend --port 8101 --model qwen2.5-coder:7b
```

Run all four locally for a demo: `python worker-agents/run_local_agents.py` (addresses from `shared/config.py` → `AGENT_ENDPOINTS`).

## Role interface (Sprint 3)

Each agent folder gets a `role.py` with the same shape, so the shared agent loop (S3-05) can call any of them:

```python
CATEGORY = "backend"            # matches the agent's category
OUTPUT_FILE = "backend/app.py"  # path inside projects/<requirement_id>/
def build_prompt(task, context, previous_error=None) -> str
def validate(code, context) -> Validation   # ok, reason, details
def run(task, context, llm, max_attempts=3) -> dict  # status, files, error, attempts, ...
```

`context` is `{"requirement": "...", "files": {"database/schema.sql": "..."}}`: the outputs of earlier agents (database → backend → frontend; testing after backend).

Shared helpers for all roles are in `common/codegen.py`: `extract_code`, `compile_error`, `non_stdlib_imports`, `has_main_guard`, `import_check`. Call `llm.generate(prompt, json_mode=False)` for code; JSON mode wraps code inside a JSON field and breaks it.

Done: `backend-agent/role.py` (S3-02), `testing-agent/role.py` (S3-04). Use them as the reference for S3-01 and S3-03.

Sprint 2 details: [`docs/sprint-2-implementation.md`](../docs/sprint-2-implementation.md)

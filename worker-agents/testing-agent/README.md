# Testing Agent

The agent responsible for test automation and quality assurance.

## Agent profile

| Field | Value |
| --- | --- |
| Agent name (database) | `agent_okan` |
| Category | `testing` |
| Model | `gemma3:4b` |
| Port | `8104` |
| Measured scores (S2-02) | coding 76 · reasoning 73 · context 73 |

The scores come from `model_eval/model_eval_zor.py` and are stored in the `agents` table; the Master Agent uses them to pick this agent (S2-04).

## Tasks

- Write unit tests
- Run integration tests
- Report bugs
- Perform code review

## Running the agent (S2-08)

From the repository root, on the machine that hosts this agent:

```bash
python3 worker-agents/common/agent_server.py --name agent_okan --category testing --port 8104 --model gemma3:4b --master-url http://master:8000
```

Check it: `curl http://localhost:8104/heartbeat` returns a `HEARTBEAT` message with `"status": "online"`.

In Sprint 2 the agent validates and queues tasks it receives from the Master Agent.

## Task execution (S3-04)

`role.py` turns a testing task into working test code with the agent's model.

**Input:** the task, the requirement text and the backend code produced by the Backend Agent (`context["files"]["backend/app.py"]`).
**Output:** `testing/test_app.py`, a single-file unittest suite that uses only the Python standard library (`unittest`, `urllib.request`, `threading`, `json`).

How it works:

1. `build_prompt()` gives the model the requirement, the backend code to test, and fixed rules (stdlib only, `unittest.TestCase`, test methods named `test_*`, start the server on a free port in setUp, use `urllib.request`, at least 3 tests, `if __name__ == "__main__": unittest.main()`).
2. The answer's code block is extracted (`common/codegen.py` → `extract_code`).
3. `validate()` checks, cheapest first:
   - static: not empty → compiles → no non-stdlib imports (pytest etc.) → has the main guard → at least one `test_*` method in a TestCase subclass
   - **run tests:** actually runs the generated tests against `app.py` in a temp folder; if the test file itself fails to load (SyntaxError, ImportError, NameError), that's a validation failure fed back to the model. Normal test assertion failures are *not* treated as validation failures (the backend code may be wrong, not the test code).
4. If a check fails, the reason is added to the prompt and the model tries again (3 attempts by default). If Ollama is unreachable it stops at once.

`run()` returns a dictionary that S3-05 turns into a `TASK_RESULT`:

```python
{"status": "done", "files": {"testing/test_app.py": "..."}, "test_count": 3,
 "attempts": 1, "error": "", "summary": "3 test metodu"}
```

### Try it without the Master Agent

First produce a backend with the Backend Agent (S3-02), then run the Testing Agent against it:

```bash
python3 worker-agents/backend-agent/role.py
python3 worker-agents/testing-agent/role.py
python3 worker-agents/testing-agent/role.py --model qwen2.5-coder:7b --app projects/manual/backend/app.py
python3 worker-agents/testing-agent/role.py --ollama http://<tailscale-device-name>:11434
```

By default it reads `projects/manual/backend/app.py` (Backend Agent's output) and writes to `projects/manual/testing/test_app.py` (git-ignored). Run the tests with `python3 -m unittest projects/manual/testing/test_app.py`.

Tests: `pytest tests/test_testing_role.py` (uses a fake LLM, no Ollama needed).

Not in S3-04: receiving the task over HTTP, calling `run()` and sending `TASK_RESULT` back to the Master is the shared agent loop in S3-05.

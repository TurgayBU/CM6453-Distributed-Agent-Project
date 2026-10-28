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

Executing the task with the agent's LLM is Sprint 3 scope. Details: [`docs/sprint-2-implementation.md`](../docs/sprint-2-implementation.md)

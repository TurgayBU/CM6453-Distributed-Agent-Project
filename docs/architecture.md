# Architecture Design

## Overall Structure

```mermaid
flowchart TD
    U[User] -->|requirement| M[Master Agent]
    M -->|break_down: tasks + capability weights| M
    M -->|select agent by measured scores| M
    M -->|POST /task: TASK_ASSIGN| W[Worker Agents]
    W -->|TASK_ACK: accepted / rejected| M
    M -->|GET /heartbeat| W
    M --> DB[(SQLite: requirements, tasks, task_routing, task_dependencies, task_results, agents)]
    DB --> UI[Dashboard: requirements-service + web]
```

Each worker agent runs on its team member's own machine. The machines are connected over a Tailscale network and reached by their device names (MagicDNS), e.g. `http://agent-melisa:8101`.

## Components

### Master Agent (`master-agent/`)

- Receives and validates the user requirement (`master_agent.py`)
- Breaks it down into frontend / backend / database / testing tasks and assigns capability weights (`task_breakdown.py`)
- Reads candidate agents and their measured scores from the database (`agent_registry.py`)
- Selects the best online agent for each task (`agent_selector.py`)
- Sends each task over HTTP and records the result (`agent_client.py`, `distribution.py`, `db_writer.py`)
- Tracks agent availability (`agent_status.py`)

### Worker Agents (`worker-agents/`)

- Frontend Agent: Web interface
- Backend Agent: API and business logic
- Database Agent: Database operations
- Testing Agent: Test automation
- Integration Agent: Code integration (Sprint 4)
- Code Review Agent: Reviews every code step's output for security holes and missing error handling before the steps that depend on it run; serious problems send the task back to the agent that wrote it (S4-04, `code_reviews` table)

Every worker runs `worker-agents/common/agent_server.py`. In Sprint 2 the agent validates and queues tasks; executing them with its LLM is Sprint 3.

### Database (`worker-agents/database-agent/db/`)

SQLite with six tables: `requirements`, `agents` (status + capability scores), `tasks`, `task_routing`, `task_dependencies` (which task waits for which, S3-07) and `task_results` (produced code, done/failed, agent, model, file path, start/finish time and duration, S3-07).

### Task Queue

The original design used a central Redis queue. In Sprint 2 it was replaced by direct HTTP calls from the Master Agent, with a small queue on each agent (`max_queue`, default 5). A busy agent reports `busy` in its heartbeat and is skipped by the selector.

## Communication Protocol (`shared/protocol.py`)

All messages are JSON objects with `type` and `protocol_version`.

| Message | Direction | Transport |
| --- | --- | --- |
| `TASK_ASSIGN` | Master → Agent | `POST /task` body |
| `TASK_ACK` | Agent → Master | response to `/task` (202 accepted, 409 rejected) |
| `HEARTBEAT` | Agent → Master | response to `GET /heartbeat` (`online` / `busy`) |
| `TASK_RESULT` | Agent → Master | Sprint 3 |

Agents started with `--master-url` additionally push their status to the dashboard (`POST /api/agents/status`) every `HEARTBEAT_INTERVAL` seconds.

## Sprint Plan

| Sprint | Topic | Duration |
|--------|------|------|
| 1 | Foundation + Requirements | 2 weeks |
| 2 | Agent Management | 2 weeks |
| 3 | Distributed Development | 2 weeks |
| 4 | Integration + Testing | 2 weeks |
| 5 | Final + Demo | 2 weeks |

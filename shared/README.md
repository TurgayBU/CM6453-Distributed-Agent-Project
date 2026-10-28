# Shared

Common models, configuration and the agent message protocol. Every component imports from this folder.

## Files

- `models.py`: Data models (`AgentProfile`, `Task`)
- `config.py`: Configuration constants
- `protocol.py`: Master ↔ Worker Agent message protocol (S2-08)

## Important settings in `config.py`

| Setting | Purpose |
| --- | --- |
| `MASTER_MODEL`, `OLLAMA_HOST`, `OLLAMA_TIMEOUT` | LLM used by the Master Agent for task breakdown |
| `DB_PATH` | SQLite database the Master Agent writes to |
| `AGENT_ENDPOINTS` | `agent_name → URL` of every worker agent. `localhost` for a one-machine demo; Tailscale device names (e.g. `http://agent-melisa:8101`) when each agent runs on its own machine |
| `DISPATCH_TIMEOUT` | Seconds to wait for an agent to accept a task |
| `HEARTBEAT_INTERVAL` | Seconds between status reports from an agent to the dashboard |

## Protocol (`protocol.py`)

All messages are JSON objects with `type` and `protocol_version`. Build them with the `make_*` helpers and check incoming ones with `validate_message()`, which raises `ProtocolError` on a missing field, unknown type or invalid value.

| Message | Direction | Helper |
| --- | --- | --- |
| `TASK_ASSIGN` | Master → Agent | `make_task_assign(task_id, category, title, description, weights)` |
| `TASK_ACK` | Agent → Master | `make_task_ack(task_id, agent_name, accepted, reason)` |
| `HEARTBEAT` | Agent → Master | `make_heartbeat(agent_name, status, category, current_task, model_name)` |
| `TASK_RESULT` | Agent → Master | `make_task_result(task_id, agent_name, status, output, error)` (Sprint 3) |

Tests: `pytest tests/test_protocol.py -v`

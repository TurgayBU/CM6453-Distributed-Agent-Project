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

In Sprint 2 the agent validates and queues tasks it receives from the Master Agent. Executing them with the model is Sprint 3 work.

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

In Sprint 2 the agent validates and queues tasks it receives from the Master Agent. Executing them with the model is Sprint 3 work.

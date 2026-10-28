# CM6453 Sprint 2 Report

Oct 28, 2026 · @Turgay

## Sprint 2 Goal and Status

Sprint 2 ("Agent Management") set out to let the Master Agent decide **which agent should do which task** based on measured capabilities, and to track whether each agent is available. The official scope was: agent capability profiles, model capability evaluation, task classification, an agent selection algorithm, task distribution, and agent status monitoring.

All eight Sprint 2 cards are complete and merged on the `s2-completion` branch. The full test suite passes (**136 passed, 5 skipped**; the skipped tests need a running Ollama instance), and the end-to-end flow was demonstrated live: a requirement is split into four tasks, each task is sent over HTTP to the best-scoring online agent, and every step is recorded in the database and shown on the dashboard.

## End-to-End Flow

```mermaid
flowchart TD
    R[Requirement] --> M[Master Agent: receive_requirement]
    M --> B["Task classification (S2-03)<br/>category + capability weights"]
    B --> H["Refresh agent status (S2-06)<br/>GET /heartbeat"]
    H --> D["Load candidates from DB (S2-01)<br/>measured scores (S2-02)"]
    D --> S["Agent selection (S2-04)<br/>filter, score, rank, pick"]
    S --> T["Send task (S2-05, S2-08)<br/>POST /task: TASK_ASSIGN -> TASK_ACK"]
    T --> W[(requirements / tasks / task_routing)]
    W --> UI["Dashboard (S2-07)<br/>/api/agents, /api/tasks"]
```

`master-agent/distribution.py` ties these steps together in one function, `distribute()`.

## Completed Work

| Card | Deliverable | Main files |
| --- | --- | --- |
| S2-01 | Agent capability profiles: `model_name`, `coding_score`, `reasoning_score`, `context_score`, `evaluated_at` on the `agents` table; role migration (`master`, `scrum_master`); import of measured scores; seed script for an empty database | `worker-agents/database-agent/db/` |
| S2-02 | Model capability evaluation: scores local Ollama models on coding (generated code is executed against test cases), reasoning (task planning and agent assignment puzzles) and context (picking current decisions out of a long document with trap answers) | `model_eval/` |
| S2-03 | Task classification: the LLM splits a requirement into frontend, backend, database and testing tasks and assigns each task capability weights that sum to 1; invalid output is retried | `master-agent/task_breakdown.py`, `prompts.py` |
| S2-04 | Agent selection: filter (category, `online` status, valid scores) → weighted score → deterministic ranking → pick; returns a reason instead of raising when no agent fits. Now uses the per-task weights from S2-03 | `master-agent/agent_selector.py` |
| S2-05 | Real task distribution: candidates are read from the database, tasks are sent over HTTP, rejections and unreachable agents are recorded with their reason, results are written to `requirements`, `tasks`, `task_routing`, and the receiving agent is marked `busy` | `master-agent/distribution.py`, `agent_client.py`, `agent_registry.py` |
| S2-06 | Agent status monitoring (backend): polls each agent's `/heartbeat` and stores `online` / `busy` / `offline` | `master-agent/agent_status.py` |
| S2-07 | Agent status monitoring (frontend): dashboard reads live agent status, scores and tasks from the REST API, refreshes every 5 seconds, falls back to mock data when the server is down | `web/`, `requirements-service/server.py` |
| S2-08 | Agent communication protocol: JSON messages `TASK_ASSIGN`, `TASK_ACK`, `HEARTBEAT`, `TASK_RESULT` with validation; a standard-library HTTP server every worker runs on its own machine (`/heartbeat`, `/task`, `/tasks`) | `shared/protocol.py`, `worker-agents/common/agent_server.py` |

Carried over from Sprint 1 and closed in this sprint: the Master Agent core (S1-05) and wiring `break_down` / `dispatch` into `MasterAgent` (S1-06).

## Model Capability Evaluation Results

Measured with `model_eval/model_eval_zor.py` on Oct 10–11, 2026 (scores 0–100).

| Model | Coding | Reasoning | Context | Avg. time per call (s) | Tokens/s |
| --- | --- | --- | --- | --- | --- |
| qwen2.5-coder:7b | 79 | 73 | 73 | 18.6 | 14.0 |
| gemma3:4b | 76 | 73 | 73 | 10.8 | 27.6 |
| qwen2.5:7b | 72 | 77 | 73 | 13.3 | 17.4 |
| qwen3.5:4b (thinking off) | 57 | 83 | 80 | 23.4 | 19.1 |
| llama3.2:3b | 57 | 77 | 60 | 6.5 | 38.8 |

The first, easier test version gave every model the same score (a ceiling effect), so a harder version with partial credit and trap answers was written; it separates the models clearly. qwen2.5-coder:7b is the strongest coder, qwen3.5:4b leads in reasoning and context, and gemma3:4b is the best balance for machines with 4 GB of VRAM.

Speed figures were measured on a fanless laptop over a long session and include thermal throttling; they are relative, not absolute.

### Agent → Model Assignment

| Agent | Category | Model |
| --- | --- | --- |
| `agent_mahmut` | master | qwen3.5:4b (thinking off) |
| `agent_melisa` | frontend | qwen2.5-coder:7b |
| `agent_merve` | backend | gemma3:4b |
| `agent_esra` | database | qwen2.5-coder:7b |
| `agent_okan` | testing | gemma3:4b |

The assignment follows each member's hardware (machines with 4 GB of VRAM cannot run 7B models) and the measured scores.

## How to Run the Demo

```bash
# 1) Database (once)
cd worker-agents/database-agent/db
python3 init_db.py && python3 seed_agents.py && python3 import_model_scores.py
cd ../../..

# 2) Start the four worker agents (separate terminal)
python3 worker-agents/run_local_agents.py

# 3) Dashboard (separate terminal): http://localhost:8000/index.html
python3 requirements-service/server.py

# 4) Split a requirement and distribute it to the agents
python3 master-agent/main.py --mock --dispatch http "Online library system: members can search and borrow books"
```

Expected output: four rows (`frontend → agent_melisa`, `backend → agent_merve`, `database → agent_esra`, `testing → agent_okan`), all `sent`, and all four agents shown as `busy` on the dashboard. Running the command again while the agents are busy records the tasks as `failed` with the reason "no suitable candidate", which is the intended S2-04 behaviour.

Card-by-card explanations: [`docs/sprint-2-implementation.md`](../sprint-2-implementation.md).

## Testing

| Area | Test file(s) |
| --- | --- |
| Capability schema, migrations, score import | `test_agent_capabilities.py`, `test_capability_migration.py`, `test_agent_role_migration.py`, `test_model_score_import.py` |
| Task classification | `test_task_breakdown.py` |
| Agent selection | `test_agent_selector.py`, `test_distribution.py` (weights) |
| Distribution end to end (real agent servers + SQLite) | `test_distribution.py`, `test_agent_client.py` |
| Status monitoring | `test_agent_status.py` |
| Protocol and agent server | `test_protocol.py`, `test_agent_server.py` |
| Dashboard API | `test_requirements_service.py` |

Result: `python3 -m pytest -q` → **136 passed, 5 skipped**.

## Team and Contributions

Based on the commit history of this sprint.

| Person | Role | Sprint 2 Contribution |
| --- | --- | --- |
| Esra | Database Agent Dev | S2-01 capability profiles, migrations, role update, score import |
| Okan | Testing Agent Dev | S2-03 task classification with capability weights |
| Mahmut | Master Agent Dev | S2-04 agent selection algorithm and dispatcher integration; S1-05 Master Agent core |
| Merve | Frontend Agent Dev | S2-06 agent status monitoring; S1-06 wiring of `break_down` / `dispatch` |
| Melisa | Master Agent Dev | S2-07 monitoring dashboard with live API; agent role fixes |
| Turgay | Scrum Master | Sprint planning; S2-02 model evaluation; S2-05 distribution and S2-08 protocol (AI-assisted); merging the sprint branches; documentation |

## Retrospective

**What went well**
- Agent selection is now based on measured model scores instead of hard-coded numbers.
- Each part was built behind a small, testable interface, so the pieces could be connected at the end without rewriting them.
- The test suite grew from 89 to 136 tests, including end-to-end tests that start real agent servers.

**What did not go well**
- S2-04, S2-07 and the S1-06 wiring were finished on separate branches but not merged into `main` until the end of the sprint, so integration problems were only visible late.
- S2-05 and S2-08 were not started by their planned date and were completed at the end of the sprint.

**Actions for Sprint 3**
- Open a pull request as soon as a card's tests pass, and merge it within two days.
- Mid-sprint check: every card has a branch with at least one commit by the end of the first week.
- Every member runs their own agent over Tailscale before starting Sprint 3 work (setup guide prepared).

## Known Limitations

- Agents accept and queue tasks but do not yet execute them with their LLM; that is the core of Sprint 3. As a result an agent stays `busy` until it is restarted or its queue is cleared.
- Agents currently run on one machine for the demo. Running each agent on its own member's machine over Tailscale is configured through `AGENT_ENDPOINTS` in `shared/config.py`.
- The Redis task queue in the original architecture was replaced by direct HTTP calls with a small queue on each agent; `docs/architecture.md` is updated accordingly.

## Plan for Sprint 3 — Distributed Development

| Card | Title |
| --- | --- |
| S3-01 | Frontend Agent task execution |
| S3-02 | Backend Agent task execution |
| S3-03 | Database Agent task execution |
| S3-04 | Testing Agent task execution |
| S3-05 | Master ↔ Agent communication flow (task results back to the Master) |
| S3-06 | Shared project repository |
| S3-07 | Result collection and task dependency management |

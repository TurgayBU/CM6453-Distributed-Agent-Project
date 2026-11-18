# CM6453 Sprint 3 Report

Nov 18, 2026 · @Turgay

## Sprint 3 Goal and Status

Sprint 3 ("Distributed Development") set out to make the agents **do the work they are given**. In Sprint 2 the Master could choose an agent and send it a task, but the agent only queued it. The official scope was: agents execute programming tasks, communication between master and agents, a shared project repository, result collection, and dependency management between tasks.

Six of the seven cards are complete and merged into `main`; S3-06 (shared project repository) moves to Sprint 4 as part of S4-01. The full test suite passes (**357 passed, 6 skipped**, up from 146 at the start of the sprint; the skipped tests need a running Ollama instance or an OS feature missing on macOS).

The end-to-end chain was demonstrated with all four agent roles. A requirement is split into four tasks, which run in dependency order: database → backend → frontend + testing. Each agent generates its file with its own model, checks it, retries with the reason if the check fails, and sends the result back to the Master. The dashboard follows every step live and shows the generated code.

## End-to-End Flow

```mermaid
flowchart TD
    R[Requirement] --> M["Master: split into tasks<br/>+ add dependencies (S3-07)"]
    M --> D1["database task sent<br/>others wait"]
    D1 --> A1["Database Agent (S3-03)<br/>schema.sql"]
    A1 -->|"TASK_RESULT (S3-05)"| C["Master: save result (S3-07)<br/>send ready tasks with previous outputs"]
    C --> A2["Backend Agent (S3-02)<br/>app.py + ENDPOINTS"]
    A2 -->|TASK_RESULT| C2[Master]
    C2 --> A3["Frontend Agent (S3-01)<br/>index.html"]
    C2 --> A4["Testing Agent (S3-04)<br/>test_app.py"]
    A3 -->|TASK_RESULT| W[(task_results)]
    A4 -->|TASK_RESULT| W
    W --> UI["Dashboard: Yapım card<br/>progress, steps, generated files"]
```

Each agent role has the same small interface (`build_prompt`, `validate`, `run`), and one shared loop (`worker-agents/common/task_runner.py`) runs any of them. If a task fails, the tasks that depend on it are marked failed with the reason, so a build never hangs.

## Completed Work

| Card | Deliverable | Main files |
| --- | --- | --- |
| S3-01 | Frontend Agent: generates a single-file web interface that calls the backend's API. Checks: the HTML parses and every tag is closed; a `<script>` uses `fetch`; at least one backend endpoint is called. The endpoints are read from the backend's `ENDPOINTS` list without running its code. | `worker-agents/frontend-agent/role.py` |
| S3-02 | Backend Agent: generates a standard-library REST API (`http.server` + `sqlite3`) on the database agent's schema. Checks: compiles; no external packages; has a main guard and a request handler; uses the schema's tables; imports cleanly. Finally it **starts the generated server** and calls its GET endpoints, which must answer 200 with JSON. | `worker-agents/backend-agent/role.py`, `worker-agents/common/codegen.py` |
| S3-03 | Database Agent: generates SQLite SQL and runs it in an in-memory database. `schema.sql` is always the final schema, idempotent (`IF NOT EXISTS`) because the backend runs it at every start. Migrations, queries and sample data are kept in separate files. | `worker-agents/database-agent/role.py` |
| S3-04 | Testing Agent: generates `unittest` tests for the backend and runs them against the generated code in a temporary folder. | `worker-agents/testing-agent/role.py` |
| S3-05 | Master ↔ Agent communication: the agent loop takes a queued task, runs the role with the agent's model and posts `TASK_RESULT` to `POST /api/results` (with retries). The Master records it, handles results that arrive before the task is recorded, and fails tasks that time out. | `worker-agents/common/task_runner.py`, `master-agent/result_receiver.py`, `master-agent/control_center.py` |
| S3-07 | Result collection and dependencies: `task_results` and `task_dependencies` tables (with a migration for existing databases). Tasks wait for their dependencies, and ready tasks are sent with the previous outputs in their context. A failure stops its dependents. | `master-agent/task_dependencies.py`, `master-agent/db_writer.py`, `master-agent/distribution.py` |

Also completed in this sprint:

- **Master model:** the Master now uses qwen3.5:4b with thinking turned off (`config.OLLAMA_THINK`), the best reasoning model in the Sprint 2 measurements.
- **Dashboard "Yapım" card:** progress bar, the pipeline with each step's agent, time, attempts and summary or error, and a code viewer for the generated files (copy / download).
- **Distributed run over Tailscale:** `start.py --tailscale`, a **Yerel / Tailscale** switch in the dashboard header, and a card showing each remote agent's status and the command its owner runs. Setup guide: [`docs/tailscale-setup.md`](../tailscale-setup.md).
- **Single-command start:** `python3 start.py` starts the dashboard, the Master and the local agents.

**Not completed:** S3-06 (writing the generated files to `projects/<requirement_id>/` as one runnable project). The files are currently stored in `task_results` and shown in the dashboard. This becomes the first part of S4-01.

## Integration and Review Notes

- **S3-05 + S3-07 (PR #20):**
  - Each branch passed its own tests, but neither called the other: S3-07 held tasks until their dependencies were done, and only S3-05 received the results.
  - With either merged alone, only the database task was ever sent.
  - The two were merged together, connected, and a race was fixed: a fast agent's result for a dependent task arrived before the dispatch was recorded and was rejected with 409.
- **S3-03 review (PR #24):** two problems let the database step report "done" without giving the backend a usable schema.
  - When the model wrote `CREATE TABLE` plus `ALTER TABLE`, only a migration file was saved.
  - A schema without `IF NOT EXISTS` crashed the backend on its second start.
  - Both were fixed before merge, with 5 new tests.
- **PR #16:** closed. It re-implemented S1-06 on an old branch, and that work was already in `main`.
- **Duration fix:** the agents send their run time as `duration_ms`, but the result table only read `duration_seconds`. It is now stored.

## How to Run the Demo

```bash
git pull
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python3 start.py            # dashboard opens at http://localhost:8000
```

1. Enter a requirement, choose **Sahte LLM**, and click **Görevleri dağıt**. The Yapım card fills step by step: database, then backend, then frontend and testing. This tests the messaging only; no code is generated.
2. With Ollama running and the models pulled, choose **Ollama**. Each agent generates its file with its model; the files appear under **Üretilen dosyalar**.
3. To run the agents on the team's computers, click **Tailscale** in the header and have each owner run the command shown in the "Tailscale bağlantısı" card.

Single agents can also be tried without the Master, e.g. `python3 worker-agents/backend-agent/role.py --model gemma3:4b`.

## Testing

| Area | Test file(s) |
| --- | --- |
| Agent roles (fake LLM; real checks, including starting the generated server) | `test_backend_role.py`, `test_frontend_role.py`, `test_database_agent_role.py`, `test_testing_role.py` |
| Agent loop, result delivery and end-to-end over HTTP (real agent servers, dashboard API, SQLite) | `test_communication_flow.py`, `test_control_center.py` |
| Dependencies and result storage | `test_dependency_flow.py`, `test_db_writer_results.py`, `test_task_results_migration.py` |
| Dashboard progress and outputs | `test_progress.py` |
| Tailscale mode and network switch | `test_tailscale_mode.py`, `test_network_mode.py` |

Result: `python3 -m pytest -q` → **357 passed, 6 skipped**.

An additional end-to-end check ran the full chain with the four real roles and fixed model answers. It finished 4/4. The backend received the database's schema, and the frontend received the backend's endpoints.

## Team and Contributions

Based on the pull requests and commit history of this sprint.

| Person | Role | Sprint 3 Contribution |
| --- | --- | --- |
| Melisa | Frontend Agent | S3-01 Frontend Agent task execution (PR #25) |
| Esra | Database Agent | S3-03 Database Agent task execution (PR #24) |
| Okan | Testing Agent | S3-04 Testing Agent task execution (PR #18) |
| İlayda | Communication | S3-05 Master ↔ Agent communication flow (PR #19) |
| Merve | Backend Agent | S3-07 result collection and task dependencies (PR #17) |
| Mahmut | Master Agent | Master model switch to qwen3.5:4b with thinking off (PR #21) |
| Turgay | Scrum Master | Sprint planning and reviews. AI-assisted: S3-02 Backend Agent (PR #15); S3-05/S3-07 integration (PR #20); S3-03 review fixes; dashboard Yapım card (PR #22); Tailscale mode and switch (PRs #23, #26); documentation. |

Five of Turgay's commits appear with the author name `x` in `git log` on GitHub because of a misconfigured working copy. `.mailmap` maps them back to Turgay, so `git log` and `git shortlog` show the correct name.

## Retrospective

**What went well**
- All four agent roles share one interface and one execution loop, so a new role (S4-02 Integration Agent, S4-04 Code Review Agent) only needs a `role.py`.
- **Checks catch real failures.** The first real gemma3:4b backend passed static checks but crashed at startup and served files instead of the API; the backend now starts the generated server before accepting it. The database review found the same kind of silent failure.
- The test suite grew from 146 to 357 tests, including end-to-end tests over HTTP.
- Every card was opened as a pull request and reviewed before merge, as agreed in the Sprint 2 retrospective.

**What did not go well**
- S3-05 and S3-07 were built as separate pieces without an agreed contract between them, so integration needed extra work at the end.
- S3-01 and S3-03 were merged on the last day of the sprint. Until then, a real-model run stopped at the database step, so the full chain could only be tried with fake answers.
- S3-06 was not started.
- Okan's computer has not joined Tailscale yet, so the testing agent still runs on the dashboard computer.

**Actions for Sprint 4**
- For cards that depend on each other, agree on the interface (function names, message fields) in the first two days and write it in the card.
- Mid-sprint demo: every member runs a real-model build with their own agent over Tailscale by the end of week one.
- Start S4-01 (project folder, including the S3-06 work) first, since S4-02, S4-04 and S4-07 build on it.

## Known Limitations

- **No full real-model run yet.** The full chain with real models on all four members' computers has not been run yet; each role has been tested with fake model answers and the backend with gemma3:4b.
- **Generated files stay in the database.** They are not yet written to a project folder (S3-06 → S4-01).
- **Test results are not reported.** The testing agent runs its tests but does not report pass/fail counts (S4-03).
- **Failures are final.** A failed task is not given to another agent (S4-06), and failures are not classified (S4-05).
- **Okan is not on Tailscale.** The testing agent runs on the dashboard computer until his device joins.

## Plan for Sprint 4 — Integration and Quality Assurance

| Card | Title |
| --- | --- |
| S4-01 | Project workspace and code integration |
| S4-02 | Integration Agent |
| S4-03 | Automated testing and test reporting |
| S4-04 | Code Review Agent |
| S4-05 | Error detection and recovery |
| S4-06 | Reassignment of failed tasks |
| S4-07 | Conflict resolution |

# CM6453-Distributed-Agent-Project

CM6453 Software Processes Term Project — Distributed Agent System

A Master Agent takes a software requirement, breaks it into subtasks and sends each subtask over the network to the best-suited local LLM agent (database, backend, frontend, testing), chosen by measured model skills. The agents write the code; a Code Review Agent reviews each step for security holes and missing error handling (sending serious problems back to the author agent), an Integration Agent checks that the pieces fit together, and the result is a runnable project that can be downloaded or published to GitHub.

## 🎬 Demo Videos

Both runs were built live from a requirement document uploaded in the control panel ("Belge yükle"); the plan was made on the university's RAIF DGX Spark (qwen3:30b-a3b) and the parts were written by the team's computers.

| Demo | Requirement document | Video |
|------|----------------------|-------|
| Simple Library Management System (instructor's sample) | [`tests/data/slms_spec.md`](tests/data/slms_spec.md) | [library_system_demo.mp4](https://github.com/TurgayBU/CM6453-Distributed-Agent-Project/releases/download/v1.1/library_system_demo.mp4) |
| Simple Movie Watchlist (similar document, different wording) | [`tests/data/movie_watchlist_spec.md`](tests/data/movie_watchlist_spec.md) | [movie_watchlist_demo.mp4](https://github.com/TurgayBU/CM6453-Distributed-Agent-Project/releases/download/v1.1/movie_watchlist_demo.mp4) |

The videos are attached to the [v1.1 release](https://github.com/TurgayBU/CM6453-Distributed-Agent-Project/releases/tag/v1.1) (GitHub does not keep files over 50 MB in the repository itself).

## 🗓 Sprint Status

| Sprint | Topic | Status | Report |
|--------|-------|--------|--------|
| 1 | Core Infrastructure + Requirements | ✅ Completed | [Sprint 1 Report](docs/sprint-reports/Sprint%201%20Report%20(EN).md) |
| 2 | Agent Management | ✅ Completed | [Sprint 2 Report](docs/sprint-reports/Sprint%202%20Report%20(EN).md) |
| 3 | Distributed Development | ✅ Completed | [Sprint 3 Report](docs/sprint-reports/Sprint%203%20Report%20(EN).md) |
| 4 | Integration + Testing | ✅ Completed | [Sprint 4 Report](docs/sprint-reports/Sprint%204%20Report%20(EN).md) |
| 5 | Final + Demo | ✅ Completed | [Sprint 5 Report](docs/sprint-reports/Sprint%205%20Report%20(EN).md) |

## 🏗 Project Structure

```
CM6453-Distributed-Agent-Project/
├── start.py               # Starts everything with one command (database, agents, dashboard)
├── master-agent/          # Task breakdown, agent selection, distribution, status tracking, team pool
├── worker-agents/
│   ├── common/            # Agent HTTP server, task runner, "Join team" worker (pool_worker.py)
│   ├── run_local_agents.py# Starts the worker agents on one computer (demo)
│   ├── frontend-agent/
│   ├── backend-agent/
│   ├── database-agent/    # SQLite schema, skill scores, migrations
│   ├── testing-agent/
│   ├── integration-agent/ # S4-02: do the files fit together? → integration/report.md
│   └── review-agent/      # S4-04: code review (security, error handling) → review/<step>.md
├── shared/                # Shared models, config, message protocol
├── requirements-service/  # Requirement form + dashboard REST API
├── web/                   # 🌐 Monitoring dashboard
├── model_eval/            # Local LLM skill measurement (S2-02)
├── docs/                  # Architecture, sprint reports, setup guides
└── tests/                 # pytest tests
```

## 🚀 Quick Start

```bash
python3 -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python3 start.py
```

`start.py` brings everything up with a single command and opens the dashboard in the browser (http://localhost:8000):

1. Creates the database if it does not exist (tables, agents, measured model scores) and applies migrations
2. Starts the worker agents on this computer
3. Polls the agents every 2 seconds (heartbeat)

Everything else happens in the dashboard (the UI is in Turkish); there is no need to watch the terminal:

- **Submit a requirement:** type the requirement and press **Görevleri dağıt** (Distribute tasks). The Master splits it into five steps (database → backend → frontend + testing → integration) and shows which agent gets each step, the agent's score and whether it accepted the task.
- **Build progress:** a progress bar and per-step status; each step shows its generated files and its code review status (S4-04), and failures show their type and a hint on what to do (S4-05).
- **Message stream:** every message between the Master and the agents (`TASK_ASSIGN`, `TASK_ACK`, `TASK_RESULT`, `HEARTBEAT`) is shown live.
- **Agent cards:** each agent can be switched **On / Off**; no tasks are sent to an agent that is off.
- **Demo'yu sıfırla** (Reset demo): clears agent queues and task history.
- **Mock LLM / Ollama:** the mock LLM works without Ollama and produces a fixed set of tasks; when Ollama is running the real LLM can be selected (`config.MASTER_MODEL`, default `qwen3.5:9b-q8_0`).

| Option | What it does |
|--------|--------------|
| `--fresh` | Deletes the database and recreates it from scratch |
| `--port 8080` | Opens the dashboard on another port |
| `--host 0.0.0.0` | Makes the dashboard reachable from other team computers (Tailscale) |
| `--ekip` | Starts in team mode (same as the **Ekip** button at the top right): tasks run on teammates' computers that joined with "Ekibe katıl" |
| `--tailscale` | (legacy) Agents run on teammates' computers at fixed addresses (`config.TAILSCALE_ENDPOINTS`); the dashboard listens on `0.0.0.0` and prints the command each agent owner must run |
| `--model qwen2.5-coder:7b` | In local mode every agent uses this Ollama model (no model switching on a single computer). A model that is not installed is replaced by an installed one automatically, with a note in the message stream |
| `--no-browser` | Does not open the browser automatically |

Tests (no Ollama needed): `python3 -m pytest -q`

### Team mode (recommended for distributed runs)

1. Whoever selects **Ekip** at the top right of their dashboard (or runs `python3 start.py --ekip`) becomes the Master of a team. Anyone on the team can be the Master; there should be one at a time.
2. Each teammate runs `python3 start.py` on their own computer and stays in **Yerel** (Local) mode. The **Ekibe katıl** (Join team) card shows their Tailscale IP and device name and lists the open teams found on the Tailscale network ("Açık ekipler"). They pick the team, one of their Ollama models and press **Aktif et** (Activate).
3. Within a few seconds the computer appears in the **Ekip bilgisayarları** (Team computers) card on the Master's dashboard.

**Models (Sprint 5).** Everyone runs `git pull` first: the agents' code (scaffolds, checks, tests) runs on each teammate's own computer, so an old copy builds the old way.

| Computer | Model | Why |
|----------|-------|-----|
| Master (writes the plan) | `ollama pull qwen3.5:9b-q8_0` (~10 GB) | With `qwen3.5:4b` the analysis JSON was often malformed and whole tables were lost; the 9B model wrote a clean plan in one try. Without it the Master falls back to an installed model. Another model: `OLLAMA_MASTER_MODEL=... python3 start.py` |
| Teammates (database, backend, frontend, testing) | `ollama pull qwen2.5-coder:7b` (~5 GB) | The scaffolds, the feedback texts and the contract tests were validated with this model; the join card selects it when it is installed |

On 8 GB of memory only the 7B coder fits; the Master needs 16 GB.

The Master Agent still breaks the requirement down and keeps the dependency order. Each subtask goes to the computer that is **idle at that moment** and whose model best fits the task's skill weights. If no computer is idle, the task waits in a queue. If a computer drops out mid-task, its task moves to another computer, and transient failures (Ollama down, timeout) are retried automatically.

The teammate's computer opens the connection (it polls the Master: "any work for me?"), so no WSL, firewall or `tailscale serve` setup is needed on their side. In WSL, an Ollama running on Windows is found automatically; the address can also be set with the `OLLAMA_HOST` environment variable.

- To try team mode on a single computer: run `python3 ekip_deneme.py` while the Master dashboard is open in team mode. It starts test teammates that run exactly the "Join team" code with this computer's Ollama (`--kisi 2` for two, `--model qwen2.5-coder:7b` to use one model, `--tailscale` to connect through the Tailscale address).
- To try only the backend step: `python3 worker-agents/backend-agent/role.py --model qwen2.5-coder:7b` (prints why each attempt was rejected and how long it took).
- Legacy method with fixed agent addresses: `python3 join.py` (finds the agent from the Tailscale address, checks WSL/Ollama/model/dashboard and starts it; `--kisayol` puts a double-click shortcut on the desktop).
- Setup and troubleshooting: [`docs/tailscale-setup.md`](docs/tailscale-setup.md)

### Build modes: one shot or part by part (Sprint 5)

Next to the LLM choice the dashboard has **Yapım: Tek seferde / Parça parça** (Build: one shot / part by part).

- **Tek seferde**: every agent writes its whole file in one LLM answer (the earlier method, kept for comparison).
- **Parça parça** (default since Sprint 5, `config.BUILD_MODE`): small local models write a short, focused piece much better than a whole file, so the build grows piece by piece:
  1. **Plan and documents:** the Master analyses the requirement in one short, checked answer (tables, fields, operations, business rules); a review call adds anything missing. From this analysis the documents are written **by code**, so they always agree with each other: a shared contract (`docs/00-contract.md`: parts, data, API with ids `E1…`, error texts `H1…`, screen element ids `U1…`) and one document per agent (`01-database.md`, `02-backend.md`, `03-frontend.md`, `04-testing.md`). Every agent receives the contract plus its own document. Only what the requirement asks for is planned; tables that others link to (e.g. books for loans) get an add operation automatically.
  2. **Tables:** the Database Agent creates all tables of the plan once.
  3. **Features:** the Backend, Testing and Frontend agents grow their files one feature at a time. The backend is written **function by function**: the framework (server, routing, JSON parsing, CORS preflight, unknown addresses, one database connection with commit/rollback) is generated from the contract by code, and the model writes only the functions of the current feature (`create_note(conn, data) -> (status, body)`); earlier functions are shown to it only as signatures, like a C header file. The tests are written the same way: the test class, server start/stop, table setup, request helpers and a `create_<record>()` helper per table are generated; the tests that follow directly from the contract (list, order, search, add, details, update, delete, field checks: required, length, type, linked record, unknown id, invalid JSON, unknown address, CORS preflight) are generated by code as well, and the model writes only the tests of the business rules (409, e.g. "a book that is on loan cannot be borrowed again"). With `testing_generated=False` in the context the model writes all tests (for comparison). The page is built the same way: the layout, design (cards, form, buttons, toast messages, dark mode, phone layout, a colour picked from the app name), every API request, the list/add/delete/edit flow and the error messages are generated from the contract by code; the model writes only small display functions per feature (`renderNote(note)` for what a card shows, `readNoteForm()` for reading and checking the form, `renderNoteDetails(note)`). Features that need no function (e.g. delete) make no model call. These functions may not touch `innerHTML`, call the API or use `eval`; they live in their own `<script>`, so a broken one cannot take the page down and the default card view is used instead. Fix rounds (code review, S4-07) keep the framework and rewrite only the functions or test methods. The new code is checked immediately: it is compiled and started, every endpoint is tried and the tests are run. The earlier features must still be there. A feature that fails is fixed on its own without touching the working code; if it still fails, the last working file is kept and the feature is reported as a known issue.

In the one-shot build, fix rounds (code review, S4-07) work on the existing file in one shot. If the plan cannot be made, the build falls back to one shot. **Planning on the university DGX (optional).** Two ways, depending on what the facility allows.

*Live, over an SSH tunnel (preferred).* The DGX's Ollama is reachable only inside the facility, so forward it to a local port and point the Master at it. The coding agents keep using this computer's Ollama, so the plan is made on the DGX and the code here:

```bash
ssh -N -L 11500:document-ai-ollama:11434 <user>@<raif-host>     # leave it running
python3 tam_deneme.py --parca --master qwen3:30b-a3b --master-url http://localhost:11500 \
  --gereksinim "<requirement>"
```

`OLLAMA_MASTER_HOST=http://localhost:11500 python3 start.py` does the same for the dashboard.

*As a GPU job (no tunnel needed).* The plan is the one step where a bigger model clearly helps, and it is a single model call, so it fits a batch GPU job. Beykoz University's RAIF facility runs Ollama centrally on a DGX Spark (`qwen3:8b`, `qwen3:30b-a3b`), reachable from a GPU job at `http://document-ai-ollama:11434`:

```bash
python3 raif_hazirla.py "<requirement>"        # writes raif_plan_job.py
# upload it to RAIF > Project Files > workspace, run it from the Jobs page,
# then download /outputs/analiz.json
python3 tam_deneme.py --parca --analiz analiz.json --gereksinim "<the same requirement>"
```

The job only calls the central Ollama; it installs nothing and does not touch the shared model store. Everything after the plan (documents, database, backend, frontend, tests) runs as usual. Without `--analiz` the Master plans with its own model, so this is never required.

Try it from the command line with `python3 tam_deneme.py --parca` (`--model` for the coding model, `--master` for the planning model). Compare Master models with `python3 model_eval/master_plan_eval.py --model qwen3.5:4b --model qwen2.5-coder:7b` (4 requirements, scored against expected answers, a few minutes).

Ollama is called with a context length of `OLLAMA_NUM_CTX` (default 16384; `export OLLAMA_NUM_CTX=8192` on low memory). Ollama's own default (2048–4096) silently cuts off the beginning of long prompts.

### Generated project and GitHub

As results arrive, the generated files are written to `projects/<requirement-id>/` (ignored by git): `plan.md` (part-by-part builds), `database/schema.sql`, `backend/app.py`, `frontend/index.html`, `testing/test_app.py`, `integration/report.md`, `review/<step>.md`, a `README.md` and a `run.py` that starts the application. In the build card:

- **Projeyi indir (.zip)** (Download project): the whole folder.
- **GitHub ile giriş yap → GitHub'a gönder** (Sign in with GitHub → Push to GitHub): the project goes as a single commit to a **new** `cm6453-…` repository in the signed-in user's own account. Pushing the same build again adds a new commit to the same repository.
  - Sign-in uses GitHub's device flow: the dashboard shows a code that is entered at `github.com/login/device`. Scope: `public_repo`.
  - The token stays only in the memory of the computer running the dashboard and expires after 8 hours. With "Remember me" it is saved to `~/.cm6453/github.json` (readable only by the user).
  - The user's existing repositories are never written to: only repositories created and recorded by the dashboard are used; on a name clash `-2`, `-3` is appended.
  - The GitHub endpoints can only be used from the computer running the dashboard and from the dashboard's own page (not from another computer on Tailscale or from another website).
  - The OAuth app's Client ID is in `shared/config.py` → `GITHUB_CLIENT_ID` (it is not a secret; no client secret is used).

## 📐 Architecture

```
User → Master Agent → (task breakdown, agent selection) → HTTP → Worker Agents
              │                                                  │
              └────── SQLite (tasks, routing, results, agent status) ◀── heartbeat / TASK_RESULT
                                                                 │
                         projects/<id>/ ◀── generated files + integration report → .zip / GitHub
```

- Details: [`docs/architecture.md`](docs/architecture.md)
- Database ER diagram: [`docs/database-er-diagram.md`](docs/database-er-diagram.md)
- Sprint 2 card-by-card walkthrough and demo: [`docs/sprint-2-implementation.md`](docs/sprint-2-implementation.md)
- Connecting team computers with Tailscale: [`docs/tailscale-setup.md`](docs/tailscale-setup.md)

## 🧩 Components

| Folder | What it does | Details |
|--------|--------------|---------|
| `master-agent/` | Receives the requirement, breaks it down, selects agents, dispatches tasks, records results, handles failures and the team pool | [README](master-agent/README.md) |
| `worker-agents/` | Agent server and agent roles (database, backend, frontend, testing, integration, review) | [README](worker-agents/README.md) |
| `worker-agents/database-agent/` | SQLite schema, skill profiles, migrations | [README](worker-agents/database-agent/README.md) |
| `shared/` | `models.py`, `config.py`, `protocol.py` | [README](shared/README.md) |
| `requirements-service/` | Requirement → prompt pipeline, dashboard API | [README](requirements-service/README.md) |
| `web/` | Monitoring dashboard | [README](web/README.md) |
| `model_eval/` | Model skill tests | [README](model_eval/README.md) |
| `tests/` | Test infrastructure | [README](tests/README.md) |

## 📄 License

MIT License

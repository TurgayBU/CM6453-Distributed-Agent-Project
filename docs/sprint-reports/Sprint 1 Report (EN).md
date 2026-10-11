# CM6453 Sprint 1 Report

Oct 11, 2026 · @Turgay

## Sprint 1 Goal and Status

Sprint 1's goal was to build the core skeleton of the distributed multi-agent software development platform: the Master Agent's task intake/dispatch flow, the project structure for the Worker Agents (frontend, backend, database, testing, integration), the shared data models, and the test/reporting infrastructure.

By the end of Sprint 1 this core skeleton was complete, and the team moved on to Sprint 2 (agent capability profiles, model evaluation, task classification, agent selection algorithm).

## Completed Work

1. **Master Agent core** — `main.py`, `dispatcher.py`, `task_breakdown.py`, `llm_client.py`, `db_writer.py`, `prompts.py`: built the flow for receiving a task, breaking it into subtasks, calling the LLM, and writing results to the database.
2. **Worker Agent skeletons** — created the project folder structure and starter code for the frontend, backend, database, testing, and integration agents under `worker-agents/`.
3. **Shared layer** — defined the common data models and settings all agents use via `shared/models.py` and `shared/config.py`.
4. **Database schema** — created the base tables for agent/task records via `database-agent/db/schema.sql` and `init_db.py`.
5. **Web UI draft** — built a starter status-viewing interface (with mock data) under `web/`.
6. **Requirements service** — built a simple service providing task requirements via `requirements-service/server.py`.
7. **Test infrastructure** — wrote the first unit tests for the master agent and overall flow under `tests/`.
8. **Hardware/model inventory (S1-07)** — determined which local LLM model each team member should install based on their hardware, and turned it into a report; this directly fed Sprint 2's model evaluation cards.
9. **Documentation** — wrote the first description of the system architecture in `docs/architecture.md`.
10. **Remote work infrastructure** — since the team works from different locations, a Tailscale-based setup to act as if on a local network was planned.

## Architecture Overview

&#91;embedded content: architecture overview: Master Agent + 5 Worker Agents + shared layer\]

The Master Agent receives an incoming task, breaks it into subtasks, and routes it to the appropriate Worker Agent. All agents share common data models and settings via `shared/models.py` and `shared/config.py`; the Database Agent persists results, and the Web UI displays overall status.

## Team and Roles

| Person | Role | Sprint 1 Contribution |
| --- | --- | --- |
| Mahmut | Master Agent Dev | Master Agent core (dispatcher, task\_breakdown, llm\_client) |
| Melisa | Master Agent Dev | Master Agent core (dispatcher, task\_breakdown, llm\_client) |
| Esra | Database Agent Dev | Database schema and database-agent structure |
| Okan | Testing Agent Dev | Test infrastructure (tests/) |
| Merve | Frontend Agent Dev | Web UI draft |
| Turgay | Scrum Master | Sprint planning, S1-07 hardware/model inventory report, overall coordination |

## Conclusion and Transition to Sprint 2

By the end of Sprint 1, the system's core skeleton — the Master Agent flow, the project structure of the 5 Worker Agents, the shared data layer, the database schema, the Web UI draft, and the first tests — is in place. A Tailscale-based remote-work setup was planned so the team can work from different locations.

Building on this foundation, Sprint 2 focuses on: agent capability profiles, model evaluation (local LLM testing), task classification, the agent selection algorithm, real task distribution, and agent status monitoring. The model/hardware inventory work started in Sprint 1 fed directly into Sprint 2's model evaluation cards.

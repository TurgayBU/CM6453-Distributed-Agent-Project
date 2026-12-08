# CM6453 Sprint 4 Report

Nov 27, 2026 · @Turgay

## Sprint 4 Goal and Status

Sprint 4 ("Integration + Testing") set out to turn the agents' separate files into **one project that is checked as a whole**. The scope was the project workspace, an Integration Agent, automated testing with reporting, a Code Review Agent, error detection and recovery, reassignment of failed tasks, and conflict resolution.

All seven cards are complete and merged into `main`. Team mode (computers join the Master from the dashboard) was added alongside and covers the reassignment of tasks from a computer that drops out. The second half of the sprint was spent running **full builds with real models** and fixing what they exposed. The full test suite passes (**573 passed, 6 skipped**, up from 357 at the start of the sprint).

## End-to-End Flow

```mermaid
flowchart TD
    R[Requirement] --> M["Master: split into tasks<br/>+ dependencies"]
    M --> DB["Database Agent"] --> RV1{"Code Review<br/>(S4-04)"}
    RV1 -->|serious problem| DB
    RV1 --> BE["Backend Agent"] --> RV2{"Code Review"}
    RV2 -->|serious problem| BE
    RV2 --> FE["Frontend Agent"] --> RV3{Review}
    RV2 --> TE["Testing Agent<br/>runs the tests (S4-03)"] --> RV4{Review}
    RV3 --> IN["Integration Agent (S4-02)<br/>static + runtime checks"]
    RV4 --> IN
    IN -->|mismatch| CR["Conflict resolution (S4-07)<br/>revision task to the responsible agent"]
    CR --> IN
    IN --> P["projects/&lt;id&gt;/ (S4-01)<br/>README, run.py, .zip, GitHub"]
    F["Failure types + retries (S4-05)"] -.-> DB & BE & FE & TE
```

## Completed Work

| Card | Deliverable | Main files |
| --- | --- | --- |
| S4-01 | Project workspace (includes S3-06): after every result the files are written to `projects/<id>/` with a `README.md` and a `run.py` that starts the backend and opens the page. Download as `.zip` from the dashboard, or publish to the user's own GitHub account (device-flow login, public repository). | `master-agent/project_writer.py`, `master-agent/github_publisher.py` |
| S4-02 | Integration Agent: a fifth step that checks the files fit together. Static checks (frontend calls ↔ backend `ENDPOINTS`, tables used by the backend ↔ `schema.sql`, `API_BASE` ↔ backend port) and runtime checks (the backend starts and answers its GET endpoints, the generated tests pass against it). Writes `integration/report.md`. | `worker-agents/integration-agent/role.py` |
| S4-03 | Automated testing and reporting: unittest output is parsed into tests run / passed / failed and failing test names; a broken test file (agent retries) is separated from a backend failure (reported). The dashboard shows "N/M tests passed" and can re-run the saved tests without the LLM. | `worker-agents/testing-agent/role.py`, `unittest_report.py` |
| S4-04 | Code Review Agent: every code step is reviewed before its dependents run. Rules decide what is serious (SQL injection, `eval`, hardcoded secrets, missing error handling), so the send-back decision is repeatable; the model only adds comments. A step goes back to its author at most twice. | `worker-agents/review-agent/role.py` |
| S4-05 | Error detection and recovery: failures are classified (`llm_unreachable`, `model_missing`, `validation_failed`, `timeout`, `agent_offline`, `role_error`); an agent that stops answering heartbeats while holding a task is caught at once; transient errors are retried on the same agent with backoff (10, 20, 40 s). The dashboard shows the failure type and a hint, e.g. `ollama pull <model>`. | `master-agent/failure_types.py`, `failure_tracking.py`, `retry.py` |
| S4-06 | Reassignment of failed tasks: in team mode a task whose computer drops out moves to another idle computer; transient failures are retried (S4-05). | `master-agent/team_pool.py` |
| S4-07 | Conflict resolution: endpoint/method, table/column, file path, port and test conflicts are detected; a revision task goes to the responsible agent with the conflict, and integration is re-run. Resolved and unresolved conflicts are stored and shown. | `master-agent/conflict_resolution.py` |

Also completed in this sprint:

- **Team mode:** whoever selects **Ekip** in the dashboard becomes the Master; teammates press **Ekibe katıl** in their own dashboard, pick an Ollama model and are listed under "Ekip bilgisayarları". Each task goes to the computer that is idle at that moment and whose model fits the task best (among equally good ones, the faster one). No fixed ports, firewall or `tailscale serve` needed. `ekip_deneme.py` tries it on one computer.
- **Ollama address:** `OLLAMA_HOST`, and an Ollama running on Windows is found from WSL.
- **README in English**, Sprint 3 report.

## Real-Model Runs and the Fixes They Led To

Until mid-sprint every card had been tested with fake model answers. From Nov 26 the whole chain was run with real models (`tam_deneme.py`: one command starts the dashboard, a team and a build, waits and writes a report). Each run exposed problems that no unit test had covered. Each fix below came with a test that reproduces the failure.

| Run / finding | Cause | Fix (PR) |
| --- | --- | --- |
| Master's model showed 60 points in the dashboard | the measured name had a `(no-think)` suffix and did not match | scores matched; agents also run with thinking off (#43) |
| Backend rejected in a market requirement | the prompt's `/api/<table>` template was copied literally | prompt and feedback fixed; dashboard title variable clash (S4-04) fixed (#44) |
| Review loop in a library build | the scaffold itself had `/api/<table>` and `json.loads` without `try`; the review sent it back every time | scaffold fixed; the backend agent runs the review rules on itself before sending; the team pool prefers the faster of equally good computers (#46) |
| Backend accepted with broken endpoints | `GET /api/x/<id>` returned a list; `PUT` with a missing field crashed | the smoke test creates one record and sends a request with a missing field (#48) |
| First full run: five problems | missing endpoint not reported, wrong agent held responsible for a conflict, fix used the wrong model, broken test file counted as backend failure, 409 not expected | S4-07 responsibility rule and S4-03 classification extended (#50) |
| Second full run: testing failed 3 times | the generated test never stopped its server | test server scaffold and a pre-check (#51) |
| Third full run: backend failed 3 times (`GET /api/members` 404) | each retry started from nothing | the previous code is given back to the model; if only an endpoint's behaviour is wrong on the last try the build continues and reports it (#52) |
| Integration reported "missing table" | an endpoint description was taken for SQL | SQL detection fixed; agent LLM timeout 600 s (#53) |
| Fourth full run | a backend whose handler crashed was sent as a "known issue"; S4-07 lost `previous_agent` | an unanswered request is a hard failure; `previous_agent` kept; run limit 75 min (#54) |
| Short run: 0/3 tests | the test runner did not create the tables (not the backend's fault) | runners and scaffold create the tables (#55) |
| Short run: 2 tests returned `None` | the model called one test method from another | rejected before the tests run, with feedback (#56) |

The pattern of this table is the main lesson of the sprint: **every real run found a new failure that the checks allowed through**. The checks were tightened each time, but a full run still took about 75 minutes on a laptop and the generated page often did not work in a browser. This led to the Sprint 5 change in how the code is generated.

## How to Run the Demo

```bash
git pull
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python3 start.py                     # dashboard at http://localhost:8000
python3 tam_deneme.py --kisi 1       # one-command real-model build with a report
```

## Testing

| Area | Test file(s) |
| --- | --- |
| Project folder, zip, GitHub | `test_project_github.py` |
| Integration Agent and pipeline | `test_integration_role.py`, `test_integration_pipeline.py` |
| Test reporting | `test_testing_role.py` |
| Code review | `test_review_role.py`, `test_review_pipeline.py` |
| Failures and retries | `test_failure_types.py`, `test_retry.py`, `test_failure_retry.py` |
| Conflict resolution | `test_integration_pipeline.py`, `test_integration_role.py` |
| Team mode | `test_team_pool.py`, `test_join.py`, `test_network_mode.py` |

Result: `python3 -m pytest -q` → **573 passed, 6 skipped**.

## Team and Contributions

Based on the pull requests and commit history of this sprint.

| Person | Role | Sprint 4 Contribution |
| --- | --- | --- |
| İlayda | Integration | S4-02 Integration Agent (PR #31) |
| Okan | Testing Agent | S4-03 Automated testing and test reporting (PR #42) |
| Melisa | Frontend / Review | S4-04 Code Review Agent (PR #38) |
| Merve | Backend Agent | S4-05 Error detection and recovery (PR #30) |
| Esra | Database Agent | S4-07 Conflict detection and resolution (PR #39) |
| Mahmut | Master Agent | No merged pull request in this sprint |
| Turgay | Scrum Master | Sprint planning and reviews. AI-assisted: S4-01 project folder and GitHub (PR #28); team mode and join flow (PRs #32–#36, #40, #41, #45); merging and integrating the cards (#30, #31, #38, #39, #42); the real-model runs and their fixes (#43–#56); `tam_deneme.py`. |

## Retrospective

**What went well**
- All seven cards were delivered as pull requests and reviewed before merge.
- Team mode removed the setup work (ports, firewall, `tailscale serve`) that had kept members from joining in Sprint 3.
- The real-model runs turned unknown failures into concrete, tested fixes.

**What did not go well**
- Several cards were tested only with fake model answers (S4-03 and S4-07 say so in their pull requests); their real behaviour was first seen in the full runs.
- The team could not run a full build together; the real-model runs were done on one laptop.
- A full build took about 75 minutes and the generated page often failed in the browser. Each run found a new problem, so stricter checks alone were not converging.

**Actions for Sprint 5**
- Change how the small models write code: smaller pieces, more of the code generated from the plan.
- Measure every run (time, model calls, tokens) so changes can be compared.
- Keep each real run under 20 minutes with a 10-minute pause, so the laptop does not overheat.

## Known Limitations at the End of Sprint 4

- A full real-model build takes about 75 minutes on a laptop.
- The generated page often fails in a browser (CORS preflight, `204` with a body, crashes on unknown paths).
- Each agent writes its whole file in one model answer; a small model loses track of the plan in long files.

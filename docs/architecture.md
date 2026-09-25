# Architecture Design

## Overall Structure

```mermaid
flowchart TD
    U[User] -->|requirement| M[Master Agent]
    M -->|task decomposition| Q[Task Queue - Redis]
    Q -->|task retrieval| W[Worker Agents]
    W <-->|communication| C[Center]
```

## Components

### Master Agent

- Analyzes the user requirement
- Breaks it down into subtasks
- Evaluates agent skills
- Assigns tasks to appropriate agents

### Worker Agents

- Frontend Agent: Web interface
- Backend Agent: API and business logic
- Database Agent: Database operations
- Testing Agent: Test automation
- Integration Agent: Code integration

### Task Queue

- Redis-based
- Agents retrieve tasks when available
- Re-queued after timeout

## Communication Protocol

- HTTP REST API
- Over Tailscale virtual network
- Status tracking via heartbeat mechanism

## Sprint Plan

| Sprint | Topic | Duration |
|--------|------|------|
| 1 | Foundation + Requirements | 2 weeks |
| 2 | Agent Management | 2 weeks |
| 3 | Distributed Development | 2 weeks |
| 4 | Integration + Testing | 2 weeks |
| 5 | Final + Demo | 2 weeks |

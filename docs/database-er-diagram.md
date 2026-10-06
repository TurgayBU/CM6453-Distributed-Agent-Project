# Sprint 1 Database ER Diagram

The Sprint 1 database stores the requirement received by the Master Agent,
the generated subtasks, available agents, and task routing information.

```mermaid
erDiagram
    REQUIREMENTS ||--o{ TASKS : contains
    TASKS ||--o{ TASK_ROUTING : routed_through
    AGENTS ||--o{ TASK_ROUTING : receives

    REQUIREMENTS {
        integer id PK
        text requirement_text
        timestamp created_at
    }

    AGENTS {
        integer id PK
        text agent_name
        text category
        text status
        text model_name
    }

    TASKS {
        integer id PK
        text task_id
        integer requirement_id FK
        text category
        text title
        text description
        text requirements_json
        integer priority
        text status
        timestamp created_at
    }

    TASK_ROUTING {
        integer id PK
        integer task_id FK
        integer agent_id FK
        text payload
        text dispatch_status
        timestamp sent_at
        text error_message
    }
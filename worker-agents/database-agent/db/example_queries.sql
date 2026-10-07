-- Example queries for Sprint 1 database

-- 1. List all requirements
SELECT *
FROM requirements
ORDER BY created_at DESC;

-- 2. List all registered agents
SELECT id, agent_name, category, status, model_name
FROM agents;

-- 3. List tasks with their original requirement
SELECT
    t.task_id,
    t.category,
    t.title,
    t.status,
    r.requirement_text
FROM tasks AS t
JOIN requirements AS r
    ON t.requirement_id = r.id;

-- 4. Show task routing information
SELECT
    t.task_id,
    t.title,
    a.agent_name,
    tr.dispatch_status,
    tr.sent_at,
    tr.error_message
FROM task_routing AS tr
JOIN tasks AS t
    ON tr.task_id = t.id
JOIN agents AS a
    ON tr.agent_id = a.id;

-- 5. Show failed dispatches
SELECT
    t.task_id,
    a.agent_name,
    tr.error_message
FROM task_routing AS tr
JOIN tasks AS t
    ON tr.task_id = t.id
JOIN agents AS a
    ON tr.agent_id = a.id
WHERE tr.dispatch_status = 'failed';
from datetime import datetime, timezone


def save_capabilities(
    conn,
    agent_name,
    coding_score,
    reasoning_score,
    context_score,
    model_name=None,
    evaluated_at=None,
):
    """Save or update evaluated capabilities for an existing agent."""

    scores = {
        "coding_score": coding_score,
        "reasoning_score": reasoning_score,
        "context_score": context_score,
    }

    for name, value in scores.items():
        if type(value) is not int or not 0 <= value <= 100:
            raise ValueError(
                f"{name} must be an integer between 0 and 100."
            )

    agent = conn.execute(
        "SELECT id FROM agents WHERE agent_name = ?",
        (agent_name,),
    ).fetchone()

    if agent is None:
        raise ValueError(f"Agent not found: {agent_name}")

    if evaluated_at is None:
        evaluated_at = datetime.now(timezone.utc).isoformat()

    with conn:
        conn.execute(
            """
            UPDATE agents
            SET coding_score = ?,
                reasoning_score = ?,
                context_score = ?,
                model_name = COALESCE(?, model_name),
                evaluated_at = ?
            WHERE id = ?
            """,
            (
                coding_score,
                reasoning_score,
                context_score,
                model_name,
                evaluated_at,
                agent[0],
            ),
        )

    return agent[0]


def get_capabilities(conn, agent_name):
    """Retrieve capability scores for an agent."""

    conn.row_factory = __import__("sqlite3").Row

    row = conn.execute(
        """
        SELECT id, agent_name, category, model_name,
               coding_score, reasoning_score,
               context_score, evaluated_at
        FROM agents
        WHERE agent_name = ?
        """,
        (agent_name,),
    ).fetchone()

    return dict(row) if row else None


def list_capabilities(conn):
    """Retrieve capability profiles for all agents."""

    conn.row_factory = __import__("sqlite3").Row

    rows = conn.execute(
        """
        SELECT id, agent_name, category, model_name,
               coding_score, reasoning_score,
               context_score, evaluated_at
        FROM agents
        ORDER BY id
        """
    ).fetchall()

    return [dict(row) for row in rows]
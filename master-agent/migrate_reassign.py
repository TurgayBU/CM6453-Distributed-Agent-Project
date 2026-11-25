"""S4-06: task_routing tablosuna reassigned_from_agent_id ve attempt_kind sütunları ekler.
Tablo yoksa ya da sütunlar varsa dokunmaz (tekrar çalıştırılabilir)."""


def _columns(conn, table):
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def add_reassign_columns(conn):
    cols = _columns(conn, "task_routing")
    if cols:
        if "reassigned_from_agent_id" not in cols:
            conn.execute("ALTER TABLE task_routing ADD COLUMN reassigned_from_agent_id INTEGER")
        if "attempt_kind" not in cols:
            conn.execute("ALTER TABLE task_routing ADD COLUMN attempt_kind TEXT DEFAULT 'initial'")
    conn.commit()

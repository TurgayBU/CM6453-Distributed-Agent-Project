"""S4-05: task_routing ve task_results tablolarına failure_type sütunu ekler.
Sütun zaten varsa dokunmaz (tekrar çalıştırılabilir)."""


def _has_column(conn, table, column):
    return any(r[1] == column for r in conn.execute(f"PRAGMA table_info({table})"))


def add_failure_type(conn):
    for table in ("task_routing", "task_results"):
        if not _has_column(conn, table, "failure_type"):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN failure_type TEXT")
    conn.commit()
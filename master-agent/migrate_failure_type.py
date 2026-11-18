"""S4-05: task_routing ve task_results tablolarına failure_type sütunu ekler.
Tablo yoksa ya da sütun varsa dokunmaz (tekrar çalıştırılabilir)."""


def _columns(conn, table):
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def add_failure_type(conn):
    for table in ("task_routing", "task_results"):
        cols = _columns(conn, table)
        if cols and "failure_type" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN failure_type TEXT")
    # Yeniden denemenin zamanı (failure_tracking.schedule_retry)
    cols = _columns(conn, "task_routing")
    if cols and "retry_at" not in cols:
        conn.execute("ALTER TABLE task_routing ADD COLUMN retry_at TIMESTAMP")
    conn.commit()
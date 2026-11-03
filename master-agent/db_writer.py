import json
from datetime import datetime


class DBWriteError(Exception):
    """Veritabanına kayıt sırasında oluşan hatalar."""


def _agent_id(conn, agent_name, category):
    """Ajanı ada göre bul, yoksa kategoriye göre bul, o da yoksa ekle."""
    if agent_name:
        row = conn.execute(
            "SELECT id FROM agents WHERE agent_name = ?", (agent_name,)
        ).fetchone()
        if row is not None:
            return row[0]
    row = conn.execute(
        "SELECT id FROM agents WHERE category = ? ORDER BY id LIMIT 1",
        (category,),
    ).fetchone()
    if row is None:
        name_to_insert = agent_name or f"unassigned-{category}"
        cur = conn.execute(
            "INSERT INTO agents (agent_name, category) VALUES (?, ?)",
            (name_to_insert, category),
        )
        return cur.lastrowid
    return row[0]


def save_run(conn, requirement_text, tasks, routes):
    """Bir çalıştırmanın tamamını kaydeder.
    tasks  : break_down() çıktısı (title, description, priority)
    routes : dispatch() çıktısı (aynı sırada)
    Döndürür: requirement id"""
    if len(tasks) != len(routes):
        raise DBWriteError("tasks ve routes sayısı farklı.")
    try:
        cur = conn.execute(
            "INSERT INTO requirements (requirement_text) VALUES (?)",
            (requirement_text,),
        )
        requirement_id = cur.lastrowid

        for t, r in zip(tasks, routes):
            task = r["task"]
            cur = conn.execute(
                """INSERT INTO tasks
                   (task_id, requirement_id, category, title, description,
                    requirements_json, priority, status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    task.task_id,
                    requirement_id,
                    task.task_type,
                    t.get("title", ""),
                    t.get("description", ""),
                    json.dumps(task.requirements, ensure_ascii=False),
                    t.get("priority") or 0,
                    task.status,
                ),
            )
            tasks_row_id = cur.lastrowid

            sent_at = (
                datetime.now().isoformat(timespec="seconds")
                if r["send_status"] == "sent"
                else None
            )
            conn.execute(
                """INSERT INTO task_routing
                   (task_id, agent_id, payload, dispatch_status,
                    sent_at, error_message)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    tasks_row_id,
                    _agent_id(conn, r["target_agent"], task.task_type),
                    json.dumps(r["payload"], ensure_ascii=False),
                    r["send_status"],
                    sent_at,
                    r["error"],
                ),
            )
        conn.commit()
        return requirement_id
    except Exception:
        conn.rollback()
        raise


def save_result(conn, task_uuid, agent_name, model_name, status,
                output=None, error=None):
    """S3-07: Bir görevin sonucunu kaydeder ve görev durumunu günceller.
    task_uuid : tasks.task_id (uuid metni)
    status    : 'done' veya 'failed'
    Döndürür: task_results satır id'si"""
    if status not in ("done", "failed"):
        raise DBWriteError(f"Geçersiz sonuç durumu: {status!r}")
    try:
        row = conn.execute(
            "SELECT id, category FROM tasks WHERE task_id = ?", (task_uuid,)
        ).fetchone()
        if row is None:
            raise DBWriteError(f"Görev bulunamadı: {task_uuid}")
        tasks_row_id, category = row[0], row[1]

        cur = conn.execute(
            """INSERT INTO task_results
               (task_id, agent_id, model_name, result_status,
                output, error_message)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                tasks_row_id,
                _agent_id(conn, agent_name, category),
                model_name,
                status,
                output,
                error,
            ),
        )
        conn.execute(
            "UPDATE tasks SET status = ? WHERE id = ?", (status, tasks_row_id)
        )
        conn.commit()
        return cur.lastrowid
    except Exception:
        conn.rollback()
        raise
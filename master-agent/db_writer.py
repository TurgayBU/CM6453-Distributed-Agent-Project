import json
import sys
from datetime import datetime
from pathlib import Path

# shared/ klasörünü import edebilmek için repo kökünü yola ekle
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from shared.protocol import TASK_RESULT, validate_message  # noqa: E402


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
        row_by_category = {}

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
            row_by_category[t.get("category", task.task_type)] = tasks_row_id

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

        # S3-07: görev bağımlılıkları (kategori adları -> bu çalıştırmadaki satır id'leri)
        for t in tasks:
            child = row_by_category.get(t.get("category"))
            for dep in t.get("depends_on") or []:
                parent = row_by_category.get(dep)
                if child is None or parent is None:
                    raise DBWriteError(f"Bilinmeyen bağımlılık: {t.get('category')} -> {dep}")
                conn.execute(
                    "INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (?, ?)",
                    (child, parent),
                )
        # Gönderilemeyen görevi bekleyenler sonsuza kadar beklemesin
        for row_id in row_by_category.values():
            st = conn.execute("SELECT status FROM tasks WHERE id = ?", (row_id,)).fetchone()[0]
            if st == "failed":
                _fail_dependents(conn, row_id)
        conn.commit()
        return requirement_id
    except Exception:
        conn.rollback()
        raise


def _fail_dependents(conn, task_row_id):
    """S3-07: Başarısız görevi bekleyen (pending) görevleri zincirleme 'failed' yapar.
    Hata mesajında doğrudan bağımlı olduğu görevin kategorisi yazar.
    Döndürür: başarısız sayılan görevlerin task_id (uuid) listesi."""
    failed = []
    stack = [task_row_id]
    while stack:
        parent = stack.pop()
        parent_cat = conn.execute(
            "SELECT category FROM tasks WHERE id = ?", (parent,)).fetchone()[0]
        msg = f"Bağımlı olduğu görev başarısız oldu: {parent_cat}"
        rows = conn.execute(
            """SELECT t.id, t.task_id FROM task_dependencies d
               JOIN tasks t ON t.id = d.task_id
               WHERE d.depends_on_task_id = ? AND t.status = 'pending'""",
            (parent,),
        ).fetchall()
        for child_id, child_uuid in rows:
            conn.execute("UPDATE tasks SET status = 'failed' WHERE id = ?", (child_id,))
            conn.execute(
                """UPDATE task_routing SET dispatch_status = 'failed', error_message = ?
                   WHERE task_id = ? AND dispatch_status = 'pending'""",
                (msg, child_id),
            )
            failed.append(child_uuid)
            stack.append(child_id)
    return failed


def _save_result(conn, task_uuid, agent_name, model_name, status, output=None,
                 error=None, attempts=None, summary=None):
    """save_result'ın ayrıntılı sonuç döndüren hâli (handle_result kullanır).
    Döndürür: {"result_id", "requirement_id", "blocked": [başarısız sayılan task_id'ler]}"""
    if status not in ("done", "failed"):
        raise DBWriteError(f"Geçersiz sonuç durumu: {status!r}")
    try:
        row = conn.execute(
            "SELECT id, category, requirement_id FROM tasks WHERE task_id = ?",
            (str(task_uuid),),
        ).fetchone()
        if row is None:
            raise DBWriteError(f"Görev bulunamadı: {task_uuid}")
        tasks_row_id, category, requirement_id = row

        agent_id = _agent_id(conn, agent_name, category)
        if model_name is None:  # verilmediyse ajanın kayıtlı modeli
            model_name = conn.execute(
                "SELECT model_name FROM agents WHERE id = ?", (agent_id,)
            ).fetchone()[0]
        if isinstance(output, (dict, list)):  # ör. {"backend/app.py": "kod"}
            output = json.dumps(output, ensure_ascii=False)

        cur = conn.execute(
            """INSERT INTO task_results
               (task_id, agent_id, model_name, result_status,
                output, error_message, attempts, summary)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                tasks_row_id,
                agent_id,
                model_name,
                status,
                output,
                error or None,
                attempts,
                summary or None,
            ),
        )
        conn.execute(
            "UPDATE tasks SET status = ? WHERE id = ?", (status, tasks_row_id)
        )
        blocked = _fail_dependents(conn, tasks_row_id) if status == "failed" else []
        conn.commit()
        return {"result_id": cur.lastrowid, "requirement_id": requirement_id,
                "blocked": blocked}
    except Exception:
        conn.rollback()
        raise


def save_result(conn, task_uuid, agent_name, model_name, status,
                output=None, error=None, attempts=None, summary=None):
    """S3-07: Bir görevin sonucunu kaydeder ve görev durumunu günceller.
    task_uuid  : tasks.task_id (uuid metni)
    status     : 'done' veya 'failed'
    model_name : None ise agents tablosundaki model_name kullanılır
    output     : üretilen kod; metin ya da {"dosya/yolu.py": "kod"} sözlüğü
    Görev başarısızsa ona bağımlı bekleyen görevler de 'failed' olur.
    Döndürür: task_results satır id'si"""
    return _save_result(conn, task_uuid, agent_name, model_name, status,
                        output, error, attempts, summary)["result_id"]


def save_task_result(conn, message):
    """S3-07: Ajandan gelen TASK_RESULT mesajını (shared.protocol) kaydeder.
    Mesajda isteğe bağlı files, model_name, attempts, summary de olabilir
    (backend-agent role.run() çıktısındaki alanlar).
    Döndürür: {"result_id", "requirement_id", "blocked"}"""
    msg = validate_message(message, expected_type=TASK_RESULT)
    return _save_result(
        conn, msg["task_id"], msg.get("agent_name"), msg.get("model_name"),
        msg["status"],
        output=msg.get("files") or msg.get("output") or None,
        error=msg.get("error"),
        attempts=msg.get("attempts"),
        summary=msg.get("summary"),
    )


def ready_tasks(conn, requirement_id=None):
    """S3-07: Bekleyen (pending) ve bağımlı olduğu bütün görevleri 'done' olan görevler.
    Döndürür: [{"task_row_id", "task_id", "category", "routing_id", "agent_name", "payload"}]
    (tasks.id sırasıyla)."""
    sql = """SELECT t.id, t.task_id, t.category, tr.id, a.agent_name, tr.payload
             FROM tasks t
             JOIN task_routing tr ON tr.task_id = t.id
             JOIN agents a ON a.id = tr.agent_id
             WHERE t.status = 'pending' AND tr.dispatch_status = 'pending'
               AND NOT EXISTS (
                   SELECT 1 FROM task_dependencies d
                   JOIN tasks p ON p.id = d.depends_on_task_id
                   WHERE d.task_id = t.id AND p.status <> 'done')"""
    params = ()
    if requirement_id is not None:
        sql += " AND t.requirement_id = ?"
        params = (requirement_id,)
    sql += " ORDER BY t.id"
    return [
        {"task_row_id": r[0], "task_id": r[1], "category": r[2], "routing_id": r[3],
         "agent_name": r[4], "payload": json.loads(r[5])}
        for r in conn.execute(sql, params).fetchall()
    ]


def mark_dispatched(conn, routing_id, ok, error=None):
    """S3-07: Bekleyen bir görevin gönderim sonucunu yazar (dispatch_ready kullanır)."""
    sent_at = datetime.now().isoformat(timespec="seconds") if ok else None
    conn.execute(
        """UPDATE task_routing SET dispatch_status = ?, sent_at = ?, error_message = ?
           WHERE id = ?""",
        ("sent" if ok else "failed", sent_at, error, routing_id),
    )
    row = conn.execute("SELECT task_id FROM task_routing WHERE id = ?", (routing_id,)).fetchone()
    if row is not None:
        conn.execute("UPDATE tasks SET status = ? WHERE id = ?",
                     ("in_progress" if ok else "failed", row[0]))
        if not ok:
            _fail_dependents(conn, row[0])
    conn.commit()
